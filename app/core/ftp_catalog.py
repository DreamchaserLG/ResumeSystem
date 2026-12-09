"""FTP 目录投影、增量简历入库与目录创建。"""
import hashlib
import re
from collections import defaultdict
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from ftplib import Error
from pathlib import Path, PurePosixPath
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import text

from app.api.uploads import validate_upload
from app.core import ftp_source as ftp
from app.core import ftp_job_description as description
from app.core.db import owner_engine
from app.core.onboarding import ARCHIVE_FIRST_YEAR, ARCHIVE_ROOT, archive_month_date, current_archive_year
from app.core.recruitment import DEFAULT_ROUNDS, RoundInput, save_rounds
from app.core.resume_pipeline import bump_search
from app.core.storage import open_file, save_original
from app.core.talent_onboarding import register_archive_resume
from app.core.workflow import audit, fresh_departments

LOCK = 2316748309
DEPARTMENT_MARKER = re.compile(r"\.resume-job-([1-9][0-9]{0,17})", re.I)
# 名单类顶层目录（如「2026入职」）：入职人员名单、按年份归档的简历收纳目录。
# 它们是简历来源而非组织架构，不参与部门/岗位体系；其中的简历照常同步解析，但 job、部门均为空。
# 日期特征限定为明确的日期模式（入职、年份+年/届/级/批、年-月、纯年份），避免误伤编号类部门名。
ROSTER_PATTERN = re.compile(r"入职|\d{4}\s*[年届级批次]|\d{4}[-/.]\d{1,2}(?!\d)|^\d{4}$")


def roster_directory(name):
    """顶层目录名含「入职」或明确日期模式（如 2026 年）时视为入职名单类目录。"""
    return bool(ROSTER_PATTERN.search(name))


@dataclass
class Folder:
    path: str
    department: int | None
    job: bool
    files: list[ftp.Entry]
    explicit_job: bool = False
    leaf: bool = False


def lock_catalog(connection):
    return connection.execute(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": LOCK}).scalar_one()


def departments(connection):
    return {row.id: row.name for row in connection.execute(text(
        "SELECT id,name FROM department WHERE status='active'"
    ))}


def department_names(active):
    names = {name.casefold(): key for key, name in active.items()}
    names.update({f"部门-{key}": key for key in active})
    return names


def snapshot(source, active, previous, *, keep_unassigned=False, skip_archive_files=False):
    names = department_names(active)
    folders = []

    def scan(path, inherited, depth, roster=False, inside_job=False):
        if depth > ftp.MAX_DEPTH or len(path.encode()) > 1000:
            raise ftp.CatalogError("FTP 目录层级或路径超出限制")
        if skip_archive_files and archive_month_date(path):
            folders.append(Folder(path,None,False,[]))
            return
        entries = source.list(path)
        if not path:
            ftp.check_root(entries)
        children = [entry.name for entry in entries if entry.directory and not entry.name.startswith(".")]
        files = [entry for entry in entries if not entry.directory
                 and not entry.name.startswith(".") and ftp.file_mime(entry.name)]
        markers = [None if entry.directory else DEPARTMENT_MARKER.fullmatch(entry.name)
                   for entry in entries if entry.name.lower().startswith(ftp.JOB_MARKER)]
        portable = next((entry for entry in entries if entry.name.casefold() == ftp.PORTABLE_JOB_MARKER), None)
        if (portable is not None or markers) and not roster:
            if depth < 2 or (markers and (len(markers) != 1 or not markers[0])):
                raise ftp.CatalogError("带部门标记的岗位必须位于子目录中")
            if portable is not None:
                if portable.directory or (inherited is not None and not named_department(path.rpartition("/")[0], inherited, active)):
                    raise ftp.CatalogError("岗位必须位于已识别的部门名称目录下")
                if inherited is None and not keep_unassigned:
                    raise ftp.CatalogError("岗位必须位于已识别的部门名称目录下")
                department = inherited
            else:
                department = int(markers[0][1])
                if department not in active or inherited not in {None, department}:
                    raise ftp.CatalogError("FTP 岗位的部门标记无效或与上级部门不符")
            folders.append(Folder(path, department, department is not None, files, explicit_job=True))
            for name in children:
                scan(ftp.join(path, name), department, depth + 1, inside_job=True)
            return
        if path:
            name = path.rsplit("/", 1)[-1]
            old = previous.get(path)
            old_dept = old["department_id"] if old and old["job_id"] and old["department_id"] in active else None
            if roster:
                department = None
                candidate = None
                is_job = False
            else:
                department = inherited or names.get(name.casefold())
                candidate = inherited or old_dept
                new_leaf = not children and not inside_job and old is None
                is_job = bool(depth >= 2 and candidate and (files or old_dept or new_leaf))
            folders.append(Folder(path, candidate if is_job else department, is_job,
                                  files if is_job or keep_unassigned else [],
                                  leaf=not children and not inside_job and old is None))
            inherited = department
            inside_job = inside_job or is_job
        for name in children:
            scan(ftp.join(path, name), inherited, depth + 1,
                 roster or depth == 0 and roster_directory(name), inside_job)

    scan("", None, 0)
    return folders


def _register_source_departments(connection, folders, actor_id):
    branches = defaultdict(list)
    for folder in folders:
        branches[folder.path.split("/", 1)[0]].append(folder)
    for name, branch in branches.items():
        if len(name) > 80 or roster_directory(name) or any(folder.department is not None for folder in branch):
            continue
        jobs = [folder for folder in branch if "/" in folder.path and (folder.files or folder.explicit_job or folder.leaf)]
        if not jobs:
            continue
        if connection.execute(text("SELECT 1 FROM department WHERE lower(name)=lower(:name)"), {"name": name}).first():
            continue
        department = connection.execute(text("""
            INSERT INTO department(name) VALUES (:name) ON CONFLICT DO NOTHING RETURNING id
        """), {"name": name}).scalar_one_or_none()
        if department is None:
            raise ftp.CatalogError("FTP 目录归属发生并发变化，请重新同步")
        job_paths = {folder.path for folder in jobs}
        for folder in branch:
            folder.department = department
            folder.job = folder.path in job_paths
        audit(connection, actor_id, "department_create", department, {"ftp_path": name}, target_type="department")


def named_department(parent, department, active):
    name = active.get(department)
    return name is not None and name.casefold() in {part.casefold() for part in parent.split("/")}


def _write_folder(connection, folder, previous):
    data = {"path": folder.path, "department": folder.department, "job": None, "managed": False}
    if folder.job:
        if previous and previous["job_id"]:
            if previous["department_id"] != folder.department:
                raise ftp.CatalogError("已有岗位的 FTP 目录不能更换部门")
            data.update(job=previous["job_id"], managed=previous["managed_job"])
            if not previous["present"] and data["managed"]:
                connection.execute(text("UPDATE job SET hidden=false,updated_at=now() WHERE id=:job"), data)
        else:
            data["title"] = folder.path.rsplit("/", 1)[-1]
            if len(data["title"]) > 120:
                raise ftp.CatalogError("FTP 岗位名称不能超过 120 个字符")
            existing = connection.execute(text("""
                SELECT j.id,j.title FROM job j WHERE j.department_id=:department AND NOT j.hidden
                  AND NOT EXISTS (SELECT 1 FROM ftp_catalog_folder f WHERE f.job_id=j.id)
                ORDER BY j.id FOR UPDATE OF j
            """), data)
            matches = [job.id for job in existing if ftp.windows_name(job.title).casefold() == data["title"].casefold()]
            if len(matches) > 1:
                raise ftp.CatalogError("同一部门有多个岗位对应同一文件夹，请先核对岗位名称")
            if len(matches) == 1:
                data["job"] = matches[0]
            else:
                data["job"] = connection.execute(text("""
                    INSERT INTO job(department_id,title,status) VALUES (:department,:title,'paused') RETURNING id
                """), data).scalar_one()
                data["managed"] = True
                save_rounds(connection, data["job"], [RoundInput(name=name) for name in DEFAULT_ROUNDS])
    elif previous and previous["job_id"]:
        raise ftp.CatalogError("已有岗位目录不能新增下级目录或移除部门归属")
    if previous and previous["present"] and all(previous[key] == data[value] for key, value in (
        ("department_id", "department"), ("job_id", "job"), ("managed_job", "managed"),
    )):
        return data["job"], False
    connection.execute(text("""
        INSERT INTO ftp_catalog_folder(path,department_id,job_id,managed_job)
        VALUES (:path,:department,:job,:managed)
        ON CONFLICT(path) DO UPDATE SET department_id=excluded.department_id,job_id=excluded.job_id,
            managed_job=excluded.managed_job,present=true
    """), data)
    return data["job"], True


def _application(connection, params, previous, data, created_objects):
    duplicate = connection.execute(text("""
        SELECT a.id,v.id AS version,EXISTS (SELECT 1 FROM ftp_catalog_file f
                                          WHERE f.application_id=a.id AND f.managed_application) AS managed
        FROM application a JOIN resume_version v ON v.id=coalesce(a.pending_version_id,a.active_version_id,a.submitted_version_id)
        JOIN resume_document d ON d.id=v.document_id
        WHERE a.job_id=:job AND d.sha256=:sha AND a.deleted_at IS NULL
        ORDER BY a.id LIMIT 1 FOR UPDATE OF a
    """), params).mappings().one_or_none()
    if duplicate:
        return duplicate["id"], duplicate["version"], duplicate["managed"]
    owned_id = previous["application_id"] if previous and previous["managed_application"] else None
    application = None
    if owned_id:
        application = connection.execute(text("""
            SELECT a.id,a.candidate_id FROM application a
            WHERE a.id=:id AND a.deleted_at IS NULL AND a.job_id=:job
              AND NOT EXISTS (SELECT 1 FROM ftp_catalog_file f WHERE f.application_id=a.id
                              AND f.present AND f.path<>:path)
            FOR UPDATE OF a
        """), {**params, "id": owned_id}).one_or_none()
    candidate = application.candidate_id if application else connection.execute(
        text("INSERT INTO candidate DEFAULT VALUES RETURNING id")
    ).scalar_one()
    params["candidate"] = candidate
    document = connection.execute(text("""
        SELECT id FROM resume_document WHERE candidate_id=:candidate AND sha256=:sha
    """), params).scalar_one_or_none()
    if document is None:
        key, _ = save_original(uuid4().hex, params["filename"], data)
        created_objects.append(key)
        document = connection.execute(text("""
            INSERT INTO resume_document(candidate_id,object_key,original_filename,mime_type,sha256,file_size)
            VALUES (:candidate,:key,:filename,:mime,:sha,:size) RETURNING id
        """), {**params, "key": key}).scalar_one()
    connection.execute(text("SELECT id FROM resume_document WHERE id=:doc FOR UPDATE"), {"doc": document})
    version = connection.execute(text("""
        INSERT INTO resume_version(document_id,version_no,parser_version)
        SELECT :doc,coalesce(max(version_no),0)+1,'pending'
        FROM resume_version WHERE document_id=:doc RETURNING id
    """), {"doc": document}).scalar_one()
    if application:
        connection.execute(text("""
            UPDATE application SET pending_version_id=:version WHERE id=:id
        """), {"version": version, "id": application.id})
        return application.id, version, True
    application_id = connection.execute(text("""
        INSERT INTO application(job_id,submitted_job_id,candidate_id,submitted_department_id,
                                handling_department_id,submitted_version_id)
        VALUES (:job,:job,:candidate,:department,:department,:version) RETURNING id
    """), {**params, "version": version}).scalar_one()
    return application_id, version, True


def _verify_local_original(connection, version, params, data, created_objects):
    original = connection.execute(text("""
        SELECT d.id,d.object_key,d.sha256 FROM resume_document d
        JOIN resume_version v ON v.document_id=d.id WHERE v.id=:version FOR UPDATE OF d
    """), {"version": version}).mappings().one()
    if original["sha256"] != params["sha"]:
        raise ftp.CatalogError("原件记录与 FTP 指纹不一致")
    try:
        with open(open_file(original["object_key"]), "rb") as file:
            matches = hashlib.file_digest(file, "sha256").hexdigest() == params["sha"]
    except FileNotFoundError:
        matches = False
    if matches:
        return False
    key, _ = save_original(uuid4().hex, params["filename"], data)
    created_objects.append(key)
    connection.execute(text("UPDATE resume_document SET object_key=:key WHERE id=:id"),
                       {"key": key, "id": original["id"]})
    return True


def _write_file(connection, source, folder, job_id, entry, previous, created_objects, *, verify_content=False,
                expected_sha=None):
    path = ftp.join(folder.path, entry.name)
    if len(path.encode()) > 1200:
        raise ftp.CatalogError("FTP 简历路径超出限制")
    size, modified = source.fingerprint(path, entry)
    if (not verify_content and expected_sha is None and previous and previous["present"] and previous["file_size"] == size
            and ftp.modified_minute(previous["modified"]) == ftp.modified_minute(modified)):
        return "unchanged", None
    params = {"path": path, "folder": folder.path, "job": job_id, "department": folder.department,
              "size": size, "modified": modified, "filename": entry.name, "mime": ftp.file_mime(entry.name)}
    data = None
    if 0 < size <= ftp.MAX_FILE:
        data = source.read(path, size, modified)
        if verify_content and hashlib.sha256(data).digest() != hashlib.sha256(source.read(path, size, modified)).digest():
            raise ftp.CatalogError("全量核对期间 FTP 原件变化，本次核对已回滚")
        try:
            validate_upload(params["mime"], data)
        except HTTPException:
            data = None
    if expected_sha is not None and (data is None or hashlib.sha256(data).hexdigest() != expected_sha):
        raise ftp.CatalogError("FTP 原件与收到的上传文件不一致")
    old_id = previous["application_id"] if previous else None
    old_managed = previous["managed_application"] if previous else False
    if data is None:
        params.update(sha=previous["sha256"] if previous else None, application=old_id, managed=old_managed,
                      version=previous["version_id"] if previous else None)
        outcome, stale_id = "skipped", None
    else:
        params["sha"] = hashlib.sha256(data).hexdigest()
        if ((verify_content or expected_sha is not None) and previous and previous["present"] and previous["version_id"]
                and previous["sha256"] == params["sha"]):
            repaired = _verify_local_original(connection, previous["version_id"], params, data, created_objects)
            connection.execute(text("UPDATE ftp_catalog_file SET file_size=:size,modified=:modified WHERE path=:path"), params)
            return "repaired" if repaired else "unchanged", None
        application, version, managed = _application(connection, params, previous, data, created_objects)
        if verify_content:
            _verify_local_original(connection, version, params, data, created_objects)
        params.update(application=application, version=version, managed=managed)
        outcome = "updated" if previous and previous["present"] else "added"
        stale_id = old_id if old_managed and old_id != application else None
    connection.execute(text("""
        INSERT INTO ftp_catalog_file(path,folder_path,file_size,modified,sha256,application_id,version_id,managed_application)
        VALUES (:path,:folder,:size,:modified,:sha,:application,:version,:managed)
        ON CONFLICT(path) DO UPDATE SET file_size=excluded.file_size,modified=excluded.modified,sha256=excluded.sha256,
            application_id=excluded.application_id,version_id=excluded.version_id,managed_application=excluded.managed_application,
            present=true,parse_queued_at=CASE WHEN ftp_catalog_file.version_id = excluded.version_id
                                              THEN ftp_catalog_file.parse_queued_at END
    """), params)
    return outcome, stale_id


def finish_removed_file(connection, source, row, entry):
    path = row["path"]
    status = "missing"
    if entry is not None:
        status = "replaced"
        if not entry.directory and row["sha256"] and entry.size == row["file_size"]:
            size, modified = source.fingerprint(path, entry)
            if hashlib.sha256(source.read(path, size, modified)).hexdigest() == row["sha256"]:
                source.delete(path)
                status = "deleted"
    connection.execute(text("""
        UPDATE ftp_catalog_file SET present=false, removed_at=NULL WHERE path=:p
    """), {"p": path})
    return status


def _mark_missing_folders(connection, previous, seen):
    removed = [path for path, row in previous.items() if row["present"] and path not in seen]
    if removed:
        params = {"paths": removed}
        connection.execute(text("""
            UPDATE job SET hidden=true,updated_at=now() WHERE id IN (
                SELECT job_id FROM ftp_catalog_folder WHERE managed_job AND path=ANY(CAST(:paths AS text[]))
            )
        """), params)
        connection.execute(text("UPDATE ftp_catalog_folder SET present=false WHERE path=ANY(CAST(:paths AS text[]))"), params)
    return len(removed)


def _provision_onboarding_tree(connection, source, previous, first_year, last_year=None):
    def ensure(parent, name, entries):
        path = ftp.join(parent,name)
        entry = next((entry for entry in entries if entry.name.casefold()==name.casefold()),None)
        if entry is None:
            source.mkdir(path)
        elif not entry.directory:
            raise ftp.CatalogError("入职归档路径存在同名文件")
        _write_folder(connection,Folder(path,None,False,[]),previous.get(path))
        return path

    root_entries = source.list("")
    ftp.check_root(root_entries)
    root = ensure("",ARCHIVE_ROOT,root_entries)
    years = source.list(root)
    end_year = current_archive_year() if last_year is None else last_year
    for year in range(first_year,end_year+1):
        parent = ensure(root,f"{year}年",years)
        months = source.list(parent)
        for month in range(1,13):
            ensure(parent,f"{month}月",months)


def provision_onboarding_tree():
    with owner_engine.begin() as connection:
        if not lock_catalog(connection):
            raise CatalogBusy("目录正在同步")
        previous = {row["path"]:row for row in connection.execute(text("SELECT * FROM ftp_catalog_folder")).mappings()}
        with ftp.open_source() as source:
            _provision_onboarding_tree(connection,source,previous,ARCHIVE_FIRST_YEAR)


def ensure_onboarding_month(year, month, auth):
    if auth.role != "super_admin":
        raise HTTPException(403, "仅超级管理员可管理入职归档")
    path = f"{ARCHIVE_ROOT}/{year}年/{month}月"
    if archive_month_date(path) is None:
        raise HTTPException(422, "请选择 2000 年至当前年份的有效月份")
    with owner_engine.begin() as connection:
        if not lock_catalog(connection):
            raise HTTPException(409, "目录正在同步，请稍后重试")
        fresh_departments(connection, auth)
        parent = path.rpartition("/")[0]
        previous = {row["path"]:row for row in connection.execute(text("""
            SELECT * FROM ftp_catalog_folder
            WHERE path IN (:root,:parent) OR parent_path=:parent
        """), {"root":ARCHIVE_ROOT,"parent":parent}).mappings()}
        with ftp.open_source() as source:
            _provision_onboarding_tree(connection,source,previous,year,last_year=year)
    return path


def synchronize_folders():
    """扫描目录和岗位标记，仅更新目录投影。"""
    with owner_engine.begin() as connection:
        if not lock_catalog(connection):
            return None
        previous = {row["path"]:row for row in connection.execute(text("SELECT * FROM ftp_catalog_folder")).mappings()}
        with ftp.open_source() as source:
            year = current_archive_year()
            if not previous.get(f"{ARCHIVE_ROOT}/{year}年/12月",{}).get("present"):
                _provision_onboarding_tree(connection,source,previous,year)
            folders = snapshot(source, departments(connection), previous, keep_unassigned=True,skip_archive_files=True)
        _register_source_departments(connection, folders, None)
        changed = sum(_write_folder(connection, folder, previous.get(folder.path))[1] for folder in folders)
        changed += _mark_missing_folders(connection, previous, {folder.path for folder in folders})
        if changed:
            bump_search(connection)
        return changed


def _write_archive_file(connection, source, folder, entry, previous, created_objects, actor_id, *, verify_content):
    path = ftp.join(folder.path,entry.name)
    size, modified = source.fingerprint(path,entry)
    if (not verify_content and previous and previous["present"] and previous["version_id"]
            and previous["file_size"] == size
            and ftp.modified_minute(previous["modified"]) == ftp.modified_minute(modified)):
        return "unchanged"
    if not 0 < size <= ftp.MAX_FILE:
        return "skipped"
    data = source.read(path,size,modified)
    try:
        _validate_resume_file(entry.name,data)
    except HTTPException:
        return "skipped"
    _, version, changed = register_archive_resume(connection,path,entry.name,ftp.file_mime(entry.name),data,
                                                  archive_month_date(folder.path),actor_id,created_objects)
    connection.execute(text("""
        INSERT INTO ftp_catalog_file(path,folder_path,file_size,modified,sha256,version_id)
        VALUES (:path,:folder,:size,:modified,:sha,:version)
        ON CONFLICT(path) DO UPDATE SET file_size=excluded.file_size,modified=excluded.modified,
            sha256=excluded.sha256,version_id=excluded.version_id,present=true
    """), {"path":path,"folder":folder.path,"size":size,"modified":modified,
            "sha":hashlib.sha256(data).hexdigest(),"version":version})
    return ("updated" if previous else "added") if changed else "unchanged"


def _apply(connection, source, actor_id, created_objects, *, verify_content=False):
    old_folders = {row["path"]: row for row in connection.execute(text("SELECT * FROM ftp_catalog_folder")).mappings()}
    old_files = {row["path"]: row for row in connection.execute(text("SELECT * FROM ftp_catalog_file")).mappings()}
    moka_paths = set(connection.execute(text("""
        SELECT f.path FROM ftp_catalog_file f
        LEFT JOIN resume_version v ON v.id=f.version_id
        LEFT JOIN moka_verified_fields m ON m.document_id=v.document_id
        WHERE m.source_resume_id IS NOT NULL OR EXISTS (
            SELECT 1 FROM resume_source_import i
            WHERE i.application_id=f.application_id AND i.imported_version_id=f.version_id AND i.source_system IN ('moka134','moka')
        )
    """)).scalars())
    folders = snapshot(source, departments(connection), old_folders, keep_unassigned=True)
    _register_source_departments(connection, folders, actor_id)
    result = dict(folders=0, added=0, updated=0, deleted=0, skipped=0, unchanged=0, unassigned=0)
    if verify_content:
        result.update(repaired=0, pending_removal=0)
    seen_folders, seen_files, stale_ids = set(), set(), set()
    for folder in folders:
        seen_folders.add(folder.path)
        job_id, changed = _write_folder(connection, folder, old_folders.get(folder.path))
        result["folders"] += int(changed)
        if archive_month_date(folder.path):
            for entry in folder.files:
                path = ftp.join(folder.path,entry.name)
                seen_files.add(path)
                status = _write_archive_file(connection,source,folder,entry,old_files.get(path),created_objects,actor_id,
                                             verify_content=verify_content)
                result[status] += 1
            continue
        if not folder.job:
            result["unassigned"] += len(folder.files)
            continue
        for entry in folder.files:
            path = ftp.join(folder.path, entry.name)
            previous = old_files.get(path)
            seen_files.add(path)
            if path in moka_paths or ftp.MOKA_DIRECT_FILENAME.fullmatch(entry.name):
                continue
            if previous and previous["removed_at"]:
                if verify_content:
                    result["pending_removal"] += 1
                    continue
                try:
                    status = finish_removed_file(connection, source, previous, entry)
                except (ftp.CatalogError, Error, OSError, EOFError):
                    continue  # 远端尚不可确认，保留删除标记等待重试。
                if status == "deleted":
                    result["deleted"] += 1
                    continue
                previous = {**previous, "present": False, "removed_at": None}
            status, stale = _write_file(connection, source, folder, job_id, entry, previous, created_objects,
                                        verify_content=verify_content)
            result[status] += 1
            if stale:
                stale_ids.add(stale)

    removed_files = [path for path, row in old_files.items() if row["present"] and path not in seen_files and path not in moka_paths]
    result["folders"] += _mark_missing_folders(connection, old_folders, seen_folders)
    if removed_files:
        ids = connection.execute(text("""
            UPDATE ftp_catalog_file SET present=false, removed_at=NULL WHERE path=ANY(CAST(:paths AS text[]))
            RETURNING CASE WHEN managed_application THEN application_id END
        """), {"paths": removed_files}).scalars()
        stale_ids.update(key for key in ids if key is not None)
        result["deleted"] += len(removed_files)
    if stale_ids:
        connection.execute(text("""
            UPDATE application a SET deleted_at=now(),workflow_version=workflow_version+1
            WHERE a.id=ANY(CAST(:ids AS bigint[])) AND a.deleted_at IS NULL
              AND NOT EXISTS (SELECT 1 FROM ftp_catalog_file f WHERE f.application_id=a.id AND f.present)
        """), {"ids": list(stale_ids)})
    if verify_content or any(result[key] for key in ("folders", "added", "updated", "deleted")):
        bump_search(connection)
        audit(connection, actor_id, "ftp_catalog_synced", "ftp", result, target_type="ftp_catalog")
    connection.execute(text("""
        INSERT INTO ftp_catalog_state(singleton,synced_at) VALUES (true,now())
        ON CONFLICT(singleton) DO UPDATE SET synced_at=excluded.synced_at
    """))
    return result


def synchronize(actor_id=None, *, verify_content=False):
    created_objects = []
    try:
        with owner_engine.begin() as connection:
            if not lock_catalog(connection):
                return None
            with ftp.open_source() as source:
                return _apply(connection, source, actor_id, created_objects, verify_content=verify_content)
    except Exception:
        for key in created_objects:
            with suppress(OSError):
                Path(open_file(key)).unlink()
        raise


def create_folder(parent, name, department, auth, details=None):
    if not ftp.valid_name(name) or name.startswith("."):
        raise HTTPException(422, "请输入符合 Windows 规则的文件夹名称")
    path = ftp.join(parent, name)
    if len(path.encode()) > 1000 or path.count("/") >= ftp.MAX_DEPTH:
        raise HTTPException(422, "目录层级或路径超出限制")
    roster = roster_directory(path.split("/", 1)[0])
    if roster:
        if auth.role != "super_admin":
            raise HTTPException(403, "仅超级管理员可管理入职归档")
        raise HTTPException(422, "入职年度和月份目录由系统自动创建")
    if details is not None and department is None:
        raise HTTPException(422, "岗位资料需要指定所属部门")
    if department and (not parent or len(name) > 120):
        raise HTTPException(422, "岗位必须建在子目录中，名称最多 120 个字符")
    with owner_engine.begin() as connection:
        if not lock_catalog(connection):
            raise HTTPException(409, "目录正在同步，请稍后重试")
        scope = fresh_departments(connection, auth)
        active = departments(connection)
        container = None
        if parent:
            container = connection.execute(text("""
                SELECT department_id,job_id FROM ftp_catalog_folder WHERE path=:path AND present
            """), {"path": parent}).mappings().one_or_none()
            if container is None:
                raise HTTPException(404, "上级目录不存在，请先同步数据")
            if container["job_id"]:
                raise HTTPException(422, "岗位是叶子节点，不能新建子目录")
        inherited = container["department_id"] if container else None
        if auth.role != "super_admin" and inherited not in scope:
            raise HTTPException(403, "只能在负责的部门目录中创建")
        if department and (department not in scope or department not in active or inherited not in {None, department}):
            raise HTTPException(422, "请选择与目录匹配的有效部门")
        with ftp.open_source() as source:
            root_entries = source.list("")
            ftp.check_root(root_entries)
            entries = source.list(parent) if parent else root_entries
            if any(entry.name.casefold() == ftp.PORTABLE_JOB_MARKER or entry.name.lower().startswith(ftp.JOB_MARKER)
                   for entry in entries):
                raise HTTPException(422, "岗位是叶子节点，不能新建子目录")
            if any(entry.name.casefold() == name.casefold() for entry in entries):
                raise HTTPException(409, "该名称已存在，请同步目录或更换名称")
            assigned = department or inherited or department_names(active).get(name.casefold())
            previous = connection.execute(text("SELECT * FROM ftp_catalog_folder WHERE path=:path"),
                                          {"path": path}).mappings().one_or_none()
            job_id, _ = _write_folder(connection, Folder(path, assigned, department is not None, []), previous)
            audit(connection, auth.user_id, "ftp_folder_created", job_id or "folder",
                  {"department_id": assigned}, target_type="ftp_catalog")
            if job_id and details is not None:
                values = details.model_dump()
                for key in ("required_skills", "experience_tags"):
                    labels = {}
                    for value in values[key]:
                        if label := value.strip():
                            labels.setdefault(label.casefold(), label)
                    values[key] = list(labels.values())
                connection.execute(text("""
                    UPDATE job SET jd=:jd,requirements=:requirements,required_skills=:required_skills,
                        experience_tags=:experience_tags,planned_headcount=:planned_headcount,target_date=:target_date,
                        recruitment_type=:recruitment_type,source_category=nullif(:source_category,''),updated_at=now()
                    WHERE id=:id
                """), {**values, "id": job_id})
            if job_id:
                bump_search(connection)
            source.mkdir(path)
            if department:
                marker = ftp.PORTABLE_JOB_MARKER if named_department(parent, department, active) else f"{ftp.JOB_MARKER}{department}"
                try:
                    job = description.load_jobs(connection, job_id)[0]
                    source.upload(path, description.DESCRIPTION, description.render(job))
                    source.marker(ftp.join(path, marker))
                except Exception:
                    for filename in (marker, description.DESCRIPTION):
                        with suppress(Exception):
                            source.client.delete(ftp.join(path, filename))
                    with suppress(Exception):
                        source.client.rmd(path)
                    raise
    return {"path": path, "job_id": job_id}


def create_department_folder(name, auth):
    if auth.role != "super_admin":
        raise HTTPException(403, "需要超级管理员权限")
    if len(name) > 80 or not ftp.valid_name(name) or name.startswith(".") or name == "新百公司":
        raise HTTPException(422, "请输入符合 Windows 目录规则的部门名称")
    if roster_directory(name):
        raise HTTPException(422, "部门名称不能包含入职或年份日期信息")
    with ftp.open_source() as source:
        created_folder = False
        try:
            with owner_engine.begin() as connection:
                if not lock_catalog(connection):
                    raise HTTPException(409, "目录正在同步，请稍后重试")
                fresh_departments(connection, auth)
                if connection.execute(text("SELECT 1 FROM department WHERE lower(name)=lower(:name)"),
                                      {"name": name}).first():
                    raise HTTPException(409, "部门已存在")
                entries = source.list("")
                ftp.check_root(entries)
                existing = next((entry for entry in entries if entry.name.casefold() == name.casefold()), None)
                if existing and (not existing.directory or existing.name != name):
                    raise HTTPException(409, "FTP 中有同名文件或大小写不同的目录")
                previous = connection.execute(text("SELECT * FROM ftp_catalog_folder WHERE path=:path"),
                                              {"path": name}).mappings().one_or_none()
                if previous and (previous["department_id"] or previous["job_id"]):
                    raise HTTPException(409, "此目录已关联部门或岗位")
                department_id = connection.execute(text("""
                    INSERT INTO department(name) VALUES (:name)
                    ON CONFLICT DO NOTHING RETURNING id
                """), {"name": name}).scalar_one_or_none()
                if department_id is None:
                    raise HTTPException(409, "部门已存在")
                _write_folder(connection, Folder(name, department_id, False, []), previous)
                audit(connection, auth.user_id, "department_create", department_id,
                      {"ftp_path": name}, target_type="department")
                if existing is None:
                    source.mkdir(name)
                    created_folder = True
        except Exception:
            if created_folder:
                with suppress(Exception):
                    source.client.rmd(name)
            raise
    return {"path": name, "department_id": department_id, "job_id": None}


def _validate_resume_file(name, data):
    mime = ftp.file_mime(name)
    if not ftp.valid_name(name) or name.startswith(".") or not mime:
        raise HTTPException(422, "请选择文件名有效的 PDF、Word 或图片简历")
    if not data:
        raise HTTPException(422, "文件为空")
    if len(data) > ftp.MAX_FILE:
        raise HTTPException(413, "单份简历不能超过 20 MB")
    validate_upload(mime, data)


@contextmanager
def _archive_month_source(folder, auth):
    if auth.role != "super_admin":
        raise HTTPException(403, "仅超级管理员可管理入职归档")
    if archive_month_date(folder) is None:
        raise HTTPException(422, "请选择「入职人员」下的年份和月份")
    with owner_engine.begin() as connection:
        fresh_departments(connection, auth)
        exists = connection.execute(text("""
            SELECT 1 FROM ftp_catalog_folder WHERE path=:path AND present
              AND department_id IS NULL AND job_id IS NULL
        """), {"path":folder}).first()
        if not exists:
            raise HTTPException(404, "归档月份目录不存在，请先创建或同步")
        with ftp.open_source() as source:
            ftp.check_root(source.list(""))
            yield connection, source


def archive_files(folder, auth):
    with _archive_month_source(folder, auth) as (_, source):
        files = [{"filename":entry.name,"size":entry.size} for entry in source.list(folder)
                 if not entry.directory and not entry.name.startswith(".") and ftp.file_mime(entry.name)]
    return sorted(files,key=lambda item:item["filename"].casefold())


def upload_archive_resume(folder, name, data, auth):
    _validate_resume_file(name, data)
    created_objects = []
    try:
        with _archive_month_source(folder, auth) as (connection, source):
            lock = f"ftp-archive-upload:{ftp.join(folder,name).casefold()}"
            connection.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:lock,0))"), {"lock":lock})
            existing = next((entry for entry in source.list(folder) if entry.name.casefold()==name.casefold()),None)
            source.upload(folder,name,data,existing=existing,listed=True)
            filename = existing.name if existing else name
            talent, _, _ = register_archive_resume(connection,ftp.join(folder,filename),filename,ftp.file_mime(filename),
                                                   data,archive_month_date(folder),auth.user_id,created_objects)
            return {"filename":filename,"size":len(data),"talent_id":talent}
    except Exception:
        for key in created_objects:
            with suppress(OSError):
                Path(open_file(key)).unlink()
        raise


def upload_resume(job_id, name, request_id, data, auth):
    _validate_resume_file(name, data)
    filename = PurePosixPath(name)
    stored_name = f"{filename.stem[:80]}-{request_id.hex}{filename.suffix}"
    with owner_engine.begin() as connection:
        scope = fresh_departments(connection, auth)
        row = connection.execute(text("""
            SELECT f.path,f.department_id FROM ftp_catalog_folder f
            JOIN job j ON j.id=f.job_id JOIN department d ON d.id=j.department_id
            WHERE f.job_id=:job AND f.department_id=j.department_id AND f.present AND NOT j.hidden AND j.status='open'
              AND d.status='active' AND j.department_id=ANY(CAST(:scope AS bigint[]))
        """), {"job": job_id, "scope": scope}).mappings().one_or_none()
        if row is None or roster_directory(row["path"].split("/",1)[0]) or (auth.role != "super_admin" and auth.folder_prefixes
                           and not ftp.matches_folder_prefix(row["path"], auth.folder_prefixes)):
            raise HTTPException(404, "招聘中的 FTP 岗位不存在或超出当前权限")
        digest = hashlib.sha256(data).hexdigest()
        path = ftp.join(row["path"], stored_name)
        key = {"job": job_id, "request": request_id, "folder": row["path"], "path": path, "sha": digest}
        connection.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:lock,0))"),
                           {"lock": f"ftp-upload:{job_id}:{request_id}"})
        existing = connection.execute(text("""
            SELECT path,sha256 FROM ftp_import_request WHERE job_id=:job AND request_id=:request
        """), key).mappings().one_or_none()
        if existing is not None:
            if existing["path"] != path or existing["sha256"] != digest:
                raise HTTPException(409, "此导入编号已用于另一份原件")
            return
        with ftp.open_source() as source:
            ftp.check_root(source.list(""))
            source.upload(row["path"], stored_name, data)
        connection.execute(text("""
            INSERT INTO ftp_import_request(job_id,request_id,folder_path,path,sha256)
            VALUES(:job,:request,:folder,:path,:sha)
        """), key)
        audit(connection, auth.user_id, "ftp_resume_uploaded", job_id, target_type="job")


def registered_upload_status(job_id, request_id, auth):
    with owner_engine.begin() as cn:
        scope = fresh_departments(cn, auth)
        row = cn.execute(text("""
            SELECT u.folder_path,u.application_id,u.version_id,u.finished_at,u.fail_reason,
                   a.id IS NOT NULL AS application_visible,v.status AS parse_status,v.fail_reason AS parse_error
            FROM ftp_import_request u JOIN job j ON j.id=u.job_id
            LEFT JOIN application a ON a.id=u.application_id AND a.deleted_at IS NULL
                  AND a.handling_department_id=ANY(CAST(:scope AS bigint[]))
            LEFT JOIN resume_version v ON v.id=u.version_id AND a.id IS NOT NULL
            WHERE u.job_id=:job AND u.request_id=:request
              AND j.department_id=ANY(CAST(:scope AS bigint[]))
        """), {"job": job_id, "request": request_id, "scope": scope}).mappings().one_or_none()
    if row is None or (auth.role != "super_admin" and auth.folder_prefixes
                       and not ftp.matches_folder_prefix(row["folder_path"], auth.folder_prefixes)):
        raise HTTPException(404, "未找到上传请求")
    if row["fail_reason"]:
        return {"status": "failed", "fail_reason": row["fail_reason"]}
    if row["application_visible"] and row["parse_status"] is not None:
        return {"status": row["parse_status"], "application_id": row["application_id"],
                "version_id": row["version_id"], "fail_reason": row["parse_error"]}
    if row["finished_at"]:
        return {"status": "failed", "fail_reason": "申请已移除或不可访问"}
    return {"status": "stored"}


class CatalogBusy(RuntimeError):
    pass


def register_manual_upload(job_id, request_id):
    key = {"job": job_id, "request": request_id}
    created_objects = []
    try:
        with owner_engine.begin() as cn:
            if not lock_catalog(cn):
                raise CatalogBusy
            ticket = cn.execute(text("""
                SELECT * FROM ftp_import_request WHERE job_id=:job AND request_id=:request FOR UPDATE
            """), key).mappings().one_or_none()
            if ticket is None:
                return None
            if ticket["finished_at"] is not None:
                return ticket["version_id"]
            folder = cn.execute(text("""
                SELECT department_id FROM ftp_catalog_folder
                WHERE path=:path AND job_id=:job AND present
            """), {**key, "path": ticket["folder_path"]}).mappings().one_or_none()
            if folder is None:
                raise ftp.CatalogError("上传时的 FTP 岗位目录已变更")
            path = ticket["path"]
            previous = cn.execute(text("SELECT * FROM ftp_catalog_file WHERE path=:path"),
                                  {"path": path}).mappings().one_or_none()
            if previous and previous["removed_at"] is not None:
                raise ftp.CatalogError("上传原件已提交删除")
            with ftp.open_source() as source:
                ftp.check_root(source.list(""))
                name = path.rpartition("/")[2]
                entry = next((entry for entry in source.list(ticket["folder_path"])
                              if not entry.directory and entry.name == name), None)
                if entry is None:
                    raise ftp.CatalogError("FTP 岗位目录未找到上传原件")
                target = Folder(ticket["folder_path"], folder["department_id"], True, [entry])
                _write_file(cn, source, target, job_id, entry, previous, created_objects,
                            expected_sha=ticket["sha256"])
            attached = cn.execute(text("""
                UPDATE ftp_import_request u SET application_id=f.application_id,version_id=f.version_id,finished_at=now()
                FROM ftp_catalog_file f
                WHERE u.job_id=:job AND u.request_id=:request AND f.path=u.path AND f.present
                RETURNING u.version_id
            """), key).scalar_one()
            return attached
    except Exception:
        for object_key in created_objects:
            with suppress(OSError):
                Path(open_file(object_key)).unlink(missing_ok=True)
        raise
