"""岗位文件夹、同步任务及可见目录。"""
import logging
from ftplib import Error
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.core import ftp_catalog, ftp_source
from app.core.auth import AuthContext, require_auth, require_recruitment_access
from app.core.db import owner_engine
from app.core.ftp_structure import read_catalog_folders
from app.core.onboarding import ARCHIVE_FIRST_YEAR, ARCHIVE_ROOT, archive_level
from app.core.recruitment import JobDetails
from app.core.workflow import fresh_departments
from worker.tasks.ftp_catalog import register_ftp_upload, sync_ftp_catalog

router = APIRouter(prefix="/job-catalog", tags=["岗位文件夹"])
logger = logging.getLogger(__name__)


class FolderInput(BaseModel):
    parent: str = Field(default="", max_length=1000)
    name: str = Field(min_length=1, max_length=255)
    department_id: int | None = Field(default=None, gt=0)
    details: JobDetails | None = None


class FtpDepartmentInput(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class ArchiveFolderInput(BaseModel):
    year: int = Field(ge=ARCHIVE_FIRST_YEAR, le=9999)
    month: int = Field(ge=1, le=12)


def _require_config():
    if not ftp_source.enabled():
        raise HTTPException(503, "FTP 服务尚未配置")


def _admin(auth):
    if auth.role != "super_admin":
        raise HTTPException(403, "需要超级管理员权限")
    with owner_engine.begin() as connection:
        fresh_departments(connection, auth)


@router.get("")
def list_folders(auth: AuthContext = Depends(require_auth)):
    configured = ftp_source.enabled()
    admin = auth.role == "super_admin"
    if not configured:
        return {"enabled": False, "synced_at": None, "folders": []}
    with owner_engine.begin() as connection:
        scope = set(fresh_departments(connection, auth))
        timestamp, entries = read_catalog_folders(connection)
        folders = {row["path"]:row for row in entries}
    visible = set(folders) if admin else set()
    prefixes = auth.folder_prefixes
    if admin or "*" in prefixes:
        visible = set(folders)
    elif prefixes:
        # 子文件夹授权：可见集 = 命中前缀的目录（含授权目录自身）+ 祖先链
        for path in folders:
            if ftp_source.matches_folder_prefix(path, prefixes):
                visible.add(path)
                parent = path.rpartition("/")[0]
                while parent and parent not in visible:
                    visible.add(parent)
                    parent = parent.rpartition("/")[0]
    else:
        for path, folder in folders.items():
            if folder["department_id"] in scope:
                while path and path not in visible:
                    visible.add(path)
                    path = path.rpartition("/")[0]
    return {"enabled": True, "synced_at": timestamp, "folders": [
        # roster：名单类顶层目录（含入职/年份，如「2026入职」），仅作简历归档展示，不算部门/岗位。
        {**folder, "writable": not folder["job_id"] and (admin or folder["department_id"] in scope),
         "roster": ftp_catalog.roster_directory(path.split("/", 1)[0]),
         "archive_level":archive_level(path) if path.split("/", 1)[0]==ARCHIVE_ROOT else None}
        for path, folder in folders.items() if path in visible
    ]}


@router.post("/folders", status_code=201)
def create_folder(body: FolderInput, auth: AuthContext = Depends(require_auth)):
    _require_config()
    try:
        return ftp_catalog.create_folder(body.parent, body.name.strip(), body.department_id, auth, body.details)
    except ftp_source.CatalogError as error:
        raise HTTPException(409, str(error)) from None
    except (Error, OSError, EOFError, ValueError):
        raise HTTPException(502, "FTP 写入失败，请检查连接与目录权限后重试") from None


@router.post("/departments", status_code=201)
def create_department(body: FtpDepartmentInput, auth: AuthContext = Depends(require_auth)):
    _require_config()
    _admin(auth)
    try:
        return ftp_catalog.create_department_folder(body.name.strip(), auth)
    except ftp_source.CatalogError as error:
        raise HTTPException(409, str(error)) from None
    except (Error, OSError, EOFError):
        raise HTTPException(502, "FTP 创建部门失败，请检查连接与目录权限后重试") from None


@router.post("/sync", status_code=202)
def start_sync(auth: AuthContext = Depends(require_auth)):
    _require_config()
    _admin(auth)
    task_id = uuid4()
    try:
        sync_ftp_catalog.apply_async(args=[auth.user_id], task_id=f"ftp-sync-{task_id}", retry=False)
    except Exception as error:
        logger.warning("FTP 同步任务入队失败，异常类型：%s", type(error).__name__)
        raise HTTPException(503, "同步队列暂不可用，请稍后重试") from None
    return {"id": task_id}


@router.get("/sync/{task_id}")
def sync_status(task_id: UUID, auth: AuthContext = Depends(require_auth)):
    _require_config()
    _admin(auth)
    run = sync_ftp_catalog.AsyncResult(f"ftp-sync-{task_id}")
    try:
        state = run.state
        if state == "SUCCESS":
            return run.result
        if state in {"FAILURE", "REVOKED"}:
            return {"status": "failed", "message": "同步任务未完成，请重试"}
    except Exception as error:
        logger.warning("FTP 同步结果读取失败，异常类型：%s", type(error).__name__)
        raise HTTPException(503, "同步队列暂不可用，请稍后重试") from None
    return {"status": "running" if state == "STARTED" else "pending"}


@router.post("/archives/folders", status_code=201)
def create_archive_folder(body: ArchiveFolderInput, auth: AuthContext = Depends(require_recruitment_access)):
    _require_config()
    try:
        return {"path":ftp_catalog.ensure_onboarding_month(body.year,body.month,auth)}
    except ftp_source.CatalogError as error:
        raise HTTPException(409, str(error)) from None
    except (Error, OSError, EOFError, ValueError):
        raise HTTPException(502, "FTP 归档目录创建失败，请稍后重试") from None


@router.get("/archives/files")
def archive_files(folder: str = Query(max_length=1000), auth: AuthContext = Depends(require_recruitment_access)):
    _require_config()
    try:
        return {"items":ftp_catalog.archive_files(folder,auth)}
    except (ftp_source.CatalogError, Error, OSError, EOFError, ValueError):
        raise HTTPException(502, "FTP 归档目录读取失败，请稍后重试") from None


@router.post("/archives/uploads", status_code=201)
def upload_archive_resume(file: UploadFile, folder: str = Query(max_length=1000),
                          auth: AuthContext = Depends(require_recruitment_access)):
    _require_config()
    try:
        return ftp_catalog.upload_archive_resume(folder,file.filename or "",file.file.read(ftp_source.MAX_FILE+1),auth)
    except ftp_source.CatalogError as error:
        raise HTTPException(409, str(error)) from None
    except (Error, OSError, EOFError, ValueError):
        raise HTTPException(502, "FTP 归档上传失败，请稍后重试") from None


@router.post("/jobs/{job_id}/uploads", status_code=201)
def upload_resume(job_id: int, request_id: UUID, file: UploadFile,
                  auth: AuthContext = Depends(require_recruitment_access)):
    _require_config()
    try:
        ftp_catalog.upload_resume(job_id, file.filename or "", request_id, file.file.read(ftp_source.MAX_FILE + 1), auth)
    except ftp_source.CatalogError as error:
        raise HTTPException(409, str(error)) from None
    except (Error, OSError, EOFError, ValueError):
        raise HTTPException(502, "FTP 上传失败，请稍后重试") from None
    try:
        register_ftp_upload.apply_async(args=[job_id, str(request_id)], retry=False)
    except Exception:
        # 上传请求已提交，按分钟对账重新投递。
        logger.warning("FTP 上传登记暂未入队，等待对账")
    return {"status": "stored", "request_id": str(request_id)}


@router.get("/jobs/{job_id}/uploads/{request_id}")
def upload_status(job_id: int, request_id: UUID, auth: AuthContext = Depends(require_recruitment_access)):
    return ftp_catalog.registered_upload_status(job_id, request_id, auth)
