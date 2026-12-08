"""Persist one match per current resume and job input in PostgreSQL."""
import json
from collections import defaultdict

from redis.exceptions import RedisError
from sqlalchemy import text

from app.core.cache import get_redis
from app.core.db import owner_engine
from app.core.job_match_score import SCORE_VERSION
from app.core.screening import VISIBLE
from app.core.vector_index import DEFINITION_VERSION, MODEL_VERSION, SLICE_VERSION
from app.core.vector_retrieval import candidate_pool, retrieval

BATCH_SIZE = 48
RANK_CACHE_KEY = f"rs:workspace-ranks:{SCORE_VERSION}"
RANK_CACHE_SECONDS = 180
SCORE_STAMP = """
    CASE WHEN jidx.cache_generation IS NOT NULL AND ridx.cache_generation IS NOT NULL THEN
        concat_ws(':',jidx.job_id,a.version_id,jidx.cache_generation,ridx.cache_generation,
                  st.policy_version,st.workspace_score_revision,to_char(now() AT TIME ZONE 'Asia/Shanghai','YYYYMM'))
    END
"""


def score_parameters():
    return {"score_model": MODEL_VERSION, "score_definition": DEFINITION_VERSION, "score_slice": SLICE_VERSION,
            "score_version": SCORE_VERSION}


def score_index_joins(target_job):
    return f"""
        JOIN search_state st ON st.singleton
        LEFT JOIN job_retrieval_index jidx ON jidx.job_id={target_job} AND jidx.model_version=:score_model
          AND jidx.definition_version=:score_definition
        LEFT JOIN resume_retrieval_index ridx ON ridx.version_id=a.version_id AND ridx.model_version=:score_model
          AND ridx.slice_version=:score_slice AND ridx.policy_version=st.policy_version
    """


def score_condition(target_job):
    return f"""
          saved.application_id=a.id AND saved.job_id={target_job}
          AND saved.version_id=a.version_id AND saved.policy_version=st.policy_version
          AND saved.score_version=:score_version AND saved.input_stamp=({SCORE_STAMP})
          AND a.status<>'closed'
    """


def score_joins(target_job):
    return f"""{score_index_joins(target_job)}
        LEFT JOIN workspace_job_score saved ON {score_condition(target_job)}
    """


def refresh_rank_cache():
    """把有效的已评分申请投影为 Redis 中的排序值，详情继续留在数据库。"""
    with owner_engine.connect() as connection:
        rows = connection.execute(text(f"""
            SELECT a.id AS application_id,saved.input_stamp,saved.match_total
            FROM (
                SELECT id,job_id,active_version_id AS version_id,status
                FROM application WHERE deleted_at IS NULL AND job_id IS NOT NULL
                  AND active_version_id IS NOT NULL AND status<>'closed'
            ) a {score_joins('a.job_id')}
            WHERE saved.application_id IS NOT NULL ORDER BY a.id
        """), score_parameters()).mappings().all()
    value = json.dumps([dict(row) for row in rows], separators=(",", ":"))
    try:
        cache = get_redis()
        if cache.get(RANK_CACHE_KEY) == value:
            if cache.expire(RANK_CACHE_KEY, RANK_CACHE_SECONDS):
                return len(rows)
        cache.set(RANK_CACHE_KEY, value, ex=RANK_CACHE_SECONDS)
    except RedisError:
        return None
    return len(rows)


def cached_rank_values():
    try:
        return get_redis().get(RANK_CACHE_KEY) or "[]"
    except RedisError:
        return "[]"


def workspace_rank_sql(source):
    return f"""
        SELECT a.*,coalesce(cache.match_total,saved.match_total) AS relevance_score,
               a.status<>'closed' AND app_client_id() IS NULL AND ({SCORE_STAMP}) IS NOT NULL
                 AND cache.application_id IS NULL AND saved.input_stamp IS NULL AS waiting_for_score
        FROM {source} a {score_index_joins('a.job_id')}
        LEFT JOIN jsonb_to_recordset(CAST(:workspace_ranks AS jsonb))
          AS cache(application_id bigint,input_stamp text,match_total double precision)
          ON cache.application_id=a.id AND cache.input_stamp=({SCORE_STAMP})
             AND a.status<>'closed' AND app_client_id() IS NULL
        LEFT JOIN LATERAL (
            SELECT saved.input_stamp,saved.match_total FROM workspace_job_score saved
            WHERE cache.application_id IS NULL AND {score_condition('a.job_id')}
            OFFSET 0
        ) saved ON true
    """


def score_inputs(session, departments, *, application_id=None, application_ids=None, job_id=None,
                 include_unassigned=False, pending_only=False):
    if include_unassigned:
        target = "target.id"
        jobs = """JOIN job target ON target.id=a.job_id OR
            (a.job_id IS NULL AND target.department_id=a.handling_department_id AND NOT target.hidden)"""
    else:
        target = "a.job_id"
        jobs = ""
    pending = f"AND saved.application_id IS NULL AND ({SCORE_STAMP}) IS NOT NULL" if pending_only else ""
    return session.execute(text(f"""
        WITH scoped AS (
            SELECT a.id,a.job_id,a.active_version_id AS version_id,a.status,a.handling_department_id
            FROM application a
            WHERE {VISIBLE} AND a.status<>'closed' AND a.active_version_id IS NOT NULL
              AND (CAST(:application AS bigint) IS NULL OR a.id=:application)
              AND (CAST(:applications AS bigint[]) IS NULL OR a.id=ANY(CAST(:applications AS bigint[])))
        )
        SELECT a.id,{target} AS job_id,a.version_id,st.policy_version,a.job_id IS NULL AS unassigned,
               ({SCORE_STAMP}) AS stamp,saved.payload
        FROM scoped a {jobs} {score_joins(target)}
        WHERE {target} IS NOT NULL AND (CAST(:job AS bigint) IS NULL OR {target}=:job) {pending}
        ORDER BY a.id,{target}
    """), {**score_parameters(), "deps": departments, "application": application_id,
            "applications":application_ids, "job": job_id}).all()


def stored_match(session, departments, job_id, application_id, *, unassigned=False):
    rows = score_inputs(session, departments, job_id=job_id, application_id=application_id, include_unassigned=unassigned)
    return rows[0].payload if rows else None


def stored_job_ranking(session, departments, job_id, *, unassigned=False):
    session.execute(text("SET LOCAL jit=off"))
    inputs = score_inputs(session, departments, job_id=job_id, include_unassigned=unassigned)
    stored = {row.id:row.payload for row in inputs if row.unassigned==unassigned and row.payload is not None}
    if not stored:
        return None
    pool = candidate_pool(session, {"deps":departments,"job":job_id,"unassigned":unassigned,
                                   "model":MODEL_VERSION,"slice":SLICE_VERSION}, [], None)
    candidates = {row["id"]:stored[row["id"]] for row in pool if row["id"] in stored}
    if not candidates or len(candidates)!=len(pool):
        return None
    source = next(iter(candidates.values())).get("source")
    if not source or source=="pending":
        return None
    order = sorted(candidates,key=lambda key:(
        candidates[key]["score"] is None,
        -(candidates[key]["score"] or {}).get("total",0),
        -key,
    ))
    return {"source":source,"order":order,"candidates":candidates,
            "indexed":sum(row["indexed"] for row in pool),
            "eligible":sum(item.get("eligible",False) for item in candidates.values())}


def write_scores(rows):
    if not rows:
        return 0
    with owner_engine.begin() as connection:
        result = connection.execute(text("""
            INSERT INTO workspace_job_score(application_id,job_id,version_id,policy_version,score_version,input_stamp,payload)
            SELECT a.id,j.id,a.active_version_id,:policy,:score_version,:stamp,CAST(:payload AS jsonb)
            FROM application a JOIN job j ON j.id=:job
            JOIN search_state s ON s.singleton AND s.policy_version=:policy
            WHERE a.id=:application AND a.active_version_id=:version
              AND a.deleted_at IS NULL AND a.status<>'closed'
              AND (a.job_id=j.id OR (a.job_id IS NULL AND a.handling_department_id=j.department_id AND NOT j.hidden))
            ON CONFLICT (application_id,job_id,score_version) DO UPDATE SET
                version_id=excluded.version_id,policy_version=excluded.policy_version,
                input_stamp=excluded.input_stamp,payload=excluded.payload,calculated_at=now()
            WHERE workspace_job_score.input_stamp IS DISTINCT FROM excluded.input_stamp
        """), rows)
        return max(0, result.rowcount)


def refresh_scores(session, departments):
    pending = defaultdict(list)
    for row in score_inputs(session, departments, include_unassigned=True, pending_only=True):
        pending[(row.job_id, row.unassigned)].append(row)
    updated = 0
    for (job_id, unassigned), inputs in pending.items():
        for offset in range(0, len(inputs), BATCH_SIZE):
            batch = inputs[offset:offset + BATCH_SIZE]
            result = retrieval(session, departments, job_id, unassigned=unassigned, workspace_ids=[row.id for row in batch])
            updates = []
            for row in batch:
                item = result["candidates"].get(row.id)
                if item and item["version_id"] == row.version_id:
                    updates.append({"application": row.id, "job": row.job_id, "version": row.version_id,
                                    "policy": row.policy_version, "score_version": SCORE_VERSION, "stamp": row.stamp,
                                    "payload": json.dumps(item, ensure_ascii=False, separators=(",", ":"))})
            updated += write_scores(updates)
    return updated
