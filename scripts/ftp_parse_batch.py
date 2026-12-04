"""CentOS 上核对 FTP、分批重解析和汇总状态。"""
from argparse import ArgumentParser
import json

from sqlalchemy import text

from app.core.db import owner_engine
from app.core.extraction import RULE_VERSION
from app.core.workflow import audit, new_version, schedule_parse
from app.parsing.pdf_parser import BASELINE_REPARSE_MARKER, PARSER_VERSION


def parse_counts():
    with owner_engine.connect() as connection:
        inventory = connection.execute(text("""
            SELECT count(*) FILTER (WHERE present) AS present_files,
                   count(*) FILTER (WHERE present AND version_id IS NULL) AS unlinked_files,
                   count(*) FILTER (WHERE removed_at IS NOT NULL) AS pending_removals,
                   coalesce(sum(file_size) FILTER (WHERE present),0) AS bytes
            FROM ftp_catalog_file
        """)).mappings().one()
        versions = connection.execute(text("""
            SELECT v.status, v.extractor_version, count(*) AS applications
            FROM application a JOIN resume_version v ON v.id=coalesce(a.pending_version_id,a.active_version_id,a.submitted_version_id)
            WHERE a.deleted_at IS NULL AND EXISTS (
                SELECT 1 FROM ftp_catalog_file f WHERE f.application_id=a.id AND f.present
            ) GROUP BY v.status,v.extractor_version ORDER BY v.status,v.extractor_version
        """)).mappings()
        failed = connection.execute(text("""
            SELECT d.mime_type, v.fail_reason, count(*) AS applications
            FROM application a
            JOIN resume_version v ON v.id=coalesce(a.pending_version_id,a.active_version_id,a.submitted_version_id)
            JOIN resume_document d ON d.id=v.document_id
            WHERE a.deleted_at IS NULL AND v.status='failed' AND EXISTS (
                SELECT 1 FROM ftp_catalog_file f WHERE f.application_id=a.id AND f.present
            ) GROUP BY d.mime_type,v.fail_reason ORDER BY applications DESC
        """)).mappings()
        return {**inventory, "extractor": RULE_VERSION, "versions": [dict(row) for row in versions],
                "failed": [dict(row) for row in failed],
                "last_sync": connection.execute(text("SELECT synced_at FROM ftp_catalog_state")).scalar_one_or_none()}


def enqueue_reparse(limit, *, retry_failed=False, resume_baseline=False):
    marker = BASELINE_REPARSE_MARKER if resume_baseline else f"ftp-reparse-{RULE_VERSION}"
    with owner_engine.begin() as connection:
        applications = connection.execute(text("""
            SELECT a.id, v.id AS version_id
            FROM application a JOIN resume_version v ON v.id=coalesce(a.pending_version_id,a.active_version_id,a.submitted_version_id)
            JOIN resume_document d ON d.id=v.document_id
            WHERE a.deleted_at IS NULL AND EXISTS (
                SELECT 1 FROM ftp_catalog_file f WHERE f.application_id=a.id AND f.present
            ) AND (
              NOT :baseline AND v.extractor_version IS DISTINCT FROM :rules
              OR :baseline AND d.mime_type='application/pdf' AND a.active_version_id=v.id
                  AND v.parser_version NOT LIKE :parser
              OR :baseline AND :retry AND v.parser_version=:marker
            ) AND (
              (:retry AND v.status='failed' AND v.parser_version=:marker) OR
              (NOT :retry AND v.status IN ('published','failed') AND v.parser_version IS DISTINCT FROM :marker)
            )
            ORDER BY (v.status='failed') DESC, a.id LIMIT :limit FOR UPDATE OF a SKIP LOCKED
        """), {"rules": RULE_VERSION, "marker": marker, "limit": limit, "retry": retry_failed,
               "baseline": resume_baseline, "parser": PARSER_VERSION + "%"}).mappings().all()
        versions = []
        for application in applications:
            if retry_failed:
                version = application["version_id"]
                connection.execute(text("UPDATE resume_version SET status='parsing',fail_reason=NULL WHERE id=:version"),
                                   {"version": version})
            else:
                version = new_version(connection, application["version_id"], "parsing")
                connection.execute(text("UPDATE resume_version SET parser_version=:marker WHERE id=:version"),
                                   {"version": version, "marker": marker})
                connection.execute(text("UPDATE application SET pending_version_id=:version WHERE id=:application"),
                                   {"version": version, "application": application["id"]})
            audit(connection, None, "resume_reparse", application["id"], {"version_id": version, "origin": "ftp_batch"})
            versions.append(version)
    queued, failed = 0, 0
    for version in versions:
        try:
            schedule_parse(version, bulk=resume_baseline)
            queued += 1
        except Exception:
            failed += 1
    return {"queued": queued, "queue_errors": failed, "versions": versions}


def main():
    parser = ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--verify-ftp", action="store_true", help="提交全量原件校验与增量入库")
    actions.add_argument("--enqueue", type=int, metavar="数量", help="为旧规则版本创建重解析任务")
    parser.add_argument("--retry-failed", action="store_true", help="配合 --enqueue 重试本规则失败的批次版本")
    parser.add_argument("--resume-baseline", action="store_true", help="按新基准为已有 FTP PDF 生成清洗和姓名补录版本")
    args = parser.parse_args()
    if args.resume_baseline and args.enqueue is None:
        parser.error("--resume-baseline 要与 --enqueue 一起使用")
    if args.retry_failed and args.enqueue is None:
        parser.error("--retry-failed 要与 --enqueue 一起使用")
    if args.verify_ftp:
        from worker.tasks.ftp_catalog import sync_ftp_catalog

        result = {"task_id": sync_ftp_catalog.apply_async(kwargs={"verify_content": True}, retry=False).id}
    elif args.enqueue is not None:
        if not 1 <= args.enqueue <= 1000:
            parser.error("每批必须为 1 至 1000 份")
        result = enqueue_reparse(args.enqueue, retry_failed=args.retry_failed, resume_baseline=args.resume_baseline)
    else:
        result = parse_counts()
    print(json.dumps(result, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
