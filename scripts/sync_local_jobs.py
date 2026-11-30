"""按部门和岗位名更新已有岗位的资料。"""
import argparse
import json
from collections import defaultdict
from pathlib import Path
from unicodedata import normalize

from sqlalchemy import text

from app.core.db import owner_engine
from app.core.ftp_catalog import lock_catalog
from app.core.recruitment import JobDetails
from app.core.resume_pipeline import bump_search


def title_key(title):
    return "".join(normalize("NFKC", title).split()).casefold()


def update_jobs(connection, records):
    if not lock_catalog(connection):
        raise ValueError("FTP 目录正在同步，请稍后重试")
    existing = defaultdict(list)
    for row in connection.execute(text("""
        SELECT j.id,j.title,d.name AS department FROM job j
        JOIN department d ON d.id=j.department_id WHERE NOT j.hidden AND d.status='active'
        ORDER BY j.id FOR UPDATE OF j
    """)):
        existing[(row.department, title_key(row.title))].append(row.id)
    seen = set()
    updated = missing = 0
    for job in records:
        key = (job["department"], title_key(job["title"]))
        if key in seen or len(existing[key]) > 1:
            raise ValueError("岗位清单或数据库含有重复的部门和岗位组合")
        seen.add(key)
        if not existing[key]:
            missing += 1
            continue
        values = JobDetails.model_validate(job).model_dump(exclude_unset=True)
        if not values:
            continue
        assignments = ",".join(f"{field}=:{field}" for field in values)
        connection.execute(text(f"UPDATE job SET {assignments},updated_at=now() WHERE id=:id"),
                           {**values, "id": existing[key][0]})
        updated += 1
    if updated:
        bump_search(connection)
    return updated, missing


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, help="仓库之外的私有岗位资料 JSON")
    parser.add_argument("--dry-run", action="store_true", help="预览匹配结果并回滚")
    args = parser.parse_args()
    records = json.loads(args.path.read_text(encoding="utf-8"))
    if not isinstance(records, list) or not records:
        parser.error("岗位资料应为非空 JSON 数组")
    try:
        with owner_engine.connect() as connection, connection.begin() as transaction:
            updated, missing = update_jobs(connection, records)
            if args.dry_run:
                transaction.rollback()
    except (KeyError, TypeError, ValueError):
        parser.exit(1, "岗位资料格式、匹配或目录锁校验失败，整批已回滚。\n")
    mode = "预览" if args.dry_run else "已保存"
    print(f"{mode}：匹配并更新 {updated} 个岗位，未匹配 {missing} 个岗位")


if __name__ == "__main__":
    main()
