"""Celery 应用（异步任务队列，M3 起承载解析/OCR/抽取流水线）。"""
from datetime import timedelta

from celery import Celery
from celery.schedules import crontab
from app.core.config import get_settings

settings = get_settings()
celery_app = Celery("resume_system", broker=settings.celery_broker_url, backend=settings.celery_result_backend)
# 同步 API 在请求线程中调用共享任务，线程需要使用同一套队列配置。
celery_app.set_default()

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="Asia/Shanghai",
    enable_utc=True,
    task_track_started=True,
    worker_max_tasks_per_child=50,
    task_time_limit=900,          # 单任务硬超时 15 分钟（M3 解析流水线沿用）
    task_soft_time_limit=840,
)

celery_app.conf.beat_schedule = {}
if settings.resume_drop_dir:
    celery_app.conf.beat_schedule.update({
        "resume-library-daily": {
            "task": "worker.scan_resume_dropdir",
            "schedule": crontab(hour=settings.resume_drop_hour, minute=0),
        }
    })
if settings.resume_ftp_host:
    if settings.resume_ftp_sync_hour is None:
        ftp_scan = timedelta(minutes=settings.resume_ftp_sync_minutes)
        expires = settings.resume_ftp_sync_minutes * 60
    else:
        ftp_scan = crontab(hour=settings.resume_ftp_sync_hour, minute=settings.resume_ftp_sync_minute)
        expires = 3600
    celery_app.conf.beat_schedule["ftp-job-catalog"] = {
        "task": ("worker.sync_ftp_job_catalog_nightly" if settings.resume_ftp_sync_hour is not None
                 else "worker.sync_ftp_job_catalog"),
        "schedule": ftp_scan,
        "options": {"queue": "ftp_catalog", "expires": expires},
    }
    celery_app.conf.beat_schedule["ftp-recruiting-folders"] = {
        "task": "worker.sync_ftp_recruiting_folders",
        "schedule": timedelta(seconds=settings.resume_ftp_directory_sync_seconds),
        "options": {"queue": "ftp_catalog", "expires": settings.resume_ftp_directory_sync_seconds},
    }
    celery_app.conf.beat_schedule["ftp-upload-reconcile"] = {
        "task": "worker.reconcile_ftp_uploads",
        "schedule": timedelta(minutes=1),
        "options": {"queue": "ftp_uploads", "expires": 60},
    }

# 导入任务模块，保证任务注册
from worker.tasks import attachment, ftp_catalog, job_import, parse, ping, scan_dropdir, workspace_matches  # noqa: E402,F401
