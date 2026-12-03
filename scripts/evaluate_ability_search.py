"""Compare direct ability retrieval lanes on the same authorized resume corpus."""
import argparse
import json
from pathlib import Path
from statistics import mean
from time import perf_counter

from sqlalchemy import text

from app.core.ability_search import ability_lanes, fuse_ability_ranks
from app.core.cards import CardQuery
from app.core.db import rls_session
from app.core.screening import _trusted

PROBES = (
    ("Python", ("Python",)),
    ("Docker", ("Docker",)),
    ("JavaScript", ("JavaScript",)),
    ("Kubernetes", ("Kubernetes",)),
    ("PostgreSQL", ("PostgreSQL",)),
    ("Microsoft Excel", ("Excel",)),
    ("容器化发布和服务部署", ("Docker", "Kubernetes")),
    ("编写关系型数据库查询和调整索引", ("PostgreSQL", "MySQL")),
    ("自动整理表格并汇总报表", ("Excel",)),
    ("使用脚本进行数据清洗和自动化处理", ("Python",)),
)
NO_ABILITY_PROBES = ("候选人的联系电话", "这个附件在哪里打开", "海王星轨道周期")


def metrics(ranked, gold):
    return {
        "precision_at_10": len(set(ranked[:10]) & gold) / 10,
        "recall_at_10": len(set(ranked[:10]) & gold) / len(gold),
        "recall_at_50": len(set(ranked[:50]) & gold) / len(gold),
        "returned": len(ranked),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with rls_session(repeatable_read=True) as session:
        deps = session.execute(text("SELECT id FROM department ORDER BY id")).scalars().all()
    cases, negatives = [], []
    with rls_session(departments=deps, repeatable_read=True) as session:
        policy = session.execute(text("SELECT policy_version FROM search_state")).scalar_one()
        for query, names in PROBES:
            gold = set(session.execute(text(f"""
                SELECT DISTINCT k.version_id
                FROM resume_skill k JOIN skill s ON s.id=k.skill_id
                WHERE lower(s.name)=ANY(CAST(:skills AS text[])) AND {_trusted("k","skill.name")}
                  AND EXISTS (SELECT 1 FROM application a WHERE a.active_version_id=k.version_id
                              AND a.deleted_at IS NULL AND a.handling_department_id=ANY(CAST(:deps AS bigint[])))
            """), {"skills": [name.lower() for name in names], "deps": deps}).scalars())
            if not gold:
                continue
            start = perf_counter()
            dense, lexical, incomplete = ability_lanes(session, deps, CardQuery(ability_query=query), policy)
            cases.append({"query": query, "gold_count": len(gold), "latency_ms": round((perf_counter()-start)*1000),
                          "vector_incomplete": incomplete,
                          "bm25": metrics(fuse_ability_ranks(lexical), gold),
                          "vector": metrics(fuse_ability_ranks(dense), gold),
                          "combined": metrics(fuse_ability_ranks(dense, lexical), gold)})
        for query in NO_ABILITY_PROBES:
            dense, lexical, incomplete = ability_lanes(session, deps, CardQuery(ability_query=query), policy)
            negatives.append({"query": query, "bm25": len(lexical), "vector": max(dense.values(), default=None),
                              "combined_returned": len(fuse_ability_ranks(dense, lexical)), "vector_incomplete": incomplete})
    if not cases:
        raise SystemExit("No evidence-backed evaluation queries")
    summary = {lane: {metric: mean(row[lane][metric] for row in cases)
                      for metric in ("precision_at_10","recall_at_10","recall_at_50")}
               for lane in ("bm25","vector","combined")}
    args.output.write_text(json.dumps({"gold": "structured_skill_proxy", "policy_version": policy, "cases": cases,
                                     "means": summary, "unrelated_queries": negatives},
                                     ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
