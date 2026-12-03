"""Compare job-local BM25 with the current lexical lane and prepare a blinded rubric."""
import argparse
import csv
import json
import math
import random
import re
from pathlib import Path
from time import perf_counter

from sqlalchemy import text

from app.core.db import rls_session
from app.core.extraction import norm
from app.core.vector_index import MODEL_VERSION, SLICE_VERSION
from app.core.vector_retrieval import RECALL_SQL, candidate_pool, current_job, rank_lane, skill_hits
from app.core.workspace_scores import score_inputs

TOKEN = re.compile(r"[a-z0-9_+#.]+|[\u3400-\u9fff]|[^\W_]", re.I)
TOP = 10


def bm25(documents, terms, weights):
    lengths = {app_id: len(TOKEN.findall(body)) for app_id, body in documents.items()}
    count = len(documents)
    average = sum(lengths.values()) / max(1, count)
    scores = {}
    for term, weight in terms.items():
        pattern = re.compile(r"(?<![a-z0-9_])" + re.escape(term) + r"(?![a-z0-9_+#])") if term.isascii() else None
        matches = {app_id: (len(pattern.findall(body)) if pattern else body.count(term))
                   for app_id, body in documents.items() if term in body}
        df = sum(tf > 0 for tf in matches.values())
        idf = math.log1p((count - df + .5) / (df + .5))
        for app_id, tf in matches.items():
            if tf:
                length_factor = .4 + .6 * lengths[app_id] / max(1, average)
                scores[app_id] = scores.get(app_id, 0) + weights[weight] * idf * (tf * 2.2) / (tf + 1.2 * length_factor)
    return sorted(scores, key=lambda app_id: (-scores[app_id], -app_id))


def lexical_terms(session, job_id, weights):
    rows = session.execute(text("""
        SELECT r.requirement_no,t.term FROM job_requirement r
        CROSS JOIN LATERAL (
            SELECT unnest(r.terms) AS term
            UNION
            SELECT term_norm FROM search_term_group g JOIN search_term st ON st.group_id=g.id
            WHERE g.enabled AND g.dict_version=(SELECT max(dict_version) FROM search_term_group WHERE enabled)
              AND g.section_type IS NULL
              AND EXISTS (SELECT 1 FROM search_term anchor WHERE anchor.group_id=g.id AND anchor.term_norm=ANY(r.terms))
        ) t WHERE r.job_id=:id AND r.model_version=:model AND r.kind IN ('duty','role','qualification')
    """), {"id": job_id, "model": MODEL_VERSION}).all()
    terms = {}
    for requirement, term in rows:
        term = norm(term)
        if term and (term not in terms or weights[requirement] > weights[terms[term]]):
            terms[term] = requirement
    return terms


def compare_job(session, departments, job_id, total_scores):
    source, requirements = current_job(session, job_id)
    if source is None:
        return None, []
    params = {"deps": departments, "job": job_id, "model": MODEL_VERSION, "slice": SLICE_VERSION, "unassigned": False}
    pool = candidate_pool(session, params, requirements, None)
    documents = dict(session.execute(text("""
        SELECT candidate.id,coalesce(string_agg(sr.text_norm,' ' ORDER BY sr.record_no),'')
        FROM unnest(CAST(:ids AS bigint[]),CAST(:versions AS bigint[])) candidate(id,version_id)
        LEFT JOIN resume_search_record sr ON sr.version_id=candidate.version_id
          AND sr.policy_version=(SELECT policy_version FROM search_state WHERE singleton)
          AND EXISTS (
              SELECT FROM resume_record rr WHERE rr.version_id=sr.version_id AND rr.record_no=sr.record_no
                AND rr.kind IN ('work','project')
          )
        GROUP BY candidate.id
    """), {"ids": [row["id"] for row in pool], "versions": [row["version_id"] for row in pool]}).all())
    weights = {row["requirement_no"]: row["weight"] for row in requirements}
    terms = lexical_terms(session, job_id, weights)
    gates = [item["requirement_no"] for item in requirements if item["mandatory"] and item["kind"] in {"degree", "months"}]
    eligible = [row for row in pool if all(row[f"gate_{number}"] == 1 for number in gates)]
    params.update(applications=[row["id"] for row in eligible], versions=[row["version_id"] for row in eligible])
    eligible_ids = set(params["applications"])
    start = perf_counter()
    edges = {"keyword": {}, "vector": {}}
    for row in session.execute(text(RECALL_SQL), params).mappings():
        edges[row["lane"]][row["application_id"], row["requirement_no"]] = row
    edges["structured"] = {key: {"relevance": 1} for key in skill_hits(session, params, requirements)}
    lanes = {lane: rank_lane(values, weights) for lane, values in edges.items()}
    lane_rankings = {lane: sorted(values, key=lambda app_id: (-values[app_id], -app_id))
                     for lane, values in lanes.items()}
    baseline = lane_rankings["keyword"]
    current_ms = round((perf_counter() - start) * 1000, 1)
    start = perf_counter()
    bm = [app_id for app_id in bm25(documents, terms, weights) if app_id in eligible_ids]
    bm25_ms = round((perf_counter() - start) * 1000, 1)
    scored = [row["id"] for row in pool if total_scores.get(row["id"], {}).get("score") is not None]
    ranked = sorted(scored, key=lambda app_id: (-total_scores[app_id]["score"]["total"], -app_id))
    contrast = []
    for strong, weak in (("duty", "skill"), ("skill", "duty")):
        contrast.extend(sorted(scored, key=lambda app_id: (
            total_scores[app_id]["score"][weak] - total_scores[app_id]["score"][strong], app_id))[:2])
    pool_ids = {app_id for ranking in lane_rankings.values() for app_id in ranking[:TOP]}
    selected = set(documents) if len(documents) < 10 else pool_ids.union(bm[:TOP], ranked[:TOP], contrast)
    before = len(selected)
    if len(documents) >= 10:
        outside = sorted(set(documents) - selected)
        selected.update(random.Random(job_id).sample(outside, min(8, len(outside))))
    rows = [(f"job-{job_id}", job_id, row["id"], row["version_id"], "", "", "")
            for row in pool if row["id"] in selected]
    generation = session.execute(text("""
        SELECT cache_generation FROM job_retrieval_index WHERE job_id=:id AND model_version=:model
    """), {"id": job_id, "model": MODEL_VERSION}).scalar_one()
    return {"job_id": job_id, "job_index_generation": generation,
            "documents": len(documents), "eligible": len(eligible), "terms": len(terms),
            "no_projected_text": sum(not body for body in documents.values()),
            "lexical_hits": len(baseline), "bm25_hits": len(bm),
            "top_10_overlap": len(set(baseline[:TOP]) & set(bm[:TOP])),
            "existing_lanes_top_10": {lane: ranking[:TOP] for lane, ranking in lane_rankings.items()},
            "bm25_ranked_ids": bm[:TOP], "existing_lanes_compute_ms": current_ms, "bm25_compute_ms": bm25_ms,
            "annotation_rows": len(rows), "outside_pool_rows": len(selected) - before,
            "status_counts": {label: sum(
                total_scores.get(row["id"], {}).get("score", {}).get("education_status") == label
                for row in pool if total_scores.get(row["id"], {}).get("score")) for label in ("not_required", "unverified")}}, rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", required=True, type=Path)
    args = parser.parse_args()
    args.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with rls_session(repeatable_read=True) as lookup:
        departments = lookup.execute(text("SELECT id FROM department")).scalars().all()
    results, annotations = [], []
    with rls_session(departments=departments, repeatable_read=True) as session:
        session.execute(text("SET LOCAL jit=off"))
        policy = session.execute(text("SELECT policy_version FROM search_state WHERE singleton")).scalar_one()
        job_ids = session.execute(text("SELECT id FROM job WHERE NOT hidden ORDER BY id")).scalars().all()
        scores = {row.id: row.payload for row in score_inputs(session, departments) if row.payload is not None}
        for job_id in job_ids:
            result, annotations_for_job = compare_job(session, departments, job_id, scores)
            if result:
                results.append(result)
                annotations.extend(annotations_for_job)
    (args.directory / "岗位级BM25离线对照.json").write_text(json.dumps({
        "scope": "linked_active_applications", "policy_version": policy,
        "keyword_terms": "current_job_requirement_terms_and_synonyms",
        "bm25_inputs": "authorized_work_project_search_projection", "k1": 1.2, "b": .6, "human_grades": 0,
        "jobs": results,
    }, ensure_ascii=False, indent=2) + "\n")
    with (args.directory / "候选相关性待标注.csv").open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.writer(stream)
        writer.writerow(("查询编号", "岗位ID", "申请ID", "简历版本ID", "相关性0-2", "资格状态", "备注"))
        writer.writerows(annotations)
    print(f"Jobs {len(results)}, documents {sum(job['documents'] for job in results)}, annotation rows {len(annotations)}")


if __name__ == "__main__":
    main()
