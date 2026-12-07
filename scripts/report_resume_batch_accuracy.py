"""按冻结的活动版本顺序，每 500 份汇总覆盖和人工复核准确率。"""
from argparse import ArgumentParser
from itertools import batched
import json
from pathlib import Path

FIELDS = ("name", "school", "company", "phone", "avatar", "work_paragraphs")


def summarize(rows):
    ids = set()
    for number, batch in enumerate(batched(rows, 500), 1):
        metrics = {field: {"covered": 0, "reviewed": 0, "correct": 0, "not_applicable": 0}
                   for field in FIELDS}
        failed = 0
        for row in batch:
            identifier = row["version_id"]
            if identifier in ids:
                raise ValueError("活动版本重复")
            ids.add(identifier)
            failed += row["status"] != "completed"
            for field, counts in metrics.items():
                item = row.get("fields", {}).get(field, {})
                verdict = item.get("verdict")
                if verdict not in (None, "correct", "incorrect", "not_applicable"):
                    raise ValueError("复核结论无效")
                counts["covered"] += item.get("present") is True
                counts["reviewed"] += verdict in ("correct", "incorrect")
                counts["correct"] += verdict == "correct"
                counts["not_applicable"] += verdict == "not_applicable"
        for counts in metrics.values():
            counts["coverage"] = counts["covered"] / len(batch)
            counts["accuracy"] = counts["correct"] / counts["reviewed"] if counts["reviewed"] else None
        yield {"batch": number, "documents": len(batch), "incomplete": failed, "fields": metrics}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path, help="冻结版本顺序的 JSONL，含字段覆盖及独立复核结论")
    args = parser.parse_args()
    with args.manifest.open(encoding="utf-8") as stream:
        reports = list(summarize(json.loads(line) for line in stream if line.strip()))
    print(json.dumps(reports, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
