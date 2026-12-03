#!/usr/bin/env python3
"""按部门归档简历（骨架，供 Codex 落地实现）。

设计原则（详见 output/db_sample/部门归档方案-20261202.md）：
  1. **岗位锚定优先**：moka_job_id 覆盖 99.5%，是唯一可靠的主判据。
  2. **平台兜底**：岗位名缺失时用 apply_department（6 个平台），粒度粗但不会错。
  3. **内容只打标不决策**：简历内容推断准确率实测仅 60%-85%，
     且错在相邻平台（健康 vs 医疗）很隐蔽，只允许产出 needs_review 标记。
  4. **不搬 FTP 原件**：只读下载 → sha256 → 去水印 → 写 storage/archive，原件不动。

用法：
    .venv/bin/python scripts/archive_by_department.py --dry-run
    .venv/bin/python scripts/archive_by_department.py --limit 50
    .venv/bin/python scripts/archive_by_department.py            # 全量
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import os
import re
import sys
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.parsing.watermark import strip_pdf_watermark  # noqa: E402

MYSQL = dict(
    host="10.162.0.134", port=13306,
    user="resume", password="rsm12#qa", database="resume_ai",
)
FILE_BASE = "http://10.162.0.134"
ARCHIVE_ROOT = Path("storage/archive")

# 归档时把「平台/专业」做目录的两级；业务线只进索引，不做物理目录
PLATFORM_FALLBACK = "未指定部门"
REVIEW_DIR = "_待人工确认"


@dataclass
class Record:
    resume_id: int
    name: str
    apply_department: str | None
    moka_job_id: str | None
    file_url: str | None
    major: str | None
    current_position: str | None
    # 派生
    job_title: str | None = None
    business_line: str | None = None
    confidence: float = 0.0
    decided_by: str = "platform_fallback"
    needs_review: bool = False
    sha256: str | None = None
    archive_path: str | None = None
    notes: list[str] = field(default_factory=list)


# ---------- 1. 取数 ----------

def fetch_records(limit: int | None) -> list[Record]:
    import pymysql  # 需要 .venv 里有 pymysql

    sql = """
        SELECT r.resume_id, r.name, r.apply_department, r.moka_job_id,
               r.file_url, r.major, r.current_position,
               d.job_title
        FROM res_resume r
        LEFT JOIN moka_job_directory d ON d.moka_job_id = r.moka_job_id
        WHERE r.del_flag = '0'
        ORDER BY r.resume_id
    """
    if limit:
        sql += f" LIMIT {int(limit)}"
    conn = pymysql.connect(**MYSQL, charset="utf8mb4")
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
            return [
                Record(
                    resume_id=row[0], name=row[1], apply_department=row[2],
                    moka_job_id=row[3], file_url=row[4], major=row[5],
                    current_position=row[6], job_title=row[7],
                )
                for row in cur.fetchall()
            ]
    finally:
        conn.close()


# ---------- 2. 业务线判定 ----------

# 内容辅助规则：只产出标签，不决定归属（实测准确率见方案文档第三节）
CONTENT_HINTS = [
    (re.compile(r"药学|临床|医学|护理|中医|针灸|生物"), "生物医药"),
    (re.compile(r"法学|法律"), "法律"),
    (re.compile(r"会计|财务|审计"), "财务"),
    (re.compile(r"计算机|软件|人工智能|算法|信息安全"), "信息技术"),
]


def classify(rec: Record, mapping: dict[str, str]) -> Record:
    """三级判定：岗位锚定 → 平台兜底 → 内容打标。"""
    if rec.job_title and rec.job_title in mapping:
        rec.business_line = mapping[rec.job_title]
        rec.confidence = 0.99
        rec.decided_by = "job_id"
        return rec

    if rec.moka_job_id:
        rec.notes.append(f"有 job_id({rec.moka_job_id[:8]}…) 但缺岗位名")

    if rec.apply_department and rec.apply_department not in ("", PLATFORM_FALLBACK):
        rec.confidence = 0.95
        rec.decided_by = "platform_fallback"
        return rec

    # 走到这里说明平台也缺：只能给内容建议标签，强制人工复核
    rec.confidence = 0.3
    rec.decided_by = "content_hint"
    rec.needs_review = True
    haystack = " ".join(filter(None, [rec.major, rec.current_position]))
    for pattern, label in CONTENT_HINTS:
        if pattern.search(haystack):
            rec.business_line = label
            rec.notes.append(f"内容建议：{label}（仅供参考，不可据此归档）")
            break
    return rec


# ---------- 3. 落盘 ----------

def download(rec: Record) -> bytes | None:
    if not rec.file_url:
        rec.notes.append("无 file_url")
        return None
    url = FILE_BASE + urllib.parse.quote(rec.file_url)
    try:
        return urllib.request.urlopen(url, timeout=30).read()
    except Exception as exc:  # noqa: BLE001
        rec.notes.append(f"下载失败：{exc}")
        return None


def archive(rec: Record, data: bytes, dry_run: bool) -> None:
    """目录结构：平台 / 岗位（或业务线兜底），专业只进索引。

    粒度实测（5271 条）：
      平台              → 平均 753 个/目录，太粗，找不动
      平台 + 岗位        → 平均  40 个/目录，最合适  ← 采用
      平台 + 专业        → 平均 4.5 个/目录（1180 种专业），碎成渣，不可用
    """
    rec.sha256 = hashlib.sha256(data).hexdigest()
    platform = rec.apply_department or PLATFORM_FALLBACK

    if rec.needs_review:
        bucket = REVIEW_DIR
    elif rec.job_title:
        bucket = rec.job_title
    elif rec.business_line:
        bucket = f"{rec.business_line}(待补岗位名)"
    else:
        bucket = "待分配岗位"

    bucket = re.sub(r'[\\/:*?"<>|]', "_", bucket).strip()[:80] or "待分配岗位"
    ext = os.path.splitext(rec.file_url or "")[1] or ".pdf"
    rel = ARCHIVE_ROOT / platform / bucket / f"{rec.sha256[:16]}_{rec.resume_id}{ext}"
    rec.archive_path = str(rel)

    if dry_run:
        return

    rel.parent.mkdir(parents=True, exist_ok=True)
    tmp = rel.with_suffix(rel.suffix + ".tmp")
    tmp.write_bytes(data)

    if rel.suffix.lower() == ".pdf":
        cleaned = rel.with_suffix(".clean.pdf")
        try:
            removed, blocks, out = strip_pdf_watermark(str(tmp), str(cleaned))
            if out:
                tmp.unlink()
                cleaned.replace(rel)
                rec.notes.append(f"去水印 {removed} 处")
        except Exception as exc:  # noqa: BLE001
            rec.notes.append(f"去水印异常，保留原件：{exc}")
    if tmp.exists():
        tmp.replace(rel)


# ---------- 4. 主流程 ----------

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--report", default="output/db_sample/archive_index.csv")
    args = ap.parse_args()

    mapping = load_mapping()
    records = fetch_records(args.limit)
    print(f"待归档 {len(records)} 条，映射规则 {len(mapping)} 条")

    for rec in records:
        classify(rec, mapping)
        if not rec.needs_review:
            data = download(rec)
            if data:
                archive(rec, data, args.dry_run)

    write_report(records, args.report)
    summarize(records)
    return 0


def load_mapping() -> dict[str, str]:
    """title_keyword 规则展开成「岗位名关键词 → 业务线」。"""
    import pymysql

    conn = pymysql.connect(**MYSQL, charset="utf8mb4")
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT match_value, business_line FROM job_business_line_mapping "
                "WHERE match_type='title_keyword' ORDER BY priority"
            )
            return {kw: line for kw, line in cur.fetchall()}
    finally:
        conn.close()


def write_report(records: list[Record], path: str) -> None:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow([
            "resume_id", "name", "platform", "job_title", "business_line",
            "decided_by", "confidence", "needs_review", "sha256",
            "archive_path", "notes",
        ])
        for r in records:
            w.writerow([
                r.resume_id, r.name, r.apply_department or "", r.job_title or "",
                r.business_line or "", r.decided_by, f"{r.confidence:.2f}",
                int(r.needs_review), r.sha256 or "", r.archive_path or "",
                " | ".join(r.notes),
            ])
    print(f"索引已写入 {out}")


def summarize(records: list[Record]) -> None:
    from collections import Counter

    print("\n按判定方式：", Counter(r.decided_by for r in records).most_common())
    print("需人工复核：", sum(1 for r in records if r.needs_review))
    print("按平台：", Counter(r.apply_department or "(空)" for r in records).most_common())
    print("按业务线：", Counter(r.business_line or "(未定)" for r in records).most_common())


if __name__ == "__main__":
    raise SystemExit(main())
