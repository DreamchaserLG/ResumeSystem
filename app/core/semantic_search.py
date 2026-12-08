"""Bilingual resume search and vector matching against curated capabilities."""
import json
import re
from contextlib import contextmanager
from functools import lru_cache
from time import monotonic

from sqlalchemy import text

from app.core.db import owner_engine
from app.core.extraction import norm
from app.core.query_embedding import EmbeddingUnavailable, encode_queries
from app.core.screening import _like, _trusted
from app.core.vector_index import MODEL_VERSION, SLICE_VERSION

# Selected on active resume evidence with scripts/calibrate_capability_threshold.py.
CAPABILITY_THRESHOLD = .57
CAPABILITY_MAX_TAGS = 3
CAPABILITY_SCORE_MARGIN = .10
CAPABILITY_TIME_BUDGET = 6
RESUME_SEARCH_THRESHOLD = .65
ROLE_EMBEDDING_TIMEOUT = 3
CAPABILITY_SEPARATOR = re.compile(r"[,，、;；\n]+")
NON_CAPABILITY_QUERY = re.compile(
    r"(?:请问\s*)?(?:(?:候选人|求职者|个人|简历)(?:的)?\s*)?"
    r"(?:姓名(?:拼写)?|联系电话|手机号码|电话号码|邮箱(?:账号|地址)?|(?:联系|家庭)?地址|邮政编码|"
    r"户籍所在地|(?:期望)?工作城市|工作地点|通勤距离|到岗日期|岗位编号|附件原文件|简历页码|"
    r"面试(?:时间|地点)(?:几点|在哪(?:里)?)?)(?:是多少|是什么|是什么时候|在哪里)?[?？。]?"
)

HR_ALIASES = (
    "人力资源", "人力", "人事", "hr", "hrbp", "hrd", "hrm", "hr business partner",
    "human resources", "human resource", "people operations", "hr manager", "hr director",
    "人力资源业务伙伴", "人力资源合作伙伴", "人资", "hr generalist",
)
HR_EXPERIENCE = "负责招聘、员工关系、绩效管理和人力资源业务伙伴工作"


def role_pattern(value):
    aliases = HR_ALIASES if value in HR_ALIASES else (value,)
    alternatives = []
    for alias in aliases:
        pattern = re.escape(alias)
        if alias[0].isascii() and alias[0].isalnum():
            pattern = r"(?:^|[^a-z0-9])" + pattern
        if alias[-1].isascii() and alias[-1].isalnum():
            pattern += r"(?:$|[^a-z0-9])"
        alternatives.append(pattern)
    return "|".join(alternatives)


@contextmanager
def _prefilter_snapshot(session):
    # 预筛选只返回候选主键，并与校验权限的事务共享一致的数据库快照。
    snapshot = session.execute(text("SELECT pg_export_snapshot()")).scalar_one()
    if not re.fullmatch(r"[0-9A-Fa-f]+-[0-9A-Fa-f]+-[0-9]+", snapshot):
        raise ValueError("无效的 PostgreSQL 快照编号")
    with owner_engine.connect() as connection:
        connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        connection.exec_driver_sql(f"SET TRANSACTION SNAPSHOT '{snapshot}'")
        yield connection


def _prefilter_titles(connection, comparison, allow_name, allowed, params):
    lookups = []
    if allow_name:
        lookups.append(f"SELECT 'name' AS kind,p.version_id FROM resume_profile p WHERE {comparison.format('p.name')}")
    if ("profile.target_role", "search") in allowed:
        lookups.append(f"SELECT 'target' AS kind,p.version_id FROM resume_profile p WHERE {comparison.format('p.target_role')}")
    if ("work.title", "search") in allowed:
        lookups.append(f"SELECT 'work' AS kind,w.version_id FROM resume_work w WHERE {comparison.format('w.title')}")
    hits = {"name": [], "target": [], "work": []}
    if lookups:
        union = " UNION ".join(lookups)
        rows = connection.execute(text(f"""
            SELECT kind,version_id FROM ({union}) lookup
            WHERE version_id=ANY(CAST(:visible_versions AS bigint[]))
        """), params)
        for kind, version_id in rows:
            hits[kind].append(version_id)
    return hits


@lru_cache(maxsize=128)
def _role_query_vector(phrase):
    return encode_queries([phrase], timeout=ROLE_EMBEDDING_TIMEOUT)[phrase]


def search_applications(session, scoped_sql, value, allowed, params, *, prefilter=False):
    value = norm(value)
    if not value:
        return [], False
    if prefilter:
        versions = session.execute(text(f"""
            WITH active AS MATERIALIZED (
                SELECT visible.id,visible.version_id FROM ({scoped_sql}) visible
                WHERE visible.version_id IS NOT NULL
            ), authorized AS MATERIALIZED (
                SELECT DISTINCT a.version_id FROM active a JOIN application_version_history h
                  ON h.application_id=a.id AND h.version_id=a.version_id
            ), remaining AS MATERIALIZED (
                SELECT DISTINCT a.version_id FROM active a
                WHERE NOT EXISTS (SELECT 1 FROM authorized v WHERE v.version_id=a.version_id)
            )
            SELECT version_id FROM authorized
            UNION ALL
            SELECT version_id FROM remaining WHERE app_can_read_resume_version(version_id)
        """), params).scalars().all()
        with _prefilter_snapshot(session) as projection:
            return _search_applications(session, scoped_sql, value, allowed,
                                        {**params, "visible_versions": versions}, projection)
    return _search_applications(session, scoped_sql, value, allowed, params, None)


def _search_applications(session, scoped_sql, value, allowed, params, projection):
    is_hr_alias = value in HR_ALIASES
    params = {**params, "search_like": _like(value)}
    if is_hr_alias:
        params["search_pattern"] = role_pattern(value)
        comparison = "lower({}) ~ :search_pattern"
    else:
        comparison = "{} ILIKE :search_like ESCAPE '!'"
    allow_name = not is_hr_alias and ("profile.name", "search") in allowed
    scoped_titles = projection is not None
    if scoped_titles:
        hits = _prefilter_titles(projection, comparison, allow_name, allowed, params)
        params.update(name_hits=hits["name"], target_hits=hits["target"], work_hits=hits["work"])
    if allow_name and (not scoped_titles or params["name_hits"]):
        name_scope = "AND p.version_id=ANY(CAST(:name_hits AS bigint[]))" if scoped_titles else ""
        names = session.execute(text(f"""
            WITH scoped AS ({scoped_sql})
            SELECT a.id FROM scoped a JOIN resume_profile p USING(version_id)
            WHERE p.name ILIKE :search_like ESCAPE '!' {name_scope}
        """), params).scalars().all()
        if names:
            return names, False

    title_queries = []
    if ("profile.target_role", "search") in allowed and (not scoped_titles or params["target_hits"]):
        target_scope = "AND p.version_id=ANY(CAST(:target_hits AS bigint[]))" if scoped_titles else ""
        title_queries.append(f"""
            SELECT a.id FROM scoped a JOIN resume_profile p USING(version_id)
            WHERE {comparison.format('p.target_role')} {target_scope}
        """)
    if ("work.title", "search") in allowed and (not scoped_titles or params["work_hits"]):
        work_scope = "AND w.version_id=ANY(CAST(:work_hits AS bigint[]))" if scoped_titles else ""
        title_queries.append(f"""
            SELECT a.id FROM scoped a JOIN resume_work w USING(version_id)
            WHERE {comparison.format('w.title')} AND {_trusted('w', 'work.title')} {work_scope}
        """)
    lexical_sql = " UNION ".join([f"SELECT a.id FROM scoped a WHERE {comparison.format('a.job_title')}", *title_queries])
    scope = f"WITH scoped AS MATERIALIZED ({scoped_sql})"
    lexical = session.execute(text(f"{scope} {lexical_sql}"), params).scalars().all()

    role_phrase = HR_EXPERIENCE if is_hr_alias else value
    try:
        vector = _role_query_vector(role_phrase) if scoped_titles else encode_queries(
            [role_phrase], timeout=ROLE_EMBEDDING_TIMEOUT)[role_phrase]
    except EmbeddingUnavailable:
        return lexical, True
    params.update(search_vector=vector, search_distance=1 - RESUME_SEARCH_THRESHOLD,
                  search_model=MODEL_VERSION, search_slice=SLICE_VERSION, lexical=lexical)
    chunk_scope = ""
    if scoped_titles:
        params["chunk_hits"] = projection.execute(text("""
            SELECT c.id FROM resume_retrieval_chunk c
            JOIN resume_chunk_embedding e ON e.chunk_id=c.id AND e.model_version=:search_model
            WHERE c.version_id=ANY(CAST(:visible_versions AS bigint[]))
              AND c.policy_version=:policy AND c.slice_version=:search_slice
              AND (e.embedding <=> CAST(:search_vector AS vector)) <= :search_distance
        """), params).scalars().all()
        chunk_scope = "AND c.id=ANY(CAST(:chunk_hits AS bigint[]))"
    dense = session.execute(text(f"""
        {scope}, remaining AS MATERIALIZED (
            SELECT id,version_id,job_id FROM scoped WHERE NOT id=ANY(CAST(:lexical AS bigint[]))
        ), versions AS (
            SELECT DISTINCT version_id FROM remaining WHERE version_id IS NOT NULL
        ), relevant_versions AS (
            SELECT DISTINCT c.version_id FROM versions v JOIN resume_retrieval_chunk c USING(version_id)
            JOIN resume_chunk_embedding e ON e.chunk_id=c.id AND e.model_version=:search_model
            WHERE c.policy_version=:policy AND c.slice_version=:search_slice {chunk_scope}
              AND (e.embedding <=> CAST(:search_vector AS vector)) <= :search_distance
        ), relevant_jobs AS (
            SELECT DISTINCT r.job_id FROM job_requirement r
            JOIN (SELECT DISTINCT job_id FROM remaining WHERE job_id IS NOT NULL) j USING(job_id)
            WHERE r.model_version=:search_model AND r.kind='role'
              AND (r.embedding <=> CAST(:search_vector AS vector)) <= :search_distance
        )
        SELECT a.id FROM remaining a JOIN relevant_versions v USING(version_id)
        UNION
        SELECT a.id FROM remaining a JOIN relevant_jobs j USING(job_id)
    """), params).scalars().all()
    return [*lexical, *dense], False


@lru_cache(maxsize=4)
def _catalog_vectors(phrases):
    return {phrase: json.loads(vector) for phrase, vector in
            encode_queries(phrases, lane="catalog", timeout=CAPABILITY_TIME_BUDGET - 2).items()}


def capability_catalog(session):
    skills = session.execute(text("SELECT 'skill:'||id AS code,name FROM skill ORDER BY id")).mappings().all()
    skill_names = {norm(skill["name"]) for skill in skills}
    groups = session.execute(text("SELECT code,name FROM capability_group ORDER BY display_order,code")).mappings().all()
    return [
        *[dict(skill, phrases=[norm(skill["name"])]) for skill in skills],
        *[dict(group, phrases=[norm(group["name"]), *(
            [group["code"].replace("_", " ")] if not group["code"].startswith("custom_") else []
        )]) for group in groups if norm(group["name"]) not in skill_names],
    ]


def capability_scores(catalog, query, vectors):
    items = []
    for label in catalog:
        similarity = min(1.0, max(
            sum(a * b for a, b in zip(query, vectors[phrase], strict=True)) for phrase in label["phrases"]))
        items.append({"code": label["code"], "name": label["name"], "similarity": similarity})
    return sorted(items, key=lambda item: -item["similarity"])


def select_capability_matches(scores, threshold):
    if not scores:
        return []
    floor = max(threshold, scores[0]["similarity"] - CAPABILITY_SCORE_MARGIN)
    return [item for item in scores[:CAPABILITY_MAX_TAGS] if item["similarity"] >= floor]


def explicit_capability_matches(catalog, aliases, value):
    by_name = {norm(label["name"]): label for label in catalog}
    by_name.update({alias: by_name[name] for alias, name in aliases.items()
                    if name in by_name and (alias not in by_name or not by_name[alias]["code"].startswith("skill:"))})
    terms = [norm(term) for term in CAPABILITY_SEPARATOR.split(value) if term.strip()]
    hits = [by_name.get(value)] if value in by_name else [by_name.get(term) for term in terms]
    if not hits or any(hit is None for hit in hits):
        return []
    unique = {hit["code"]: hit["name"] for hit in hits}
    return [{"code": code, "name": name, "similarity": None}
            for code, name in list(unique.items())[:CAPABILITY_MAX_TAGS]]


def capability_aliases(session):
    rows = session.execute(text("""
        SELECT a.alias_normalized,s.name FROM skill_alias a JOIN skill s ON s.id=a.skill_id
    """)).all()
    return {alias: norm(name) for alias, name in rows}


def match_capabilities(session, value):
    catalog = capability_catalog(session)
    exact = explicit_capability_matches(catalog, capability_aliases(session), value)
    if exact:
        return {"threshold": CAPABILITY_THRESHOLD, "mode": "exact", "items": exact}
    if NON_CAPABILITY_QUERY.fullmatch(value):
        return {"threshold": CAPABILITY_THRESHOLD, "mode": "rejected", "items": []}
    signature = tuple(sorted({phrase for label in catalog for phrase in label["phrases"]}))
    if not signature:
        return {"threshold": CAPABILITY_THRESHOLD, "items": []}
    try:
        deadline = monotonic() + CAPABILITY_TIME_BUDGET
        vectors = _catalog_vectors(signature)
        query = vectors.get(value)
        if query is None:
            query = json.loads(encode_queries([value], timeout=deadline - monotonic())[value])
    except EmbeddingUnavailable:
        exact = [label for label in catalog if value in label["phrases"]]
        partial = [label for label in catalog if label not in exact and not label["code"].startswith("skill:")
                   and len(value) >= 2 and any(value in phrase or (len(phrase) >= 2 and phrase in value)
                                              for phrase in label["phrases"])]
        return {"threshold": CAPABILITY_THRESHOLD, "mode": "dictionary",
                "items": [{"code": row["code"], "name": row["name"], "similarity": None}
                          for row in (exact or partial)[:CAPABILITY_MAX_TAGS]]}
    scores = capability_scores(catalog, query, vectors)
    return {"threshold": CAPABILITY_THRESHOLD, "items": select_capability_matches(scores, CAPABILITY_THRESHOLD)}
