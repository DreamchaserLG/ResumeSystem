"""Scoped list projection and AND-filtering for the resume workspace."""
from collections import defaultdict
from datetime import datetime
import hashlib
import json
from typing import Annotated, Literal
import re
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from redis.exceptions import RedisError
from sqlalchemy import text

from app.core.ability_search import ability_rank
from app.core.cache import get_redis
from app.core.db import authorized_version_ids, prefilter_snapshot
from app.core.extraction import norm
from app.core.job_match_score import SCORE_VERSION
from app.core.job_skills import catalog_for, job_skill_requirements
from app.core.onboarding import TALENT_ONBOARDED_MONTH_SQL
from app.core.resume_text import valid_work_company
from app.core.recruitment import stage
from app.core.screening import SearchInput, VISIBLE, _cached_rank, _like, _months, _terms, _trusted
from app.core.semantic_search import search_applications

from app.core.vector_index import DEFINITION_VERSION, MODEL_VERSION, SLICE_VERSION
from app.core.vector_retrieval import retrieval
from app.core.workspace_scores import cached_rank_values, score_inputs, score_parameters, workspace_rank_sql

SCHOOL_FILTERS = ("is_985", "is_211", "is_double_first_class", "study_abroad", "qs_top100")
GRADUATING_JOB = re.compile(r"(?<![a-z0-9])ai[\s_-]*(?:coding(?![a-z])|编程)|管培生|管理培训生")
WORKSPACE_SCORE_CACHE_SECONDS = 7 * 24 * 60 * 60
SCORE_INDEX_JOINS = """
    JOIN job_retrieval_index j ON j.job_id=a.job_id AND j.model_version=:model AND j.definition_version=:definition
    JOIN resume_retrieval_index i ON i.version_id=a.version_id AND i.model_version=:model
                                 AND i.slice_version=:slice AND i.policy_version=:policy
"""
SCORE_INDEX_COLUMNS = "a.id,a.job_id,a.version_id,j.xmin::text AS job_revision,i.xmin::text AS resume_revision"
SCORE_INDEX_PARAMS = {"model": MODEL_VERSION, "definition": DEFINITION_VERSION, "slice": SLICE_VERSION}

# Each domain tag requires a term in the approved text of a work or project record.
DOMAINS = {
    "legal": ("法律", "法务", "律师", "诉讼", "合规审查", "law firm"),
    "finance": ("金融", "银行", "证券", "投资分析", "基金", "finance"),
    "consumer": ("生活服务", "本地生活", "餐饮", "零售", "消费品", "retail"),
    "technology": ("软件开发", "后端", "前端", "微服务", "算法", "software"),
    "healthcare": ("医疗", "医院", "制药", "临床", "healthcare"),
    "human_resources": ("人力资源", "人事运营", "校园招聘", "社会招聘"),
    "biomed": ("生物医药", "生物工艺", "药物研发", "药效评价"),
}


class CardQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: int | None = Field(default=None, gt=0)
    application_id: int | None = Field(default=None,gt=0)
    department_id: int | None = Field(default=None, gt=0)
    parse_status: Literal["failed","parsing"] | None = None
    stalled: bool = False
    stage_key: str | None = Field(default=None, pattern=r"^(review|progress|rejected|hired|interview:[1-9][0-9]{0,17})$")
    missing_name: bool = False
    candidate_name: str = Field(default="", max_length=80, pattern=r"^[^\x00]*$")
    semantic_query: str = Field(default="", max_length=80, pattern=r"^[^\x00]*$")
    query: str = Field(default="", max_length=200)
    ability_query: str = Field(default="", max_length=120, pattern=r"^[^\x00]*$")
    tags: list[str] = Field(default_factory=list, max_length=10)
    facets: dict[Literal["degree","experience","school","domain","salary","capability","gender"], list[str]] = Field(default_factory=dict, max_length=7)
    job_ids: list[Annotated[int,Field(gt=0)]] = Field(default_factory=list, max_length=100)
    followup: Literal["recorded","unrecorded"] | None = None
    followup_values: list[Annotated[str,Field(min_length=1,max_length=1000)]] = Field(default_factory=list,max_length=30)
    sort: Literal["recent","match","relevance"] = "recent"
    salary_min: int | None = Field(default=None,ge=0,le=1000000)
    salary_max: int | None = Field(default=None,ge=0,le=1000000)
    experience_min_months: int | None = Field(default=None,ge=0,le=1200)
    experience_max_months: int | None = Field(default=None,ge=0,le=1200)
    page: int = Field(default=1, ge=1, le=10000)
    size: int = Field(default=12, ge=1, le=100)

    @model_validator(mode="after")
    def ordered_ranges(self):
        for lower, upper in ((self.salary_min,self.salary_max),
                             (self.experience_min_months,self.experience_max_months)):
            if lower is not None and upper is not None and lower > upper:
                raise ValueError("筛选下限不能高于上限")
        return self


def education_summary(session, version, policy):
    if version is None:
        return []
    return [dict(row) for row in session.execute(text(f"""
        WITH visible AS (
            SELECT field_key FROM field_usage_policy JOIN field_definition USING(field_key)
            WHERE purpose='preview' AND policy_version=:policy AND allowed AND status='active'
        )
        , ranked AS (
        SELECT e.record_no,coalesce(s.canonical_name,e.school_raw) AS school,
               CASE WHEN EXISTS (SELECT 1 FROM visible WHERE field_key='education.degree_level')
                   AND {_trusted("e","education.degree_level")} THEN e.degree_level END AS degree,
               CASE WHEN EXISTS (SELECT 1 FROM visible WHERE field_key='education.school_tags') THEN
                   ARRAY(SELECT tag_code FROM school_tag t WHERE t.school_id=s.id AND t.scope='school'
                         AND tag_code IN ('is_985','is_211','is_double_first_class')
                         GROUP BY tag_code ORDER BY array_position(ARRAY['is_985','is_211','is_double_first_class'],tag_code))
                   || CASE WHEN s.location NOT IN ('China (Mainland)','Hong Kong SAR, China','Macao SAR, China','Taiwan')
                           THEN ARRAY['study_abroad'] ELSE ARRAY[]::text[] END ELSE ARRAY[]::text[] END AS tags,
               rank.rank AS qs_rank,rank.edition AS qs_edition,
               row_number() OVER (ORDER BY rank.rank NULLS LAST,e.record_no) AS qs_order
        FROM resume_education e LEFT JOIN school s ON s.id=e.school_id
        LEFT JOIN school_world_rank rank ON rank.school_id=s.id
            AND rank.edition=(SELECT max(edition) FROM school_world_rank)
            AND EXISTS (SELECT 1 FROM visible WHERE field_key='education.school_tags')
        WHERE e.version_id=:version AND {_trusted("e","education.school_raw")}
          AND EXISTS (SELECT 1 FROM visible WHERE field_key='education.school_raw')
        )
        SELECT record_no,school,degree,tags,
               CASE WHEN qs_order=1 THEN qs_rank END AS qs_rank,
               CASE WHEN qs_order=1 THEN qs_edition END AS qs_edition
        FROM ranked ORDER BY record_no
    """), {"version":version,"policy":policy}).mappings()]


def _card_matches(session, rows, include_skills):
    job_ids = {row["job_id"] for row in rows if row["job_id"] and row["version_id"]}
    if not job_ids:
        return {}
    jobs = session.execute(text("""
        SELECT id, jd, requirements, required_skills FROM job WHERE id=ANY(CAST(:jobs AS bigint[]))
    """), {"jobs": list(job_ids)}).mappings().all()
    catalog = catalog_for(session)
    requirements = {job["id"]: job_skill_requirements(catalog, job) for job in jobs}
    skills = {skill for required in requirements.values() for skill in required.values()}
    if not skills:
        return {}
    versions = {row["version_id"] for row in rows if row["version_id"] and requirements.get(row["job_id"])}
    by_version = {}
    for version, skill in session.execute(text(f"""
        SELECT DISTINCT rs.version_id,rs.skill_id FROM resume_skill rs
        WHERE rs.version_id=ANY(CAST(:versions AS bigint[])) AND rs.skill_id=ANY(CAST(:skills AS bigint[]))
          AND {_trusted('rs', 'skill.name')}
    """), {"versions": list(versions), "skills": list(skills)}):
        by_version.setdefault(version, set()).add(skill)

    result = {}
    for row in rows:
        required = requirements.get(row["job_id"])
        if not required or row["version_id"] is None:
            continue
        matched = by_version.get(row["version_id"], set())
        hits = sum(skill in matched for skill in required.values())
        result[row["id"]] = {
            "match_percent": round(100 * hits / len(required)),
            "match_skills": [{"name": name, "matched": skill in matched} for name, skill in required.items()]
            if include_skills else [],
        }
    return result


def _compute_workspace_matches(session, departments, applications, catalog):
    jobs = defaultdict(list)
    for row in applications:
        jobs[row.job_id].append(row.id)
    matches = {}
    for job_id, ids in jobs.items():
        result = retrieval(session, departments, job_id, workspace_ids=ids, skill_catalog=catalog, scores_only=True)
        for app_id, item in result["candidates"].items():
            if item["score"] is not None:
                matches[app_id] = {key: item[key] for key in ("version_id", "score", "match_skills")}
    return matches


def workspace_matches(session, departments, applications, policy, allowed, end_month, *, defer=None):
    if not applications:
        return {}
    stored = {row.id:row.payload for row in score_inputs(
        session, departments, application_ids=[item.id for item in applications],
    ) if row.payload is not None}
    matches = {app_id:item for app_id,item in stored.items() if item["score"] is not None}
    applications = [row for row in applications if row.id not in stored]
    if not applications:
        return matches
    catalog = catalog_for(session)
    inputs = [sorted(departments), policy, sorted(allowed), end_month, MODEL_VERSION, SLICE_VERSION,
              DEFINITION_VERSION, [(name, sid, sorted(aliases)) for name, (sid, aliases) in catalog.items()]]
    scope = hashlib.sha256(json.dumps(inputs, separators=(",", ":")).encode()).hexdigest()
    # Reuse scores only for the authorized job and resume index rows in this SQL snapshot.
    keys = [f"rs:workspace-score:{SCORE_VERSION}:{scope}:{row.id}:{row.job_id}:{row.version_id}:"
            f"{row.job_revision}:{row.resume_revision}" for row in applications]
    cache = get_redis()
    try:
        saved = cache.mget(keys)
    except RedisError:
        if defer is not None:
            defer()
        else:
            matches.update(_compute_workspace_matches(session, departments, applications, catalog))
        return matches
    missing = []
    for row, key, value in zip(applications, keys, saved, strict=True):
        if value is not None:
            try:
                item = json.loads(value)
            except ValueError:
                pass
            else:
                if item is not None:
                    matches[row.id] = item
                continue
        missing.append((row, key))
    if missing:
        if defer is not None:
            defer()
            return matches
        computed = _compute_workspace_matches(session, departments, [row for row, _ in missing], catalog)
        matches.update(computed)
        try:
            with cache.pipeline(transaction=False) as updates:
                for row, key in missing:
                    updates.set(key, json.dumps(computed.get(row.id), separators=(",", ":")),
                                ex=WORKSPACE_SCORE_CACHE_SECONDS)
                updates.execute()
        except RedisError:
            pass
    return matches


def card_policy(session):
    policy = session.execute(text("SELECT policy_version FROM search_state WHERE singleton")).scalar_one()
    allowed = {(key, purpose) for key, purpose in session.execute(text("""
        SELECT p.field_key,p.purpose FROM field_usage_policy p JOIN field_definition f USING(field_key)
        WHERE p.policy_version=:p AND p.allowed AND f.status='active'
    """), {"p": policy})}
    return policy, allowed


def end_month():
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    return today.year * 12 + today.month


def warm_workspace_matches(session, departments):
    session.execute(text("SET LOCAL jit=off"))
    policy, allowed = card_policy(session)
    applications = session.execute(text(f"""
        SELECT {SCORE_INDEX_COLUMNS}
        FROM (
            SELECT a.id,a.job_id,a.active_version_id AS version_id
            FROM application a WHERE {VISIBLE} AND a.status<>'closed'
        ) a {SCORE_INDEX_JOINS}
        ORDER BY a.job_id,a.id
    """), {**SCORE_INDEX_PARAMS, "policy": policy, "deps": departments}).all()
    month = end_month()
    # 长队列按批写入，已算出的分数可立即复用。
    for offset in range(0, len(applications), 256):
        workspace_matches(session, departments, applications[offset:offset + 256], policy, allowed, month)


def warm_transfer_match(session, departments, application_id, job_id) -> bool:
    """调剂后预热单个申请在目标岗位的匹配分缓存。

    workspace_matches 的缓存键含 job_id，调剂后自然失效；worker 精准重算该
    （申请, 岗位）组合并写回缓存，避免简历管理页展示「匹配度更新中」。若申请
    已不在该岗位（例如又被调剂走）则跳过，返回是否成功产出匹配分。
    """
    session.execute(text("SET LOCAL jit=off"))
    policy, allowed = card_policy(session)
    row = session.execute(text(f"""
        SELECT {SCORE_INDEX_COLUMNS}
        FROM application a {SCORE_INDEX_JOINS}
        WHERE {VISIBLE} AND a.id=:application AND a.job_id=:job AND a.status<>'closed'
    """), {**SCORE_INDEX_PARAMS, "policy": policy, "deps": departments,
           "application": application_id, "job": job_id}).first()
    if row is None:
        return False
    return workspace_matches(session, departments, [row], policy, allowed, end_month()).get(application_id) is not None


def is_graduating_job(title):
    return bool(GRADUATING_JOB.search(norm(title)))


def inferred_degrees(session, versions):
    """仅对缺少明确学历的简历按有证据的院校数量推断。"""
    if not versions:
        return {}
    return dict(session.execute(text(f"""
        WITH schools AS (
            SELECT edu.version_id,
                nullif(lower(regexp_replace(normalize(coalesce(s.canonical_name,edu.school_raw),NFKC),
                    '[[:space:]]','','g')),'') AS name
            FROM resume_education edu LEFT JOIN school s ON s.id=edu.school_id
            WHERE edu.version_id=ANY(CAST(:versions AS bigint[]))
              AND {_trusted("edu","education.school_raw")}
              AND NOT EXISTS (
                  SELECT 1 FROM resume_education recorded
                  WHERE recorded.version_id=edu.version_id AND recorded.degree_level IS NOT NULL
              )
        )
        SELECT version_id, CASE count(DISTINCT name) WHEN 1 THEN 'bachelor' WHEN 2 THEN 'master' END AS degree
        FROM schools GROUP BY version_id HAVING count(DISTINCT name) IN (1,2)
    """), {"versions": versions}).all())


def enrolled_versions(session, versions):
    """按可核验的教育时间区间判断当前在读。"""
    if not versions:
        return set()
    return set(session.execute(text("""
        SELECT DISTINCT e.version_id
        FROM resume_education e JOIN resume_record r USING(version_id,record_no)
        CROSS JOIN (SELECT (now() AT TIME ZONE 'Asia/Shanghai')::date AS today) current_day
        WHERE e.version_id=ANY(CAST(:versions AS bigint[]))
          AND e.start_date <= current_day.today
          AND (
              current_day.today <= CASE
                 WHEN e.end_period_raw ~ '^[0-9]{4}[-./年][0-9]{1,2}月?$'
                 THEN (date_trunc('month',e.end_date) + interval '1 month - 1 day')::date
                 ELSE e.end_date
              END
              OR (e.end_date IS NULL
                  AND lower(btrim(e.end_period_raw)) IN ('至今','今','现在','在读','present','current'))
          )
          AND (
              'education.period'=ANY(r.moka_source_fields)
              OR EXISTS (
                  SELECT 1 FROM resume_evidence_link el
                  JOIN resume_source_span s USING(version_id,span_no)
                  WHERE el.version_id=e.version_id AND el.record_no=e.record_no
                    AND el.field_key='education.period' AND NOT s.is_sensitive
                    AND el.start_offset>=0 AND el.end_offset>el.start_offset
                    AND el.end_offset<=char_length(s.raw_text)
                    AND (s.ocr_confidence IS NULL OR s.ocr_confidence>=.9)
              )
          )
          AND NOT EXISTS (
              SELECT 1 FROM resume_field_issue i
              WHERE i.version_id=e.version_id AND i.record_no=e.record_no
                AND i.field_key='education.period'
          )
    """), {"versions": versions}).scalars())


def _keyword_prefilter(session, scoped, groups, profile_fields, params):
    """在同一快照的已授权版本内批量查正文命中。"""
    hits = {f"record_hits{index}": [] for index in range(len(groups))}
    if profile_fields:
        hits["keyword_profile_hits"] = []
    versions = authorized_version_ids(session, scoped, params)
    if not versions:
        return hits
    patterns = [{"group_no": index, "terms": [_like(term) for term in terms]}
                for index, (_, terms) in enumerate(groups)]
    with prefilter_snapshot(session) as projection:
        rows = projection.execute(text("""
            SELECT DISTINCT g.group_no,r.version_id
            FROM resume_search_record r
            CROSS JOIN jsonb_to_recordset(CAST(:patterns AS jsonb)) g(group_no integer, terms text[])
            WHERE r.version_id=ANY(CAST(:versions AS bigint[])) AND r.policy_version=:policy
              AND EXISTS (
                SELECT 1 FROM unnest(g.terms) AS pattern(term)
                WHERE r.text_norm LIKE pattern.term ESCAPE '!'
              )
        """), {"patterns":json.dumps(patterns), "versions":versions, "policy":params["policy"]})
        for group_no, version_id in rows:
            hits[f"record_hits{group_no}"].append(version_id)
        if profile_fields:
            field_matches = " OR ".join(f"lower(p.{field}) LIKE word.term ESCAPE '!'" for field in profile_fields)
            hits["keyword_profile_hits"] = projection.execute(text(f"""
                SELECT DISTINCT p.version_id FROM resume_profile p
                WHERE p.version_id=ANY(CAST(:versions AS bigint[]))
                  AND EXISTS (
                    SELECT 1 FROM unnest(CAST(:words AS text[])) AS word(term) WHERE {field_matches}
                  )
            """), {"versions":versions,"words":[_like(word) for word, _ in groups]}).scalars().all()
    return hits


def cards(session, auth, request, *, show_match=False, card_matches=False, talent_pool=False, talent_status=None,
          talent_entered_month=None, talent_onboarded_month=None, talent_id=None,
          ranked_ids=None, unassigned_only=False, compact=False, defer_matches=None, projection_ids=None):
    session.execute(text("SET LOCAL jit=off"))
    policy, allowed = card_policy(session)
    field_map = {"degree":"education.degree_level", "school":"education.school_tags",
                 "experience":"work.period", "domain":"experience.domain", "skill":"skill.name",
                 "capability":"skill.name", "language":"skill.name", "salary":"profile.expected_salary",
                 "gender":"profile.gender"}
    # Old clients may still send numbered QS tags; they now all mean "has a QS rank".
    selected = list(dict.fromkeys(
        "school:qs_top100" if re.fullmatch(r"school:qs-(?:[1-9][0-9]?|100)", item) else item
        for item in request.tags
    ))
    facet_options = {
        "degree": {"high_school","associate","bachelor","master","phd","other"},
        "experience": {"under1","1to3","3to5","5plus"},
        "school": set(SCHOOL_FILTERS), "domain": set(DOMAINS),
        "salary": {"under5","5to10","10to20","20to50","50plus","unknown"},
        "capability": set(session.execute(text("SELECT code FROM capability_group UNION ALL SELECT 'skill:'||id FROM skill")).scalars()),
        "gender": {"male", "female", "other"},
    }
    groups_selected = []
    for category, values in request.facets.items():
        if not set(values) <= facet_options[category] or len(values) > len(facet_options[category]):
            raise HTTPException(422, "无效的简历筛选项")
        if values:
            groups_selected.append([f"{category}:{value}" for value in set(values)])
    all_tags = selected + [tag for group in groups_selected for tag in group]
    for item in all_tags:
        category, _, value = item.partition(":")
        if not value or len(value) > 80 or category not in field_map:
            raise HTTPException(422, "无效的简历标签")
        if (field_map[category], "filter") not in allowed:
            raise HTTPException(403, "标签筛选未获授权")
        if category == "school" and value not in SCHOOL_FILTERS:
            raise HTTPException(422, "无效的院校标签")
        if category == "gender" and value not in facet_options["gender"]:
            raise HTTPException(422, "无效的性别筛选项")

    params = {"deps": auth.departments, "job": request.job_id, "department": request.department_id,
              "parse_status": request.parse_status, "policy": policy,
              "size": request.size, "offset": (request.page-1)*request.size, "tags": selected,
              "end_month": end_month(), "jobs":request.job_ids,"followup":request.followup,"application":request.application_id,
              "followup_values":request.followup_values}
    preview = lambda key: (key, "preview") in allowed
    if projection_ids is not None:
        params["projection_ids"] = projection_ids
    # 紧凑列表仅返回卡片所需信息。性别用于缺少照片时的头像回退。
    full = lambda key: not compact and preview(key)
    field = lambda key, expression: expression if preview(key) else "NULL::text"
    detail_field = lambda key, expression: expression if full(key) else "NULL::text"
    education = f"""ARRAY(SELECT e.degree_level FROM resume_education e
        WHERE e.version_id=a.version_id AND e.degree_level IS NOT NULL AND {_trusted("e","education.degree_level")}
        ORDER BY array_position(ARRAY['phd','master','bachelor','associate','high_school','other'],e.degree_level) LIMIT 1)"""
    school = f"""ARRAY(
        SELECT flags.tag FROM (
            SELECT DISTINCT tag.tag FROM resume_education e JOIN school s ON s.id=e.school_id
            CROSS JOIN LATERAL (
                SELECT t.tag_code AS tag FROM school_tag t WHERE t.school_id=s.id AND t.scope='school'
                    AND t.tag_code IN ('is_985','is_211','is_double_first_class')
                UNION ALL SELECT 'study_abroad'
                    WHERE s.location NOT IN ('China (Mainland)','Hong Kong SAR, China','Macao SAR, China','Taiwan')
            ) tag WHERE e.version_id=a.version_id AND {_trusted("e","education.school_raw")}
        ) flags ORDER BY CASE flags.tag WHEN 'is_985' THEN 1 WHEN 'is_211' THEN 2
            WHEN 'is_double_first_class' THEN 3 ELSE 4 END)"""
    best_qs_rank = f"""(SELECT min(rank.rank) FROM resume_education e
        JOIN school_world_rank rank ON rank.school_id=e.school_id
        WHERE e.version_id=a.version_id AND rank.edition=(SELECT max(edition) FROM school_world_rank)
          AND {_trusted("e","education.school_raw")})"""
    trusted_skill = _trusted("k","skill.name")
    skills = f"""ARRAY(SELECT DISTINCT sk.name FROM resume_skill k JOIN skill sk ON sk.id=k.skill_id
        WHERE k.version_id=a.version_id AND {trusted_skill} ORDER BY sk.name)"""
    capabilities = f"""ARRAY(SELECT cg.code FROM resume_skill k JOIN skill sk ON sk.id=k.skill_id
        JOIN capability_group cg ON cg.code=sk.capability_code
        WHERE k.version_id=a.version_id AND {trusted_skill}
        GROUP BY cg.code,cg.display_order ORDER BY count(DISTINCT coalesce(k.parent_record_no,0)) DESC,
          count(DISTINCT k.skill_id) DESC,cg.display_order,cg.code)"""
    main_language = f"""(SELECT sk.name FROM resume_skill k JOIN skill sk ON sk.id=k.skill_id
        WHERE k.version_id=a.version_id AND sk.is_programming_language AND {trusted_skill}
        GROUP BY sk.name ORDER BY min(coalesce(k.language_priority,3)),
          CASE WHEN min(coalesce(k.language_priority,3)) <= 2
            THEN min(k.record_no) FILTER (WHERE k.language_priority <= 2) END,
          count(DISTINCT k.parent_record_no) DESC,min(k.record_no),sk.name LIMIT 1)"""
    capability_names = dict(session.execute(text("SELECT code,name FROM capability_group")).all()) if preview("skill.name") else {}
    for key in DOMAINS:
        params[f"domain_{key}"] = [_like(word) for word in DOMAINS[key]]
    domain_values = ",".join(f"('{key}',CAST(:domain_{key} AS text[]))" for key in DOMAINS)
    domains = f"""ARRAY(SELECT d.tag FROM (VALUES {domain_values}) d(tag,patterns) WHERE EXISTS (
        SELECT 1 FROM resume_search_record p JOIN resume_record r USING(version_id,record_no)
        WHERE p.version_id=a.version_id AND p.policy_version=:policy AND r.kind IN ('work','project')
        AND p.text_norm LIKE ANY(d.patterns)) ORDER BY d.tag)"""

    salary = """(SELECT CASE WHEN count(DISTINCT valid.amount)=1 THEN min(valid.amount) END
        FROM resume_extra_value e JOIN resume_source_span sp USING(version_id,span_no)
        CROSS JOIN LATERAL (SELECT workspace_monthly_salary(e.raw_label,coalesce(e.payload->>'corrected',e.payload->>'raw')) AS amount) valid
        WHERE e.version_id=a.version_id AND NOT sp.is_sensitive AND (sp.ocr_confidence IS NULL OR sp.ocr_confidence >= .9))"""
    company = f"""(SELECT w.company FROM resume_work w WHERE w.version_id=a.version_id
        AND {_trusted("w","work.company")}
        ORDER BY w.is_current DESC,coalesce(w.end_date,w.start_date) DESC NULLS LAST,w.record_no LIMIT 1)"""
    current_company = f"""(SELECT w.company FROM resume_work w WHERE w.version_id=a.version_id
        AND w.is_current AND {_trusted("w","work.company")} AND {_trusted("w","work.period")}
        AND NOT EXISTS (
            SELECT 1 FROM resume_work verified JOIN resume_record source USING(version_id,record_no)
            WHERE verified.version_id=w.version_id AND verified.start_date=w.start_date
              AND normalize(verified.company,NFKC)=normalize(w.company,NFKC) AND verified.end_date IS NOT NULL
              AND 'work.period'=ANY(source.moka_source_fields) AND {_trusted("verified","work.period")}
        ) ORDER BY w.start_date DESC NULLS LAST,w.record_no LIMIT 1)"""
    rank = "NULL::bigint"
    requirement_count = 0
    job_id = request.job_id or (request.job_ids[0] if len(request.job_ids) == 1 else None)
    if request.sort == "match" and job_id and ("skill.name","filter") in allowed:
        job = session.execute(text("""
            SELECT j.jd,j.requirements,j.required_skills FROM job j WHERE j.id=:job AND
              (j.department_id=ANY(CAST(:deps AS bigint[])) OR EXISTS (
                 SELECT 1 FROM application a WHERE a.job_id=j.id AND a.deleted_at IS NULL
                   AND a.handling_department_id=ANY(CAST(:deps AS bigint[]))))
        """), {"job":job_id,"deps":auth.departments}).mappings().one_or_none()
        if job:
            required = job_skill_requirements(catalog_for(session), job)
            requirement_count = len(required)
            if required:
                params["ranking_skills"] = list(required.values())
                rank = f"""CASE WHEN a.active_version_id IS NOT NULL THEN (
                    SELECT count(DISTINCT rs.skill_id) FROM resume_skill rs
                    WHERE rs.version_id=a.active_version_id AND rs.skill_id=ANY(CAST(:ranking_skills AS bigint[]))
                        AND {_trusted("rs","skill.name")}
                ) END"""
    sort = ("evidence_order DESC NULLS LAST,id DESC" if rank != "NULL::bigint" else "id DESC")
    # 人才库置顶：已入人才库的候选人优先展示，其余按原有排序
    sort = "in_talent DESC NULLS LAST, " + sort
    if ranked_ids is not None:
        params["ranked_ids"] = ranked_ids
        sort = "array_position(CAST(:ranked_ids AS bigint[]),id) NULLS LAST, " + sort
    talent_join = ("JOIN talent t ON t.source_application_id=a.id AND t.removed_at IS NULL" if talent_pool
                   else "LEFT JOIN talent t ON t.candidate_id=a.candidate_id AND t.removed_at IS NULL")
    if talent_pool:
        sort = "talent_updated_at DESC,id DESC"

    display_name = "coalesce(p.name,regexp_replace(a.archive_path,'^.*/',''))"
    gender = "CASE WHEN private.gender IN ('male','female') THEN private.gender END" if compact else "private.gender"
    metadata = f"""
      SELECT a.*, CASE WHEN a.pending_version_id IS NULL AND a.version_id IS NOT NULL THEN v.status
                       ELSE (SELECT status FROM resume_version
                             WHERE id=coalesce(a.pending_version_id,a.submitted_version_id))
                  END AS parse_status,
             {field("profile.name", display_name)} AS name,
             {detail_field("profile.city", "p.city")} AS city,
             {field("profile.target_role", "p.target_role")} AS target_role,
             {field("profile.gender", gender)} AS gender,
             {detail_field("profile.address", "private.address")} AS address,
             {detail_field("contact.phone", "(SELECT c.value FROM resume_contact c WHERE c.version_id=a.version_id AND c.type='phone' AND NOT EXISTS (SELECT 1 FROM resume_field_issue i WHERE i.version_id=c.version_id AND i.record_no=c.record_no AND i.field_key='contact.phone') ORDER BY c.record_no LIMIT 1)")} AS phone,
             {"v.avatar_key IS NOT NULL" if preview("profile.avatar") else "false"} AS has_avatar,
             (SELECT count(*) FROM resume_preview_page pp WHERE pp.version_id=a.version_id) AS page_count,
             v.preview_key IS NOT NULL AS legacy_preview,
             {education if preview("education.degree_level") or ("education.degree_level","filter") in allowed else "ARRAY[]::text[]"} AS degrees,
             {school if full("education.school_tags") else "ARRAY[]::text[]"} AS schools,
             {best_qs_rank if full("education.school_tags") else "NULL::smallint"} AS qs_rank,
             {capabilities if preview("skill.name") else "ARRAY[]::text[]"} AS capabilities,
             {main_language if preview("skill.name") else "NULL::text"} AS main_language,
             {domains if full("experience.domain") else "ARRAY[]::text[]"} AS domains,
             {company if full("work.company") else "NULL::text"} AS recent_company,
             {current_company if full("work.company") else "NULL::text"} AS current_company,
             {salary if full("profile.expected_salary") else "NULL::integer"} AS salary_midpoint,
             {f"({_months('a',lower_bound=True)})" if full("work.period") else "NULL::bigint"} AS work_months
      FROM {{source}} a
      LEFT JOIN resume_version v ON v.id=a.version_id AND v.id=ANY(ARRAY(SELECT version_id FROM slice))
      LEFT JOIN resume_profile p ON p.version_id=a.version_id AND p.version_id=ANY(ARRAY(SELECT version_id FROM slice))
      {"LEFT JOIN resume_card_private private ON private.version_id=a.version_id" if not compact or preview("profile.gender") else ""}
    """
    words = re.split(r"[\s,，;；]+", request.query.strip()) if request.query.strip() else []
    if len(words) > 8:
        raise HTTPException(422, "最多可输入 8 个关键词")
    _, groups = _terms(session, SearchInput(keywords=words)) if words else (0, [])
    where = []
    batch_keyword_records = bool(groups and not talent_pool)
    if request.missing_name:
        if not preview("profile.name"):
            raise HTTPException(403, "姓名筛选未获授权")
        where.append("q.version_id IS NOT NULL AND NULLIF(btrim(q.name),'') IS NULL")
    semantic_degraded = False
    candidate_name = request.candidate_name.strip()
    if candidate_name:
        if ("profile.name", "search") not in allowed:
            raise HTTPException(403, "姓名搜索未获授权")
        params["candidate_name"] = _like(candidate_name)
        where.append("q.name ILIKE :candidate_name ESCAPE '!'")
    profile_fields = [
        column for column,field in (("name","profile.name"),("target_role","profile.target_role"))
        if batch_keyword_records and not candidate_name and not request.missing_name and (field,"search") in allowed
    ]
    for index, (word, terms) in enumerate(groups):
        params[f"q{index}"] = [_like(term) for term in terms]
        params[f"exact{index}"] = _like(word)
        name = f"lower(q.name) LIKE :exact{index} ESCAPE '!' OR" if ("profile.name","search") in allowed else ""
        target = f"lower(q.target_role) LIKE :exact{index} ESCAPE '!' OR" if ("profile.target_role","search") in allowed else ""
        if batch_keyword_records:
            record_match = f"q.version_id=ANY(CAST(:record_hits{index} AS bigint[]))"
        else:
            record_match = f"""EXISTS (
                SELECT 1 FROM resume_search_record sr WHERE sr.version_id=q.version_id AND sr.policy_version=:policy
                  AND EXISTS (SELECT 1 FROM unnest(CAST(:q{index} AS text[])) t WHERE sr.text_norm LIKE t ESCAPE '!')
            )"""
        where.append(f"({name} {target} lower(q.job_title) LIKE :exact{index} ESCAPE '!' OR {record_match})")
    keyword_filter_count = len(where) if batch_keyword_records else 0
    if all_tags:
        criteria = """(ARRAY(SELECT 'degree:'||x FROM unnest(q.degrees) x) ||
             ARRAY(SELECT 'school:'||x FROM unnest(q.schools) x) ||
             CASE WHEN q.qs_rank IS NOT NULL THEN ARRAY['school:qs_top100'] ELSE ARRAY[]::text[] END ||
             ARRAY(SELECT 'skill:'||lower(x) FROM unnest(q.skills) x) ||
             ARRAY(SELECT 'capability:'||x FROM unnest(q.capabilities) x) ||
             CASE WHEN q.main_language IS NOT NULL THEN ARRAY['language:'||lower(q.main_language)] ELSE ARRAY[]::text[] END ||
             ARRAY(SELECT 'domain:'||x FROM unnest(q.domains) x) ||
             CASE WHEN q.gender IS NOT NULL THEN ARRAY['gender:'||q.gender] ELSE ARRAY[]::text[] END ||
             CASE WHEN q.work_months IS NULL THEN ARRAY[]::text[] ELSE ARRAY['experience:'||
               CASE WHEN q.work_months<12 THEN 'under1' WHEN q.work_months<36 THEN '1to3'
                    WHEN q.work_months<60 THEN '3to5' ELSE '5plus' END] END ||
             ARRAY['salary:'||CASE WHEN q.salary_midpoint IS NULL THEN 'unknown'
                  WHEN q.salary_midpoint<5000 THEN 'under5' WHEN q.salary_midpoint<10000 THEN '5to10'
                  WHEN q.salary_midpoint<20000 THEN '10to20' WHEN q.salary_midpoint<50000 THEN '20to50' ELSE '50plus' END])"""
        if selected:
            where.append(f"CAST(:tags AS text[]) <@ {criteria}")
        for index, group in enumerate(groups_selected):
            params[f"facet{index}"] = group
            where.append(f"CAST(:facet{index} AS text[]) && {criteria}")
    range_categories = set()
    range_filters = (
        ("salary", "salary_midpoint", request.salary_min, request.salary_max),
        ("experience", "work_months", request.experience_min_months, request.experience_max_months),
    )
    for category, column, lower, upper in range_filters:
        if lower is None and upper is None:
            continue
        if (field_map[category], "filter") not in allowed:
            raise HTTPException(403, "范围筛选未获授权")
        range_categories.add(category)
        if lower is not None:
            params[f"{category}_min"] = lower
            where.append(f"q.{column} >= :{category}_min")
        if upper is not None:
            params[f"{category}_max"] = upper
            where.append(f"q.{column} <= :{category}_max")

    stage_filter = ""
    if request.stage_key:
        code, _, round_id = request.stage_key.partition(":")
        params["stage"] = code
        stage_filter = (" AND a.recruitment_stage IN ('progress','interview')" if code == "progress"
                        else " AND a.recruitment_stage=:stage")
        if round_id:
            params["round_id"] = int(round_id)
            stage_filter += " AND a.interview_round_id=:round_id"
    parse_filter = """
        AND EXISTS (SELECT 1 FROM resume_version
                    WHERE id=coalesce(a.pending_version_id,a.active_version_id,a.submitted_version_id)
                      AND status=:parse_status)
    """ if request.parse_status else ""
    talent_filters = []
    if talent_pool and talent_entered_month is not None and talent_status != "hired" and talent_onboarded_month is None:
        params["talent_entered_month"] = talent_entered_month
        talent_filters.append("""
          AND t.status<>'hired' AND t.onboarding_source_path IS NULL
          AND t.entered_at >= (CAST(:talent_entered_month AS date)::timestamp AT TIME ZONE 'Asia/Shanghai')
          AND t.entered_at < ((CAST(:talent_entered_month AS date) + INTERVAL '1 month') AT TIME ZONE 'Asia/Shanghai')
        """)
    if talent_pool and talent_onboarded_month is not None:
        params["talent_onboarded_month"] = talent_onboarded_month
        talent_filters.append(f"AND t.status='hired' AND ({TALENT_ONBOARDED_MONTH_SQL})=:talent_onboarded_month")
    if talent_pool and talent_id is not None:
        params["talent_id"] = talent_id
        talent_filters.append("AND t.id=:talent_id")
    scoped = f"""
        SELECT a.id,a.candidate_id,a.active_version_id AS version_id,a.job_id,coalesce(j.title,'简历库') AS job_title,a.status,a.submitted_at,
               a.pending_version_id,a.submitted_version_id,a.workflow_version,a.recruitment_stage,a.interview_round_id,
               ir.name AS interview_round_name, recent.body AS latest_note, {rank} AS evidence_order,
               t.id IS NOT NULL AS in_talent,t.id AS talent_id,t.status AS talent_status,
               t.status_label AS talent_status_label,t.updated_at AS talent_updated_at,NULL::text AS archive_path
        FROM application a LEFT JOIN job j ON j.id=a.job_id
        {talent_join}
        LEFT JOIN job_interview_round ir ON ir.id=a.interview_round_id
        LEFT JOIN LATERAL (SELECT body FROM application_followup n WHERE n.application_id=a.id ORDER BY id DESC LIMIT 1) recent ON true
        WHERE {VISIBLE} AND (CAST(:application AS bigint) IS NULL OR a.id=:application)
          {"AND a.id=ANY(CAST(:projection_ids AS bigint[]))" if projection_ids is not None else ""}
          {"AND a.job_id IS NULL AND a.status<>'closed'" if unassigned_only else ""}
          AND (CAST(:job AS bigint) IS NULL OR a.job_id=:job)
          AND (cardinality(CAST(:jobs AS bigint[]))=0 OR a.job_id=ANY(CAST(:jobs AS bigint[])))
          AND (cardinality(CAST(:followup_values AS text[]))=0 OR recent.body=ANY(CAST(:followup_values AS text[])))
          AND (CAST(:followup AS text) IS NULL OR (recent.body IS NOT NULL)=(:followup='recorded'))
          AND (CAST(:department AS bigint) IS NULL OR a.handling_department_id=:department)
          {parse_filter} {stage_filter} {" ".join(talent_filters)}
          {"AND recruitment_stalled(a.id)" if request.stalled else ""}
    """
    if (talent_pool and auth.role=="super_admin" and not request.job_id and not request.job_ids
            and not request.department_id and not request.stage_key and not request.stalled
            and not request.application_id and not request.followup and not request.followup_values
            and request.parse_status in (None,"published") and not norm(request.ability_query)):
        scoped += f"""
            UNION ALL
            SELECT -t.id,t.candidate_id,t.active_version_id,NULL::bigint,'入职归档','closed',t.entered_at,
                   NULL::bigint,t.active_version_id,1,'hired',NULL::bigint,NULL::text,NULL::text,NULL::bigint,
                   true,t.id,t.status,t.status_label,t.updated_at,t.onboarding_source_path
            FROM talent t
            WHERE t.source_application_id IS NULL AND t.onboarding_source_path IS NOT NULL AND t.removed_at IS NULL
              {" ".join(talent_filters)}
        """
    sql = "WITH scoped AS (" + scoped + ")"
    source = "scoped"
    archive_lookup = ""
    if norm(request.semantic_query):
        params["semantic_ids"], semantic_degraded = search_applications(
            session, f"SELECT * FROM ({scoped}) source WHERE archive_path IS NULL", request.semantic_query, allowed, params,
            prefilter=compact and not talent_pool,
        )
        if talent_pool and ("profile.name","search") in allowed:
            params["archive_name"] = _like(norm(request.semantic_query))
            archive_lookup = " OR (q.archive_path IS NOT NULL AND lower(q.name) LIKE :archive_name ESCAPE '!')"
        where.append(f"(q.id=ANY(CAST(:semantic_ids AS bigint[])){archive_lookup})")
    if where:
        categories = {tag.split(":", 1)[0] for tag in all_tags} | range_categories
        features = {
            "degrees": education if "degree" in categories else "ARRAY[]::text[]",
            "schools": school if any(tag.startswith("school:") and tag != "school:qs_top100" for tag in all_tags) else "ARRAY[]::text[]",
            "qs_rank": best_qs_rank if "school:qs_top100" in all_tags else "NULL::smallint",
            "skills": skills if "skill" in categories else "ARRAY[]::text[]",
            "capabilities": f"""{capabilities} || ARRAY(
                SELECT DISTINCT 'skill:'||k.skill_id FROM resume_skill k
                WHERE k.version_id=a.version_id AND {trusted_skill}
            )""" if "capability" in categories else "ARRAY[]::text[]",
            "main_language": main_language if "language" in categories else "NULL::text",
            "domains": domains if "domain" in categories else "ARRAY[]::text[]",
            "gender": "(SELECT g.gender FROM resume_card_private g WHERE g.version_id=a.version_id)"
                      if "gender" in categories else "NULL::text",
            "work_months": f"({_months('a',lower_bound=True)})" if "experience" in categories else "NULL::bigint",
            "salary_midpoint": salary if "salary" in categories else "NULL::integer",
        }
        projection = ",".join(f"{value} AS {key}" for key, value in features.items())
        requires_profile = request.missing_name or candidate_name or groups or archive_lookup
        profile_details = f"{display_name} AS name,p.target_role," if requires_profile else ""
        profile_join = "LEFT JOIN resume_profile p ON p.version_id=a.version_id" if requires_profile else ""
        if profile_fields:
            profile_join += " AND p.version_id=ANY(CAST(:keyword_profile_hits AS bigint[]))"
        card_scope = "scoped"
        remaining_where = where
        if batch_keyword_records:
            keyword_filters = " AND ".join(where[:keyword_filter_count])
            sql += f""", keyword_scope AS MATERIALIZED (
                SELECT q.* FROM (
                    SELECT a.*{"," + profile_details.rstrip(",") if profile_details else ""}
                    FROM scoped a {profile_join}
                ) q WHERE {keyword_filters}
            )"""
            card_scope = "keyword_scope"
            profile_details = profile_join = ""
            remaining_where = where[keyword_filter_count:]
        conditions = " AND ".join(remaining_where) or "true"
        sql += f""", conditions AS (
            SELECT a.*,{profile_details}{projection}
            FROM {card_scope} a {profile_join}
        ),         matched AS (
            SELECT q.id,q.candidate_id,q.version_id,q.job_id,q.job_title,q.status,q.submitted_at,q.pending_version_id,q.submitted_version_id,
                   q.workflow_version,q.recruitment_stage,q.interview_round_id,q.interview_round_name,q.latest_note,q.evidence_order,
                   q.in_talent,q.talent_id,q.talent_status,q.talent_status_label,q.talent_updated_at,q.archive_path
            FROM conditions q WHERE {conditions}
        )"""
        source = "matched"
        if groups and len(where)==len(groups) and not talent_pool and not request.followup and not request.followup_values:
            revision, score_revision = session.execute(text("""
                SELECT search_revision,workspace_score_revision FROM search_state WHERE singleton
            """)).one()
            fingerprint = hashlib.sha256(json.dumps([
                auth.departments,unassigned_only,request.model_dump(mode="json",exclude={"page","size","sort"}),groups,
            ],sort_keys=True).encode()).hexdigest()
            cache_key = f"rs:card-keyword:v3:{auth.user_id}:{auth.perm_version}:{revision}:{policy}:{score_revision}:{fingerprint}"

            def match_keyword_ids():
                params.update(_keyword_prefilter(session, scoped, groups, profile_fields, params))
                return list(session.execute(text(sql+" SELECT id FROM matched"),params).scalars())

            ids, _ = _cached_rank(cache_key, match_keyword_ids)
            params["keyword_applications"] = ids
            sql = f"""WITH scoped AS ({scoped}), matched AS (
                SELECT * FROM scoped WHERE id=ANY(CAST(:keyword_applications AS bigint[]))
            )"""
        elif batch_keyword_records:
            params.update(_keyword_prefilter(session, scoped, groups, profile_fields, params))
    ability_degraded = False
    if norm(request.ability_query):
        if ("skill.name", "filter") not in allowed:
            raise HTTPException(403, "能力搜索未获授权")
        params["ability_versions"], ability_degraded = ability_rank(
            session, auth.departments, request, policy, talent_pool=talent_pool,
        )
        sql += f""", ability_matched AS (
            SELECT a.*, v.rank AS ability_rank FROM {source} a
            JOIN unnest(CAST(:ability_versions AS bigint[])) WITH ORDINALITY v(version_id,rank) USING(version_id)
        )"""
        source = "ability_matched"
    counts = {}
    status_filter = ""
    if talent_pool:
        counts = dict(session.execute(text(sql + f" SELECT talent_status,count(*) FROM {source} GROUP BY talent_status"), params).all())
        if talent_status:
            status_filter = "WHERE talent_status=:talent_status"
            params["talent_status"] = talent_status
    scored = {}
    score_params = {**params, **SCORE_INDEX_PARAMS}
    cached_order = compact and request.sort == "relevance" and not talent_pool
    if cached_order:
        params.update(score_parameters(), workspace_ranks=cached_rank_values())
        sql += f", scored AS ({workspace_rank_sql(source)})"
        source = "scored"
        sort = "relevance_score DESC NULLS LAST,id DESC"
    elif request.sort == "relevance" and not talent_pool:
        applications = session.execute(text(sql + f"""
            SELECT {SCORE_INDEX_COLUMNS} FROM {source} a {SCORE_INDEX_JOINS}
            WHERE a.status<>'closed'
        """), score_params).all()
        scored = workspace_matches(session, auth.departments, applications, policy, allowed, params["end_month"],
                                   defer=defer_matches)
        params["scored_ids"] = list(scored)
        params["scored_scores"] = [item["score"]["total"] for item in scored.values()]
        params["scored_versions"] = [item["version_id"] for item in scored.values()]
        sql += f""", scored AS (
            SELECT a.*,m.score AS relevance_score
            FROM {source} a LEFT JOIN unnest(CAST(:scored_ids AS bigint[]),CAST(:scored_versions AS bigint[]),
                                           CAST(:scored_scores AS double precision[])) m(id,version_id,score)
                     ON m.id=a.id AND m.version_id=a.version_id
        )"""
        source = "scored"
        sort = "relevance_score DESC NULLS LAST,id DESC"
    if "ability_versions" in params:
        sort = "ability_rank, " + sort
    pending_column = ",bool_or(waiting_for_score) OVER() AS matches_pending" if cached_order else ""
    sql += f", slice AS (SELECT *,count(*) OVER() AS total{pending_column} FROM {source} {status_filter} ORDER BY {sort} LIMIT :size OFFSET :offset)"
    # Qualify the ID used by the optional semantic order after the metadata joins.
    sql += metadata.replace("{source}","slice") + " ORDER BY " + sort.replace(",id) NULLS LAST", ",a.id) NULLS LAST")
    rows = session.execute(text(sql), params).mappings().all()
    matches_pending = bool(cached_order and rows and rows[0]["matches_pending"])
    total = rows[0]["total"] if rows else 0
    if talent_pool:
        total = counts.get(talent_status, 0) if talent_status else sum(counts.values())
    elif not rows and request.page > 1:
        total = session.execute(text(sql.rsplit(", slice AS (", 1)[0] + f" SELECT count(*) FROM {source}"), params).scalar_one()
    if cached_order and card_matches:
        page_ids = [row["id"] for row in rows if row["relevance_score"] is not None]
        if page_ids:
            scored = {row.id:row.payload for row in score_inputs(session, auth.departments, application_ids=page_ids)
                      if row.payload is not None and row.payload["score"] is not None}
    if talent_pool and card_matches and rows:
        applications = session.execute(text(f"""
            SELECT {SCORE_INDEX_COLUMNS}
            FROM application a0
            JOIN LATERAL (SELECT a0.id,a0.job_id,a0.active_version_id AS version_id) a ON true
            {SCORE_INDEX_JOINS}
            WHERE a0.id=ANY(CAST(:page_ids AS bigint[])) AND a0.deleted_at IS NULL AND a0.status<>'closed'
        """), {**score_params, "page_ids": [row["id"] for row in rows if row["archive_path"] is None]}).all()
        scored = workspace_matches(session, auth.departments, applications, policy, allowed, params["end_month"])
    match_legacy = card_matches and not talent_pool and request.sort != "relevance"
    matches = _card_matches(session, rows, preview("skill.name")) if match_legacy and ("skill.name", "filter") in allowed else {}
    enrolled = set()
    if preview("education.period"):
        versions = [row["version_id"] for row in rows
                    if row["version_id"] is not None and not is_graduating_job(row["job_title"])]
        enrolled = enrolled_versions(session, versions)
    inferred = {}
    if preview("education.degree_level") and preview("education.school_raw"):
        inferred = inferred_degrees(session, [row["version_id"] for row in rows
                                             if row["version_id"] is not None and not row["degrees"]])
    response = []
    for row in rows:
        item = dict(row)
        for key in ("current_company","recent_company"):
            if item.get(key) and not valid_work_company(item[key]):
                item[key] = None
        item.pop("total", None)
        item.pop("submitted_version_id", None)
        item.pop("ability_rank", None)
        item.pop("waiting_for_score", None)
        item.pop("matches_pending", None)
        hits = item.pop("evidence_order", None)
        if show_match:
            item["match_percent"] = round(100 * hits / requirement_count) if hits is not None and requirement_count else None
        if card_matches and (request.sort == "relevance" or talent_pool):
            current = scored.get(item["id"]) if talent_pool or item.pop("relevance_score", None) is not None else None
            item["match_score"] = current["score"] if current else None
            item["match_percent"] = current["score"]["total"] if current else None
            item["match_skills"] = current["match_skills"] if current and preview("skill.name") else []
        elif card_matches:
            item.update(matches.get(item["id"], {"match_percent": None, "match_skills": []}))
        item["stage"] = stage(item.pop("recruitment_stage"), item.pop("interview_round_id"), item.pop("interview_round_name"))
        item["page_count"] = item["page_count"] or int(item["legacy_preview"])
        item["tags"] = []
        campus_job = is_graduating_job(item["job_title"])
        if campus_job or item["version_id"] in enrolled:
            item["tags"].append({"id":"student:campus-job" if campus_job else "student:enrolled",
                                 "type":"student","value":"应届生","filterable":False})
        if degree := inferred.get(item["version_id"]):
            item["tags"].append({"id":f"degree:inferred:{degree}", "type":"degree", "value":degree,
                                 "filterable":False, "inferred":True})
        for category, column in (("degree","degrees"),("school","schools"),("domain","domains")):
            if preview(field_map[category]):
                for value in item[column]:
                    item["tags"].append({"id":f"{category}:{value}",
                                         "type":category,"value":value,"filterable": (field_map[category],"filter") in allowed})
            item.pop(column, None)
        qs_rank = item.pop("qs_rank")
        if qs_rank is not None:
            item["tags"].append({"id":"school:qs_top100","type":"school","value":f"qs-{qs_rank}",
                                 "filterable":("education.school_tags","filter") in allowed})
        language = item.pop("main_language")
        groups = item.pop("capabilities")
        if language:
            item["tags"].append({"id":f"language:{norm(language)}","type":"language","value":language,
                                 "filterable":("skill.name","filter") in allowed})
        for group in groups[:4]:
            item["tags"].append({"id":f"capability:{group}","type":"capability","value":capability_names[group],
                                 "filterable":("skill.name","filter") in allowed})
        months = item.pop("work_months")
        if preview("work.period") and months is not None:
            bucket = "under1" if months < 12 else "1to3" if months < 36 else "3to5" if months < 60 else "5plus"
            item["tags"].append({"id":f"experience:{bucket}","type":"experience","value":str(months),
                                 "filterable":("work.period","filter") in allowed})
        response.append(item)
    return {**({"matched_requirements":requirement_count} if show_match else {}),
            **({"counts": counts} if talent_pool else {}),
            "items":response,"total":total,"page":request.page,"size":request.size,
            "available_facets":[category for category in facet_options if (field_map[category],"filter") in allowed],
            "school_filters": ("education.school_tags", "filter") in allowed,
            "semantic_degraded": semantic_degraded, "ability_degraded": ability_degraded,
            **({"matches_pending": True} if matches_pending else {})}
