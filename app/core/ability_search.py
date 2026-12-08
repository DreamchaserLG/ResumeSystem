"""Search authorized resume text directly with BM25 and local dense embeddings."""
import math
import re
from collections import Counter
from functools import lru_cache

from sqlalchemy import text

from app.core.extraction import norm
from app.core.query_embedding import EmbeddingUnavailable, encode_queries
from app.core.screening import VISIBLE
from app.core.vector_index import MODEL_VERSION, SLICE_VERSION

TOKEN = re.compile(r"[\u3400-\u9fff]+|[a-z0-9][a-z0-9_+#.-]*")
ZH_STOP = frozenset(("具有", "负责", "工作", "能力", "熟悉", "相关", "参与", "进行", "使用", "以及", "能够"))
EN_STOP = frozenset(("with", "and", "the", "using", "experience", "skills", "in", "of", "to", "for"))
VECTOR_FLOOR = .65
RRF_CONSTANT = 30


@lru_cache(maxsize=2048)
def frequencies(value):
    counts = Counter()
    for match in TOKEN.findall(value):
        if not match[0].isascii():
            if len(match) == 1:
                counts[match] += 1
            else:
                counts.update(token for index in range(len(match) - 1)
                              if (token := match[index:index+2]) not in ZH_STOP)
        else:
            token = match.rstrip(".-")
            if token and token not in EN_STOP:
                counts[token] += 1
    return counts, sum(counts.values())


def bm25_scores(documents, query):
    terms = frequencies(query)[0]
    if not documents or not terms:
        return {}
    values = {ident: frequencies(body) for ident, body in documents.items()}
    average = sum(length for _, length in values.values()) / len(values) or 1
    weights = {}
    for term in terms:
        df = sum(term in counts for counts, _ in values.values())
        if df:
            weights[term] = math.log1p((len(values) - df + .5) / (df + .5))
    minimum = max(1, math.ceil(len(terms) * .40))
    scores = {}
    for ident, (counts, length) in values.items():
        hits = counts.keys() & weights.keys()
        if len(hits) >= minimum:
            factor = 1.2 * (.4 + .6 * length / average)
            scores[ident] = sum(weights[term] * counts[term] * 2.2 / (counts[term] + factor) for term in sorted(hits))
    return scores


def fuse_ability_ranks(*lanes):
    fused = Counter()
    for lane in lanes:
        rank = 0
        previous = None
        for position, (version, score) in enumerate(sorted(lane.items(), key=lambda pair: (-pair[1], pair[0])), 1):
            if score != previous:
                rank, previous = position, score
            fused[version] += 1 / (RRF_CONSTANT + rank)
    return sorted(fused, key=lambda version: (-fused[version], version))


def ability_lanes(session, departments, request, policy, *, talent_pool=False):
    value = norm(request.ability_query)
    if not value:
        return {}, {}, False
    scope = "JOIN talent t ON t.source_application_id=a.id AND t.removed_at IS NULL" if talent_pool else ""
    job_local = bool(request.job_id or request.job_ids)
    group_job = "a.job_id" if job_local else "NULL::bigint"
    rows = session.execute(text(f"""
        WITH versions AS MATERIALIZED (
            SELECT DISTINCT a.active_version_id AS version_id,{group_job} AS job_id FROM application a {scope}
            WHERE {VISIBLE}
              AND (CAST(:job AS bigint) IS NULL OR a.job_id=:job)
              AND (cardinality(CAST(:jobs AS bigint[]))=0 OR a.job_id=ANY(CAST(:jobs AS bigint[])))
              AND (CAST(:department AS bigint) IS NULL OR a.handling_department_id=:department)
              AND a.active_version_id IS NOT NULL
        )
        SELECT v.version_id,v.job_id,coalesce(s.body,'') AS body,s.source_hash AS extra_hash
        FROM versions v LEFT JOIN resume_ability_input s ON s.version_id=v.version_id AND s.policy_version=:policy
        ORDER BY v.version_id
    """), {"deps": departments, "policy": policy, "job": request.job_id, "jobs": request.job_ids,
           "department": None if job_local else request.department_id}).all()
    by_job = {}
    for row in rows:
        by_job.setdefault(row.job_id, {})[row.version_id] = row.body
    if len(by_job) > 1:
        lexical = {}
        for documents in by_job.values():
            for rank, version in enumerate(fuse_ability_ranks(bm25_scores(documents, value)), 1):
                lexical[version] = max(lexical.get(version, 0), 1 / (RRF_CONSTANT + rank))
    else:
        lexical = bm25_scores(next(iter(by_job.values()), {}), value)
    inputs = {row.version_id: row for row in rows if row.body}
    if not inputs:
        return {}, {}, False
    try:
        vector = encode_queries([value], timeout=4)[value]
    except EmbeddingUnavailable:
        return {}, lexical, True
    dense_rows = session.execute(text("""
        WITH selected AS (
            SELECT * FROM unnest(CAST(:versions AS bigint[]),CAST(:hashes AS text[])) target(version_id,source_hash)
        ), distances AS (
            SELECT c.version_id,1-(e.embedding <=> CAST(:vector AS vector)) AS similarity,false AS extra
            FROM selected s JOIN resume_retrieval_chunk c USING(version_id)
            JOIN resume_chunk_embedding e ON e.chunk_id=c.id AND e.model_version=:model
            WHERE c.policy_version=:policy AND c.slice_version=:slice
            UNION ALL
            SELECT e.version_id,1-(e.embedding <=> CAST(:vector AS vector)),true
            FROM selected s JOIN resume_ability_embedding e USING(version_id,source_hash)
            WHERE e.policy_version=:policy AND e.model_version=:model
        )
        SELECT version_id,max(similarity) AS similarity,bool_or(extra) AS extra_done
        FROM distances GROUP BY version_id
    """), {"versions": list(inputs), "hashes": [row.extra_hash for row in inputs.values()],
           "vector": vector, "policy": policy, "model": MODEL_VERSION, "slice": SLICE_VERSION}).all()
    dense = {row.version_id: row.similarity for row in dense_rows if row.similarity >= VECTOR_FLOOR}
    coverage = {row.version_id: row.extra_done for row in dense_rows}
    incomplete = any(row.version_id not in coverage or row.extra_hash and not coverage[row.version_id]
                     for row in inputs.values())
    return dense, lexical, incomplete


def ability_rank(session, departments, request, policy, *, talent_pool=False):
    dense, lexical, incomplete = ability_lanes(session, departments, request, policy, talent_pool=talent_pool)
    return fuse_ability_ranks(dense, lexical), incomplete
