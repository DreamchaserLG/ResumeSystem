"""岗位目录的手动与定时同步共用同一任务。"""
import logging
from datetime import datetime
from ftplib import Error

from celery import shared_task
from sqlalchemy import text

from app.core import ftp_catalog, ftp_source
from app.core.db import owner_engine
from app.core.ftp_structure import refresh_recruiting_structure
from worker.queues import FTP_UPLOAD, USER_PARSE
from worker.tasks.parse import process_resume

logger = logging.getLogger(__name__)
QUEUE = "ftp_catalog"


def _queue_parses(version_id=None):
    with owner_engine.begin() as connection:
        if not ftp_catalog.lock_catalog(connection):
            if version_id is not None:
                raise ftp_catalog.CatalogBusy
            return 0
        versions = connection.execute(text("""
            SELECT f.version_id
            FROM ftp_catalog_file f
            JOIN resume_version v ON v.id=f.version_id AND v.status='parsing'
            JOIN application a ON a.id=f.application_id AND a.deleted_at IS NULL
              AND f.version_id=coalesce(a.pending_version_id,a.submitted_version_id)
            JOIN ftp_import_request u ON u.path=f.path AND u.sha256=f.sha256
                  AND u.fail_reason IS NULL
            WHERE f.present AND f.managed_application
              AND (CAST(:version AS bigint) IS NULL OR f.version_id=:version)
              AND NOT EXISTS (
                SELECT 1 FROM resume_source_import i
                WHERE i.application_id=a.id AND i.imported_version_id=v.id AND i.source_system IN ('moka134','moka')
              )
              AND NOT EXISTS (SELECT FROM moka_verified_fields m WHERE m.document_id=v.document_id)
            GROUP BY f.version_id
            HAVING max(f.parse_queued_at) IS NULL OR max(f.parse_queued_at)<now()-interval '24 hours'
            ORDER BY f.version_id
        """), {"version": version_id}).mappings().all()
        queued = 0
        for row in versions:
            try:
                process_resume.apply_async(args=[row["version_id"]], queue=USER_PARSE, retry=False)
            except Exception:
                if version_id is not None:
                    raise
                logger.warning("FTP 解析投递暂不可用，保留待对账文件")
                return queued
            connection.execute(text("""
                UPDATE ftp_catalog_file SET parse_queued_at=now() WHERE version_id=:version
            """), {"version": row["version_id"]})
            queued += 1
        return queued


@shared_task(name="worker.register_ftp_upload", queue=FTP_UPLOAD, bind=True, acks_late=True, max_retries=30)
def register_ftp_upload(self, job_id, request_id):
    try:
        version = ftp_catalog.register_manual_upload(job_id, request_id)
    except ftp_source.CatalogError as error:
        with owner_engine.begin() as cn:
            cn.execute(text("""
                UPDATE ftp_import_request SET finished_at=now(), fail_reason=:reason
                WHERE job_id=:job AND request_id=:request AND finished_at IS NULL
            """), {"job": job_id, "request": request_id, "reason": str(error)})
        return {"status": "failed"}
    except (ftp_catalog.CatalogBusy, Error, OSError, EOFError) as error:
        raise self.retry(exc=error, countdown=min(20, 2 + self.request.retries))
    if version is not None:
        try:
            _queue_parses(version)
        except Exception as error:
            raise self.retry(exc=error, countdown=5)
    return {"status": "registered", "version_id": version}


@shared_task(name="worker.reconcile_ftp_uploads", queue=FTP_UPLOAD, ignore_result=True)
def reconcile_ftp_uploads():
    # 回接未收到首次任务的上传，或文件入库后 Redis 暂时不可用的解析。
    with owner_engine.begin() as cn:
        keys = cn.execute(text("""
            SELECT u.job_id,u.request_id FROM ftp_import_request u
            LEFT JOIN resume_version v ON v.id=u.version_id AND v.status='parsing'
            LEFT JOIN ftp_catalog_file f ON f.path=u.path AND f.present AND f.version_id=u.version_id
            WHERE u.fail_reason IS NULL
              AND (u.attempted_at IS NULL OR u.attempted_at<now()-interval '90 seconds')
              AND (u.finished_at IS NULL OR (v.id IS NOT NULL AND f.path IS NOT NULL
                   AND (f.parse_queued_at IS NULL OR f.parse_queued_at<now()-interval '24 hours')))
            ORDER BY u.accepted_at LIMIT 100 FOR UPDATE OF u SKIP LOCKED
        """)).all()
        for job, request_id in keys:
            register_ftp_upload.apply_async(args=[job, str(request_id)], retry=False)
            cn.execute(text("""
                UPDATE ftp_import_request SET attempted_at=now() WHERE job_id=:job AND request_id=:request
            """), {"job": job, "request": request_id})
    if not keys:
        _queue_parses()


@shared_task(name="worker.sync_ftp_job_catalog", queue=QUEUE, acks_late=True, track_started=True)
def sync_ftp_catalog(actor_id=None, *, verify_content=False):
    try:
        result = ftp_catalog.synchronize(actor_id, verify_content=True) if verify_content else ftp_catalog.synchronize(actor_id)
        if result is None:
            return {"status": "busy"}
    except ftp_source.CatalogError as error:
        logger.warning("FTP 目录同步中止：%s", error)
        return {"status": "failed", "message": str(error)}
    except (Error, OSError, EOFError, ValueError, UnicodeError) as error:
        logger.warning("FTP 目录同步失败，异常类型：%s", type(error).__name__)
        return {"status": "failed", "message": "FTP 读取失败，请检查连接和目录权限后重试"}
    except Exception as error:
        logger.error("FTP 目录入库失败，异常类型：%s", type(error).__name__)
        return {"status": "failed", "message": "目录入库失败，本次变更已回滚"}
    try:
        refresh_recruiting_structure()
    except Exception as error:
        logger.warning("FTP 招聘目录快照待刷新，异常类型：%s", type(error).__name__)
    try:
        result["queued"] = _queue_parses()
    except Exception as error:
        logger.error("FTP 简历进入解析队列失败，异常类型：%s", type(error).__name__)
        return {"status": "complete", **result, "message": "目录已同步，暂未提交简历解析，将在下次同步重试"}
    return {"status": "complete", **result}


@shared_task(name="worker.sync_ftp_recruiting_folders", queue=QUEUE, ignore_result=True)
def sync_ftp_recruiting_folders():
    changed = ftp_catalog.synchronize_folders()
    if changed is not None:
        refresh_recruiting_structure()
    return {"status":"complete" if changed is not None else "busy","folders_changed":changed}


@shared_task(name="worker.sync_ftp_job_catalog_nightly", queue=QUEUE, bind=True,
             acks_late=True, max_retries=5)
def sync_ftp_job_catalog_nightly(self):
    result = sync_ftp_catalog.run()
    if result["status"] != "complete":
        logger.warning("凌晨 FTP 同步未完成，稍后补跑，当前状态=%s", result["status"])
        raise self.retry(countdown=300)
    return result


@shared_task(name="worker.delete_ftp_catalog_file", queue=QUEUE, acks_late=True,
             max_retries=10, default_retry_delay=60,
             retry_backoff=True, retry_backoff_max=1800, retry_jitter=True)
def delete_ftp_catalog_file(path: str, removed_at: str | None = None):
    """校验删除请求和文件内容后清理远端；旧任务由周期同步接手。"""
    if removed_at is None:
        return {"status": "skipped", "path": path}
    expected = datetime.fromisoformat(removed_at)
    try:
        with owner_engine.begin() as connection:
            if not ftp_catalog.lock_catalog(connection):
                raise delete_ftp_catalog_file.retry(countdown=60)  # 同步进行中，稍后再试
            row = connection.execute(text(
                "SELECT * FROM ftp_catalog_file WHERE path=:p"), {"p": path}
            ).mappings().first()
            if row is None or row["removed_at"] != expected:
                return {"status": "skipped", "path": path}
            with ftp_source.open_source() as source:
                ftp_source.check_root(source.list(""))
                folder, _, name = path.rpartition("/")
                entry = next((e for e in source.list(folder) if e.name == name), None)
                status = ftp_catalog.finish_removed_file(connection, source, row, entry)
        return {"status": status, "path": path}
    except (ftp_source.CatalogError, Error, OSError, EOFError) as error:
        logger.warning("FTP 文件反向删除失败，将重试：%s（%s）", path, type(error).__name__)
        raise delete_ftp_catalog_file.retry(exc=error)
