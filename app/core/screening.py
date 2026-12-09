"""M6 structured screening and per-experience keyword ranking."""
from datetime import date
import hashlib
import json
from secrets import token_hex
from threading import BoundedSemaphore
from time import monotonic, sleep
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from redis.exceptions import RedisError
from sqlalchemy import text

from app.parsing.watermark import export_lines_at, strip_export_text
from app.core.cache import get_redis
from app.core.db import authorized_version_ids, owner_engine, prefilter_snapshot
from app.core.extraction import NARRATIVE_FIELDS, norm
from app.core.resume_text import valid_work_company

Status = Literal["match", "review", "reject", "no_text"]
LEVELS = ("high_school", "associate", "bachelor", "master", "phd")
LIMIT_FALLBACK = BoundedSemaphore(4)
CACHE_WAIT_SECONDS = 3
UNLOCK = "if redis.call('GET',KEYS[1]) == ARGV[1] then return redis.call('DEL',KEYS[1]) end"
VISIBLE = "a.deleted_at IS NULL AND a.handling_department_id=ANY(CAST(:deps AS bigint[]))"
RANK_SCOPE = f"""
    SELECT a.id,a.candidate_id,a.submitted_at,a.active_version_id AS version_id
    FROM application a WHERE {VISIBLE} AND (CAST(:job AS bigint) IS NULL OR a.job_id=:job)
"""
SEARCH_REVISION = text("""
    SELECT policy_version,search_revision,workspace_score_revision FROM search_state WHERE singleton
""")


class SearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: int | None = Field(default=None, gt=0)
    keywords: list[str] = Field(default_factory=list, max_length=8)
    section: Literal["work", "internship", "project", "education", "summary"] | None = None
    degree: Literal["high_school", "associate", "bachelor", "master", "phd"] | None = None
    skill: str | None = Field(default=None, max_length=80)
    company: str | None = Field(default=None, max_length=120)
    city: str | None = Field(default=None, max_length=80)
    school_tag: str | None = Field(default=None, max_length=80)
    min_months: int | None = Field(default=None, gt=0, le=720)
    same_experience: bool = True
    as_of: date = Field(default_factory=date.today)
    status: Status = "match"
    limit: int = Field(default=20, gt=0, le=100)
    offset: int = Field(default=0, ge=0, le=5000)


def _trusted(alias, key):
    return f"""
      (EXISTS (SELECT 1 FROM resume_evidence_link e JOIN resume_source_span s USING(version_id,span_no)
        WHERE e.version_id={alias}.version_id AND e.record_no={alias}.record_no
          AND e.field_key='{key}' AND NOT s.is_sensitive AND s.span_kind <> 'photo'
          AND e.start_offset >= 0 AND e.end_offset > e.start_offset AND e.end_offset <= char_length(s.raw_text))
      OR EXISTS (SELECT 1 FROM resume_record r
        WHERE r.version_id={alias}.version_id AND r.record_no={alias}.record_no
          AND '{key}'=ANY(r.moka_source_fields)))
      AND NOT EXISTS (SELECT 1 FROM resume_field_issue i WHERE i.version_id={alias}.version_id
        AND i.record_no={alias}.record_no AND i.field_key='{key}')
    """


def _terms(session, inputs):
    words = list(dict.fromkeys(norm(value) for value in inputs.keywords if norm(value)))
    if any(len(word) > 100 for word in words):
        raise HTTPException(422, "单个关键词最多 100 字符")
    versions = session.execute(text("SELECT coalesce(max(dict_version),0) FROM search_term_group WHERE enabled")).scalar_one()
    groups = []
    for word in words:
        synonyms = session.execute(text("""
            SELECT DISTINCT t.term_norm FROM search_term_group g JOIN search_term t ON t.group_id=g.id
            WHERE g.enabled AND g.dict_version=:version AND (g.section_type IS NULL OR
                g.section_type=CAST(:section AS text) OR CAST(:section AS text) IS NULL)
              AND EXISTS (SELECT 1 FROM search_term orig WHERE orig.group_id=g.id AND orig.term_norm=:word)
            ORDER BY t.term_norm LIMIT 40
        """), {"version": versions, "section": inputs.section, "word": word}).scalars().all()
        groups.append((word, [word, *[term for term in synonyms if term != word]]))
    return versions, groups


def _like(value):
    return "%" + value.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"


def _months(alias, *, lower_bound=False):
    trusted = _trusted("w", "work.period")
    result = "(SELECT sum(upper(r)-lower(r)) FROM unnest(low) r)" if lower_bound else f"""CASE
          WHEN coalesce((SELECT sum(upper(r)-lower(r)) FROM unnest(low) r),0) >= :months THEN 1
          WHEN total>0 AND incomplete=0 AND NOT EXISTS (
            SELECT 1 FROM resume_field_issue i WHERE i.version_id={alias}.version_id
            AND i.field_key IN ('work.period','work.company'))
            AND coalesce((SELECT sum(upper(r)-lower(r)) FROM unnest(high) r),0) < :months THEN -1
          ELSE 0 END"""
    return f"""
        WITH intervals AS (
            SELECT
                CASE WHEN {trusted} THEN COALESCE(
                    extract(year FROM w.start_date)::int*12+extract(month FROM w.start_date)::int-1,
                    CASE WHEN w.start_period_raw ~ '^[0-9]{{4}}$' THEN w.start_period_raw::int*12 END) END AS s,
                CASE WHEN {trusted} THEN CASE WHEN w.is_current THEN :end_month ELSE COALESCE(
                    extract(year FROM w.end_date)::int*12+extract(month FROM w.end_date)::int,
                    CASE WHEN w.end_period_raw ~ '^[0-9]{{4}}$' THEN w.end_period_raw::int*12+12 END) END END AS e,
                CASE WHEN w.start_date IS NULL THEN 11 ELSE 0 END AS start_uncertainty,
                CASE WHEN w.end_date IS NULL AND NOT w.is_current THEN 11 ELSE 0 END AS end_uncertainty
            FROM resume_work w
            WHERE w.version_id={alias}.version_id AND w.employment_type IS DISTINCT FROM 'internship'
        ), totals AS (
            SELECT range_agg(int4range(s+start_uncertainty, least(e-end_uncertainty,:end_month)))
                       FILTER (WHERE s+start_uncertainty < least(e-end_uncertainty,:end_month) AND s IS NOT NULL AND e IS NOT NULL) AS low,
                   range_agg(int4range(s,least(e,:end_month)))
                       FILTER (WHERE s < least(e,:end_month) AND s IS NOT NULL AND e IS NOT NULL) AS high,
                   count(*) AS total, count(*) FILTER (WHERE s IS NULL OR e IS NULL) AS incomplete
            FROM intervals
        )
        SELECT {result} FROM totals
    """


def _check_permissions(session, inputs, policy):
    asked = {key for key, value in (
        ("education.degree_level", inputs.degree), ("skill.name", inputs.skill),
        ("work.company", inputs.company), ("profile.city", inputs.city),
        ("education.school_tags", inputs.school_tag), ("work.period", inputs.min_months)
    ) if value is not None}
    if asked:
        allowed = set(session.execute(text("""
            SELECT p.field_key FROM field_usage_policy p JOIN field_definition f USING(field_key)
            WHERE p.policy_version=:p AND p.purpose='filter' AND p.allowed AND f.status='active'
        """), {"p": policy}).scalars())
        if not asked <= allowed:
            raise HTTPException(403, "有筛选字段未获授权")
    if inputs.school_tag and (not inputs.job_id or not session.execute(text("""
        SELECT 1 FROM job_school_filter WHERE job_id=:j AND tag_code=:tag
    """), {"j": inputs.job_id, "tag": inputs.school_tag}).first()):
        raise HTTPException(403, "此岗位未批准该院校标签筛选条件")


def _rank(session, auth, inputs, policy, groups):
    # RLS expands the correlated checks. For short interactive queries compilation dominates execution.
    session.execute(text("SET LOCAL jit=off"))
    params = {
        "deps": auth.departments, "job": inputs.job_id, "policy": policy, "target": inputs.status,
        "limit": inputs.limit, "offset": inputs.offset, "section": inputs.section,
    }
    criteria = []
    experience = []
    necessary = []
    if inputs.degree:
        params["degree"] = LEVELS.index(inputs.degree) + 1
        ranks = "array_position(ARRAY['high_school','associate','bachelor','master','phd'],e.degree_level)"
        trust = _trusted("e", "education.degree_level")
        meets = f"""CASE WHEN EXISTS (SELECT 1 FROM resume_education e WHERE e.version_id=a.version_id
                       AND {ranks} >= :degree AND {trust} OFFSET 0) THEN 1"""
        insufficient = "" if inputs.status == "match" else f"""
             WHEN EXISTS (SELECT 1 FROM resume_education e WHERE e.version_id=a.version_id
                       AND {ranks} < :degree AND {trust})
                  AND NOT EXISTS (SELECT 1 FROM resume_field_issue i WHERE i.version_id=a.version_id
                      AND i.field_key IN ('education.degree_level','education.school_raw'))
                  AND NOT EXISTS (SELECT 1 FROM resume_education e WHERE e.version_id=a.version_id
                      AND ({ranks} IS NULL OR NOT ({trust}))) THEN -1"""
        criteria.append(meets + insufficient + " ELSE 0 END")
    if inputs.city:
        params["city"] = norm(inputs.city)
        trust = _trusted("p", "profile.city")
        criteria.append(f"""coalesce((SELECT CASE WHEN lower(p.city)=:city THEN 1 ELSE -1 END FROM resume_profile p
                        WHERE p.version_id=a.version_id AND p.city IS NOT NULL AND {trust} LIMIT 1),0)""")
    if inputs.company:
        params["company"] = norm(inputs.company)
        company_source = "FROM resume_work w WHERE w.version_id={version} AND lower(w.company)=:company"
        company = f"""EXISTS (SELECT 1 {company_source} AND {_trusted("w","work.company")}{{record}})"""
        experience.append((company, "w.record_no"))
        necessary.append("""
            SELECT w.version_id FROM resume_work w WHERE lower(w.company)=:company
              AND w.version_id=ANY(CAST(:versions AS bigint[]))
        """)
    if inputs.skill:
        params["skill_ids"] = session.execute(text("""
            SELECT id FROM skill WHERE lower(name)=:skill
            UNION SELECT skill_id FROM skill_alias WHERE alias_normalized=:skill
        """), {"skill":norm(inputs.skill)}).scalars().all()
        restrict = ""
        if inputs.section in {"work", "internship", "project"}:
            restrict = """AND EXISTS (
                SELECT 1 FROM resume_record p LEFT JOIN resume_work w USING(version_id,record_no)
                WHERE p.version_id=k.version_id AND p.record_no=k.parent_record_no AND (
                    (:section='project' AND p.kind='project')
                    OR (:section='work' AND p.kind='work' AND w.employment_type IS DISTINCT FROM 'internship')
                    OR (:section='internship' AND p.kind='work' AND w.employment_type='internship')
                ))"""
        skill_source = """FROM resume_skill k WHERE k.version_id={version}
                          AND k.skill_id=ANY(CAST(:skill_ids AS bigint[]))"""
        skill = f"""EXISTS (SELECT 1 {skill_source} AND {_trusted("k","skill.name")} {restrict}{{record}})"""
        experience.append((skill, "k.parent_record_no"))
        necessary.append("""
            SELECT k.version_id FROM resume_skill k WHERE k.skill_id=ANY(CAST(:skill_ids AS bigint[]))
              AND k.version_id=ANY(CAST(:versions AS bigint[]))
        """)
    if experience and inputs.same_experience and (len(experience) > 1 or groups):
        conditions = " AND ".join(rule.format(version="p.version_id", record=f" AND {column}=p.record_no")
                                  for rule, column in experience)
        criteria.append(f"CASE WHEN EXISTS (SELECT 1 FROM resume_record p WHERE p.version_id=a.version_id AND {conditions}) THEN 1 ELSE 0 END")
    else:
        criteria.extend(f"CASE WHEN {rule.format(version='a.version_id', record='')} THEN 1 ELSE 0 END"
                        for rule, _ in experience)
    if inputs.school_tag:
        params["tag"] = inputs.school_tag
        criteria.append(f"""CASE WHEN EXISTS (SELECT 1 FROM resume_education e JOIN school_tag t USING(school_id)
                        WHERE e.version_id=a.version_id AND t.scope='school' AND t.tag_code=:tag
                          AND {_trusted("e","education.school_raw")}) THEN 1 ELSE 0 END""")
    if inputs.min_months:
        params["months"] = inputs.min_months
        params["end_month"] = inputs.as_of.year * 12 + inputs.as_of.month
        criteria.append(f"({_months('a')})")
    hard = "LEAST(" + ",".join(["1", *criteria]) + ")"
    match_conditions, scoring = [], []
    for index, (primary, terms) in enumerate(groups):
        params[f"primary{index}"] = _like(primary)
        scoring.append(f"(p.text_norm LIKE :primary{index} ESCAPE '!')::int")
        alternatives = []
        for sub, term in enumerate(terms):
            key = f"term{index}_{sub}"
            params[key] = _like(term)
            alternatives.append(f"p.text_norm LIKE :{key} ESCAPE '!'")
        match_conditions.append("(" + " OR ".join(alternatives) + ")")
    if groups and inputs.same_experience:
        for rule, column in experience:
            match_conditions.append(rule.format(version="p.version_id", record=f" AND {column}=p.record_no"))
    hit_filter = ""
    if groups:
        joins = ("JOIN resume_record r USING(version_id,record_no) LEFT JOIN resume_work w USING(version_id,record_no)"
                 if inputs.section else "")
        section = ("AND CASE WHEN w.employment_type='internship' THEN 'internship' ELSE r.kind END=:section"
                   if inputs.section else "")
        # resume_search_record 的 RLS 会逐行调用 app_can_read_resume_version，
        # 全表扫描时代价随行数线性放大（实测 89k 行约 22s）。这里先用受 RLS 约束的
        # version 集合限定范围，再用 owner 连接一次性投影命中记录并去重取最优；
        # 只读取有权限的 version，不改变任何可见性判定。
        versions = authorized_version_ids(session, RANK_SCOPE, params)
        hits = []
        if versions:
            with prefilter_snapshot(session) as cn:
                hits = [dict(row) for row in cn.execute(text(f"""
                    SELECT DISTINCT ON (p.version_id) p.version_id AS version_id,
                           p.record_no AS record_no, {'+'.join(scoring)} AS score
                    FROM resume_search_record p {joins}
                    WHERE p.policy_version=:policy
                      AND p.version_id=ANY(CAST(:versions AS bigint[]))
                      {section}
                      AND {' AND '.join(match_conditions)}
                    ORDER BY p.version_id, score DESC, p.record_no
                """), {**params, "versions": list(versions)}).mappings().all()]
        params["hits"] = json.dumps(hits, ensure_ascii=False)
        # status=match 时只有命中记录会成为 match（其余落 no_text/review/reject），
        # 可按命中版本先缩小申请范围，避免对全量申请逐行做 RLS 判定。
        if inputs.status == "match":
            hit_filter = """AND a.active_version_id IN (
                SELECT version_id FROM jsonb_to_recordset(CAST(:hits AS jsonb))
                  AS h(version_id bigint, record_no integer, score double precision))"""
        best = """LEFT JOIN jsonb_to_recordset(CAST(:hits AS jsonb))
            AS hit(version_id bigint, record_no integer, score double precision)
            ON hit.version_id=a.version_id AND a.hard=1"""
        no_text = "WHEN hit.record_no IS NULL THEN 'no_text'"
    else:
        best = "CROSS JOIN (SELECT NULL::integer AS record_no,0 AS score) hit"
        no_text = ""
        if necessary and inputs.status == "match":
            # 先用已有申请和版本权限限定范围。可信字段与同经历条件仍由下方 RLS 查询校验。
            versions = authorized_version_ids(session, RANK_SCOPE, params)
            candidates_sql = " INTERSECT ".join(necessary)
            with prefilter_snapshot(session) as cn:
                params["experience_hits"] = cn.execute(text(f"""
                    SELECT DISTINCT version_id FROM ({candidates_sql}) hits
                """), {**params, "versions": versions}).scalars().all()
            hit_filter = "AND a.active_version_id=ANY(CAST(:experience_hits AS bigint[]))"
    # resume_version 也有逐行 RLS（app_can_read_resume_version），在 scoped 里做
    # 3997 次 LATERAL 会放大成秒级。改为用 owner 连接预取"无解析版本"的集合，
    # 空集合时等价于恒 false，语义仍是"没有解析版本则 hard=0"。
    with prefilter_snapshot(session) as cn:
        no_extractor = cn.execute(text(
            "SELECT id FROM resume_version WHERE extractor_version IS NULL"
        )).scalars().all()
    params["no_extractor"] = list(no_extractor)
    no_version = "a.version_id IS NULL OR a.version_id=ANY(CAST(:no_extractor AS bigint[]))"
    query = f"""
        WITH scoped AS ({RANK_SCOPE} {hit_filter}), hard AS MATERIALIZED (
            SELECT a.*, CASE WHEN {no_version} THEN 0 ELSE {hard} END AS hard FROM scoped a
        ), ranked AS (
            SELECT a.*, hit.record_no,coalesce(hit.score,0) AS score,
                   CASE WHEN a.hard=-1 THEN 'reject' WHEN a.hard=0 THEN 'review'
                     {no_text} ELSE 'match' END AS result FROM hard a {best}
        ), dedup AS (
            SELECT *, row_number() OVER (PARTITION BY result,candidate_id ORDER BY score DESC,submitted_at DESC,id DESC) AS n
            FROM ranked
        )
        SELECT id,version_id,record_no,count(*) OVER () AS total FROM dedup WHERE n=1 AND result=:target
        ORDER BY score DESC,submitted_at DESC,id DESC OFFSET :offset LIMIT :limit
    """
    rows = session.execute(text(query), params).all()
    return [list(row[:3]) for row in rows], rows[0][3] if rows else 0


def read_evidence(session, version, policy, record=None, *, display=False, legacy_exports=None):
    prose = "ARRAY['profile.summary','work.description','project.description','skill.description','source.unassigned']"
    ranges = ""
    start = "coalesce(source.start_offset,e.start_offset)" if display else "e.start_offset"
    end = "coalesce(source.end_offset,e.end_offset)" if display else "e.end_offset"
    if display:
        ranges = f"""
        LEFT JOIN resume_record_source source
          ON e.field_key=ANY({prose}) AND source.version_id=e.version_id
          AND source.record_no=e.record_no AND source.field_key=e.field_key AND source.span_no=e.span_no
        """
    rows = session.execute(text(f"""
        SELECT DISTINCT e.record_no,e.field_key,e.span_no,s.reading_order,{start} AS start_offset,
            s.locator,CASE WHEN s.extraction_method='moka_field' THEN 'moka' ELSE s.extraction_method END AS extraction_method,s.ocr_confidence,
            s.raw_text AS source_text,{end} AS end_offset
        FROM resume_evidence_link e JOIN resume_source_span s USING(version_id,span_no)
        {ranges}
        JOIN field_usage_policy p ON p.field_key=e.field_key AND p.purpose='preview' AND p.policy_version=:p AND p.allowed
        JOIN field_definition f ON f.field_key=e.field_key AND f.status='active'
        WHERE e.version_id=:v AND NOT s.is_sensitive AND s.span_kind<>'photo'
          AND (CAST(:r AS integer) IS NULL OR e.record_no=:r)
          AND {start} >= 0 AND {end} > {start} AND {end} <= char_length(s.raw_text)
          AND (e.field_key<>'skill.description' OR EXISTS (
            SELECT 1 FROM field_usage_policy skill JOIN field_definition d USING(field_key)
            WHERE skill.field_key='skill.name' AND skill.purpose='preview' AND skill.policy_version=:p
              AND skill.allowed AND d.status='active'
          ))
        ORDER BY e.record_no,s.reading_order,e.span_no,start_offset,e.field_key
    """), {"p": policy, "v": version, "r": record}).mappings()
    result = []
    for row in rows:
        lines = export_lines_at(legacy_exports, row["locator"]) if row["extraction_method"] == "pdf_text" else ()
        source = strip_export_text(row["source_text"] or "", preserve_offsets=True, marked_lines=lines)
        value = source[row["start_offset"]:row["end_offset"]]
        if display and row["field_key"] == "work.company" and not valid_work_company(value):
            continue
        if value.strip() and ("█" not in value or display and row["field_key"] in NARRATIVE_FIELDS.values()):
            entry = dict(row)
            del entry["source_text"], entry["end_offset"]
            result.append({**entry, "text": value})
    if display:
        source_fields = session.execute(text("""
            SELECT r.record_no, source.field_key, source.value
            FROM resume_record r
            LEFT JOIN resume_profile p USING(version_id,record_no)
            LEFT JOIN resume_education e USING(version_id,record_no)
            LEFT JOIN resume_work w USING(version_id,record_no)
            CROSS JOIN LATERAL (VALUES
                ('profile.name',p.name),
                ('education.school_raw',e.school_raw),('education.degree_level',e.degree_level),
                ('education.major',e.major),
                ('education.period',concat_ws(' — ',e.start_period_raw,e.end_period_raw)),
                ('work.company',w.company),('work.title',w.title),
                ('work.period',concat_ws(' — ',w.start_period_raw,w.end_period_raw))
            ) source(field_key,value)
            JOIN field_usage_policy policy ON policy.field_key=source.field_key
               AND policy.purpose='preview' AND policy.policy_version=:p AND policy.allowed
            JOIN field_definition f ON f.field_key=source.field_key AND f.status='active'
            WHERE r.version_id=:v AND (CAST(:r AS integer) IS NULL OR r.record_no=:r)
              AND source.field_key=ANY(r.moka_source_fields)
              AND nullif(btrim(source.value),'') IS NOT NULL
            ORDER BY r.record_no,source.field_key
        """), {"p":policy,"v":version,"r":record}).mappings()
        current = {(entry["record_no"],entry["field_key"]) for entry in result if entry["extraction_method"]=="moka"}
        result.extend({"record_no":row["record_no"],"field_key":row["field_key"],"text":row["value"],
                       "extraction_method":"moka","span_no":0,"reading_order":0,"start_offset":0,
                       "locator":{},"ocr_confidence":None} for row in source_fields
                      if (row["record_no"],row["field_key"]) not in current
                      and (row["field_key"] != "work.company" or valid_work_company(row["value"])))
    return result


def read_evidence_batch(session, targets, policy):
    """一次取回多个 (version, record) 的证据，避免逐条查询。

    仅覆盖检索结果使用的非 display 口径，返回 {(version, record): [entry, ...]}。
    与 read_evidence 的差异只在批量：可见性、字段策略、偏移校验完全一致。
    """
    wanted = {(int(version), int(record)) for version, record in targets
              if version is not None and record is not None}
    if not wanted:
        return {}
    targets_json = json.dumps([{"version_id": v, "record_no": r} for v, r in sorted(wanted)])
    rows = session.execute(text("""
        SELECT e.version_id, e.record_no,e.field_key,e.span_no,s.reading_order,e.start_offset AS start_offset,
            s.locator,CASE WHEN s.extraction_method='moka_field' THEN 'moka' ELSE s.extraction_method END AS extraction_method,s.ocr_confidence,
            s.raw_text AS source_text,e.end_offset AS end_offset
        FROM jsonb_to_recordset(CAST(:targets AS jsonb))
               AS t(version_id bigint, record_no integer)
        JOIN resume_evidence_link e ON e.version_id=t.version_id AND e.record_no=t.record_no
        JOIN resume_source_span s ON s.version_id=e.version_id AND s.span_no=e.span_no
        JOIN field_usage_policy p ON p.field_key=e.field_key AND p.purpose='preview' AND p.policy_version=:p AND p.allowed
        JOIN field_definition f ON f.field_key=e.field_key AND f.status='active'
        WHERE NOT s.is_sensitive AND s.span_kind<>'photo'
          AND e.start_offset >= 0 AND e.end_offset > e.start_offset
          AND e.end_offset <= char_length(s.raw_text)
          AND (e.field_key<>'skill.description' OR EXISTS (
            SELECT 1 FROM field_usage_policy skill JOIN field_definition d USING(field_key)
            WHERE skill.field_key='skill.name' AND skill.purpose='preview' AND skill.policy_version=:p
              AND skill.allowed AND d.status='active'
          ))
        ORDER BY e.version_id,e.record_no,s.reading_order,e.span_no,e.start_offset,e.field_key
    """), {"p": policy, "targets": targets_json}).mappings()
    grouped = {}
    for row in rows:
        key = (row["version_id"], row["record_no"])
        if key not in wanted:
            continue
        source = strip_export_text(row["source_text"] or "", preserve_offsets=True, marked_lines=())
        value = source[row["start_offset"]:row["end_offset"]]
        if value.strip() and "█" not in value:
            entry = dict(row)
            del entry["source_text"], entry["end_offset"], entry["version_id"]
            grouped.setdefault(key, []).append({**entry, "text": value})
    return grouped


def _uncached_rank(compute):
    if not LIMIT_FALLBACK.acquire(blocking=False):
        raise HTTPException(429, "查询繁忙，请稍后再试")
    try:
        return compute(), False
    finally:
        LIMIT_FALLBACK.release()


def _cached_rank(key, compute):
    token = token_hex(16)
    lock = key + ":lock"
    deadline = monotonic() + CACHE_WAIT_SECONDS
    owns_lock = False
    try:
        cache = get_redis()
        while not owns_lock:
            existing = cache.get(key)
            if existing is not None:
                return json.loads(existing), True
            owns_lock = bool(cache.set(lock, token, nx=True, ex=8))
            if owns_lock or monotonic() >= deadline:
                break
            sleep(.075)
    except (RedisError, ValueError):
        return _uncached_rank(compute)
    if not owns_lock:
        return _uncached_rank(compute)
    try:
        try:
            existing = cache.get(key)
            if existing is not None:
                return json.loads(existing), True
        except (RedisError, ValueError):
            pass
        value = compute()
        try:
            cache.set(key, json.dumps(value), ex=120 + int(token[:2], 16) % 30)
        except RedisError:
            pass
        return value, False
    finally:
        try:
            cache.eval(UNLOCK, 1, lock, token)
        except RedisError:
            pass


def _check_search_revision(expected):
    with owner_engine.connect() as connection:
        current = connection.execute(SEARCH_REVISION).one()
    if tuple(current) != expected:
        raise HTTPException(409, "简历或字段策略已变化，请重新查询")


def search(session, auth, inputs):
    expected = tuple(session.execute(SEARCH_REVISION).one())
    policy, revision, score_revision = expected
    _check_permissions(session, inputs, policy)
    dictionary, groups = _terms(session, inputs)
    fingerprint = hashlib.sha256(json.dumps([auth.departments, dictionary, inputs.model_dump(mode="json")], sort_keys=True).encode()).hexdigest()
    key = f"rs:search:v3:{auth.user_id}:{auth.perm_version}:{revision}:{policy}:{score_revision}:{fingerprint}"
    (ranks, total), hit = _cached_rank(key, lambda: _rank(session, auth, inputs, policy, groups))
    if not ranks:
        _check_search_revision(expected)
        return {"items": [], "total": total, "cached": hit, "status": inputs.status}
    rows = {r["id"]: dict(r) for r in session.execute(text(f"""
        SELECT a.id,a.candidate_id,a.active_version_id AS version_id,j.title AS job_title,
               CASE WHEN EXISTS (SELECT 1 FROM field_usage_policy WHERE field_key='profile.name'
                   AND purpose='preview' AND policy_version=:policy AND allowed)
                   THEN (SELECT p.name FROM resume_profile p WHERE p.version_id=a.active_version_id
                    AND {_trusted("p","profile.name")} LIMIT 1) END AS name
        FROM application a JOIN job j ON j.id=a.job_id WHERE {VISIBLE} AND a.id=ANY(CAST(:ids AS bigint[]))
    """), {"ids": [row[0] for row in ranks], "deps": auth.departments, "policy": policy}).mappings()}
    evidence_map = read_evidence_batch(
        session, [(version, record) for _, version, record in ranks], policy,
    )
    needles = {term for _, terms in groups for term in terms}
    items = []
    for app_id, version, record in ranks:
        row = rows.get(app_id)
        if row is None or row["version_id"] != version:
            continue
        evidence = list(evidence_map.get((version, record), [])) if record is not None else []
        evidence.sort(key=lambda entry: -sum(term in norm(entry["text"]) for term in needles))
        items.append({**row, "record_no": record, "evidence": evidence[:5]})
    _check_search_revision(expected)
    return {"items": items, "total": total, "cached": hit, "status": inputs.status}
