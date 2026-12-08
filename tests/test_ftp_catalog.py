"""验证岗位目录接口、增量投影与 Windows 目录兼容。"""
from contextlib import contextmanager
from ftplib import error_perm
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.api import ftp_catalog as api
from app.core import ftp_catalog as catalog, ftp_source as ftp, workflow
from app.core.auth import AuthContext, require_auth, require_recruitment_access
from app.core.config import Settings
from app.core.db import owner_engine
from app.core.onboarding import archive_level, archive_month_date
from app.main import app
from worker.celery_app import celery_app
from worker.tasks.ftp_catalog import delete_ftp_catalog_file


class MemorySource:
    def __init__(self):
        self.folders = {"": {ftp.ROOT_MARKER: b""}}
        self.versions = {}
        self.downloads = []
        self.fail_read = False
        self.fail_delete = False

    def list(self, path):
        return [ftp.Entry(name, data is None, len(data or b""), self.versions.get(ftp.join(path, name), ""))
                for name, data in self.folders[path].items()]

    def mkdir(self, path):
        parent, _, name = path.rpartition("/")
        self.folders[parent][name] = None
        self.folders[path] = {}

    def marker(self, path):
        parent, _, name = path.rpartition("/")
        self.folders[parent][name] = b""

    def fingerprint(self, path, entry):
        return entry.size, entry.modified

    def read(self, path, size, modified):
        self.downloads.append(path)
        if self.fail_read:
            raise OSError("模拟中断")
        parent, _, name = path.rpartition("/")
        return self.folders[parent][name]

    def upload(self, folder, name, data):
        self.folders[folder][name] = data
        self.versions[ftp.join(folder, name)] = "20260822000000"

    def delete(self, path):
        if self.fail_delete:
            raise OSError("模拟 FTP 删除失败")
        parent, _, name = path.rpartition("/")
        self.folders[parent].pop(name, None)


def test_file_mime_skips_markdown():
    # 所有 Markdown 文档一律不读取：不进目录投影、不建简历、不解析。
    assert ftp.file_mime("岗位说明.md") is None
    assert ftp.file_mime("README.MARKDOWN") is None
    assert ftp.file_mime("简历.PDF") == "application/pdf"
    assert ftp.file_mime("简历.docx") == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    assert ftp.file_mime("说明.txt") is None


def test_archive_permissions_and_provisioned_three_level_folders():
    admin = AuthContext(1, "", "", "super_admin", 1)
    hr = AuthContext(2, "", "", "dept_hr", 1)
    assert archive_level("2025入职") == archive_level("2027年入职") == "year"
    assert archive_level("入职人员") == "root"
    assert archive_level("入职人员/2026年") == "year"
    assert archive_level("入职人员/2026年/12月") == "month"
    assert archive_level("入职人员/2026年/13月") is None
    assert archive_level("入职人员/2026年/1月/明细") is None
    assert archive_level("其他部门/1月") is None
    assert archive_month_date("2026入职/01月") is None
    assert archive_month_date("入职人员/2000年/1月").isoformat() == "2000-01-01"
    with pytest.raises(api.HTTPException) as rejected:
        catalog.create_folder("入职人员/2026年", "1月", None, admin)
    assert rejected.value.status_code == 422
    with pytest.raises(api.HTTPException) as rejected:
        catalog.create_folder("入职人员/2026年", "1月", None, hr)
    assert rejected.value.status_code == 403
    with pytest.raises(api.HTTPException) as rejected:
        catalog.upload_archive_resume("入职人员/2026年", "样本.pdf", b"%PDF-sample", admin)
    assert rejected.value.status_code == 422


def test_provision_onboarding_tree_keeps_all_months_and_existing_content(monkeypatch):
    source = MemorySource()
    source.mkdir("入职人员")
    source.mkdir("入职人员/2000年")
    source.mkdir("入职人员/2000年/1月")
    source.upload("入职人员/2000年/1月","既有简历.pdf",b"%PDF-existing")
    recorded = set()
    monkeypatch.setattr(catalog,"current_archive_year",lambda:2026)
    monkeypatch.setattr(catalog,"_write_folder",lambda _db,folder,_old: recorded.add(folder.path))
    for _ in range(2):
        catalog._provision_onboarding_tree(None,source,{},2000)
    assert len(recorded) == 1 + 27 + 27*12
    assert source.folders["入职人员/2000年/1月"] == {"既有简历.pdf":b"%PDF-existing"}
    assert set(source.folders["入职人员/2026年"]) == {f"{month}月" for month in range(1,13)}


def test_ST_S04_07_create_archive_folder_idempotently(monkeypatch):
    source = MemorySource()
    source.mkdir("入职人员")
    source.mkdir("入职人员/2000年")
    source.mkdir("入职人员/2000年/1月")
    source.upload("入职人员/2000年/1月", "既有简历.pdf", b"%PDF-existing")
    admin = AuthContext(1, "", "", "super_admin", 1)
    actor = [admin]
    recorded = set()

    @contextmanager
    def transaction():
        yield SimpleNamespace(execute=lambda *_: SimpleNamespace(mappings=list))

    @contextmanager
    def open_source():
        yield source

    monkeypatch.setattr(catalog, "owner_engine", SimpleNamespace(begin=transaction))
    monkeypatch.setattr(catalog, "lock_catalog", lambda _: True)
    monkeypatch.setattr(catalog, "fresh_departments", lambda *_: [])
    monkeypatch.setattr(catalog, "_write_folder", lambda _, folder, old: recorded.add(folder.path))
    monkeypatch.setattr(ftp, "open_source", open_source)
    monkeypatch.setattr(ftp, "enabled", lambda: True)
    monkeypatch.setitem(app.dependency_overrides, require_recruitment_access, lambda: actor[0])
    with TestClient(app) as client:
        url = "/api/v1/job-catalog/archives/folders"
        for _ in range(2):
            response = client.post(url, json={"year":2000,"month":2})
            assert response.status_code == 201, response.text
            assert response.json() == {"path":"入职人员/2000年/2月"}
        assert set(source.folders["入职人员/2000年"]) == {f"{month}月" for month in range(1,13)}
        assert source.folders["入职人员/2000年/1月"] == {"既有简历.pdf":b"%PDF-existing"}
        assert recorded == set(source.folders) - {""}
        assert client.post(url, json={"year":2000,"month":13}).status_code == 422
        assert client.post(url, json={"year":9999,"month":2}).status_code == 422
        actor[0] = AuthContext(2, "", "", "dept_hr", 1)
        assert client.post(url, json={"year":2000,"month":2}).status_code == 403


def test_recruiting_folders_detect_empty_jobs_and_keep_existing_groups():
    source = MemorySource()
    for path in ("财务中心", "财务中心/新增岗位", "财务中心/现有分类", "财务中心/岗位组", "财务中心/岗位组/子岗位",
                 "2026入职", "2026入职/财务中心"):
        source.mkdir(path)
    previous = {"财务中心/现有分类":{"job_id":None,"department_id":1}}
    folders = catalog.snapshot(source,{1:"财务中心"},previous)
    assert {folder.path for folder in folders if folder.job} == {"财务中心/新增岗位","财务中心/岗位组/子岗位"}
    assert not source.downloads


def test_windows_listing_fallback_and_filename_rules():
    class IIS:
        def mlsd(self, path, facts):
            raise error_perm("502 Command not implemented")

        def retrlines(self, command, callback):
            callback("08-22-26  03:10PM       <DIR>          2026入职")
            callback("08-22-26  03:10PM                  125 简历 1.pdf")

        def sendcmd(self, command):
            return "213 20260822071000"

    source = ftp.FtpSource(IIS())
    directory, file = source.list("")
    assert directory == ftp.Entry("2026入职", True, 0, "20260822071000")
    assert file == ftp.Entry("简历 1.pdf", False, 125, "20260822071000")
    # 目录列表已带时间，fingerprint 不再单独发 MDTM
    assert source.fingerprint(file.name, file) == (125, "20260822071000")
    # 列表未给时间时仍回退到 MDTM
    blank = ftp.Entry("简历 2.pdf", False, 88, "")
    assert source.fingerprint(blank.name, blank) == (88, "20260822071000")
    # 比对统一截到分钟，兼容库里的秒级历史值
    assert ftp.modified_minute("20260822151000") == ftp.modified_minute("20260822151059")
    assert ftp.modified_minute(None) == ""
    assert ftp.valid_name("技术研发 / Linux") is False
    assert ftp.valid_name("COM1.txt") is False
    assert ftp.valid_name("技术研发") is True


def test_portable_job_under_named_department_resolves_local_id():
    source = MemorySource()
    source.mkdir("新百总部")
    source.mkdir("新百总部/CTO／CIO")
    source.marker("新百总部/CTO／CIO/.resume-job-5")
    source.marker("新百总部/CTO／CIO/" + ftp.PORTABLE_JOB_MARKER)
    jobs = [folder for folder in catalog.snapshot(source, {17: "新百总部"}, {}) if folder.job]
    assert [(folder.path, folder.department) for folder in jobs] == [("新百总部/CTO／CIO", 17)]
    assert ftp.windows_name("CTO/CIO") == "CTO／CIO"
    source.mkdir("新百总部/CTO／CIO/下级分类")
    folders = catalog.snapshot(source, {17: "新百总部"}, {})
    nested, = [folder for folder in folders if folder.path.endswith("/下级分类")]
    assert nested.department == 17 and not nested.job
    assert [folder.path for folder in folders if folder.job] == ["新百总部/CTO／CIO"]


def test_roster_directory_stays_outside_department_and_job_tree():
    """名单类顶层目录（含入职/年份，如「2026入职」）：不绑部门、不建岗位，子树整体排除，简历照常保留。"""
    assert catalog.roster_directory("2026入职") and catalog.roster_directory("2025年归档")
    assert catalog.roster_directory("2026-11") and catalog.roster_directory("2026")
    # 编号类名字（部门-1234、uuid 后缀）不是日期，不误伤
    assert not catalog.roster_directory("百货事业部") and not catalog.roster_directory("CTO／CIO")
    assert not catalog.roster_directory("部门-1234") and not catalog.roster_directory("目录测试-a1b2c3d4e5f6-部门")
    source = MemorySource()
    source.mkdir("2026入职")
    source.folders["2026入职"]["张三_入职材料.pdf"] = b"%PDF-1.4 roster"
    source.mkdir("2026入职/技术部")  # 名字与真实部门同名也不继承
    source.folders["2026入职/技术部"]["李四_工程师.pdf"] = b"%PDF-1.4 roster"
    source.marker("2026入职/技术部/" + ftp.PORTABLE_JOB_MARKER)
    source.mkdir("百货事业部")
    source.mkdir("百货事业部/采购专员")
    source.folders["百货事业部/采购专员"]["王五_采购.pdf"] = b"%PDF-1.4 job"
    folders = catalog.snapshot(source, {6: "百货事业部", 7: "技术部"}, {}, keep_unassigned=True)
    by_path = {folder.path: folder for folder in folders}
    roster = by_path["2026入职"]
    assert roster.department is None and not roster.job and roster.files
    nested = by_path["2026入职/技术部"]
    # 名单子树内即使用部门同名目录或岗位标记也不绑部门/岗位
    assert nested.department is None and not nested.job
    assert by_path["百货事业部/采购专员"].job and by_path["百货事业部/采购专员"].department == 6
    # 名单分支不会触发自动建部门
    with owner_engine.connect() as connection:
        with connection.begin_nested():
            catalog._register_source_departments(connection, folders, 1)
            assert connection.execute(text(
                "SELECT 1 FROM department WHERE name='2026入职'")).first() is None


def test_sync_request_threads_use_the_configured_celery_app(monkeypatch):
    monkeypatch.setattr(api, "_require_config", lambda: None)
    monkeypatch.setattr(api, "_admin", lambda auth: None)

    actor = AuthContext(1, "", "", "super_admin", 1, [])
    monkeypatch.setitem(app.dependency_overrides, require_auth, lambda: actor)
    task = celery_app.tasks["worker.sync_ftp_job_catalog"]
    submitted = []
    result = {"status": "complete", "added": 0, "updated": 0, "deleted": 0}

    def enqueue(*, args, task_id, retry):
        submitted.append((task_id, args, retry))

    def fetch(task_id):
        assert task_id == submitted[0][0]
        return SimpleNamespace(state="SUCCESS", result=result)

    monkeypatch.setattr(task, "apply_async", enqueue)
    monkeypatch.setattr(task, "AsyncResult", fetch)
    with TestClient(app) as client:
        response = client.post("/api/v1/job-catalog/sync")
        assert response.status_code == 202
        sync_id = response.json()["id"]
        assert submitted == [(f"ftp-sync-{sync_id}", [1], False)]
        assert client.get(f"/api/v1/job-catalog/sync/{sync_id}").json() == result


def test_catalog_api_and_incremental_database(monkeypatch, tmp_path):
    source = MemorySource()
    admin = AuthContext(1, "", "", "super_admin", 1, [1, 2])
    hr = AuthContext(2, "", "", "dept_hr", 1, [1])
    actor = [admin]
    namespace = "目录测试-" + uuid4().hex
    role_path = f"{namespace}/部门-1"
    position = f"{role_path}/开发岗位"
    file_path = f"{position}/合成简历.pdf"
    monkeypatch.setattr(ftp, "enabled", lambda settings=None: True)

    @contextmanager
    def open_source():
        yield source

    monkeypatch.setattr(ftp, "open_source", open_source)
    monkeypatch.setattr(api.register_ftp_upload, "apply_async", lambda **kwargs: None)
    monkeypatch.setattr("app.core.storage.get_settings", lambda: type("Local", (), {"storage_root": str(tmp_path)})())
    monkeypatch.setattr(catalog, "fresh_departments", lambda connection, auth: auth.departments)
    monkeypatch.setattr(api, "fresh_departments", lambda connection, auth: auth.departments)
    monkeypatch.setitem(app.dependency_overrides, require_auth, lambda: actor[0])

    with owner_engine.connect() as connection, connection.begin() as transaction:
        class IsolatedEngine:
            @contextmanager
            def begin(self):
                with connection.begin_nested():
                    yield connection

        monkeypatch.setattr(catalog, "owner_engine", IsolatedEngine())
        monkeypatch.setattr(api, "owner_engine", IsolatedEngine())
        with TestClient(app) as client:
            base = "/api/v1/job-catalog"
            department_name = namespace + "-部门"
            source.mkdir(department_name)
            registered = client.post(base + "/departments", json={"name": department_name})
            assert registered.status_code == 201
            new_department = registered.json()["department_id"]
            assert any(row["path"] == department_name and row["department_id"] == new_department
                       for row in client.get(base).json()["folders"])
            assert client.post(base + "/departments", json={"name": department_name}).status_code == 409
            child = client.post(base + "/folders", json={"parent": department_name, "name": "子级分类"})
            assert child.status_code == 201
            assert connection.execute(text("SELECT department_id FROM ftp_catalog_folder WHERE path=:path"),
                                      {"path": child.json()["path"]}).scalar_one() == new_department
            with monkeypatch.context() as patch:
                def fail_mkdir(_path):
                    raise OSError("模拟 FTP 创建失败")
                patch.setattr(source, "mkdir", fail_mkdir)
                assert client.post(base + "/departments", json={"name": department_name + "-失败"}).status_code == 502
                assert not connection.execute(text("SELECT 1 FROM department WHERE name=:name"),
                                              {"name": department_name + "-失败"}).first()
            assert client.post(base + "/folders", json={"name": "根目录岗位", "department_id": 1}).status_code == 422
            assert client.post(base + "/folders", json={"name": namespace}).status_code == 201
            assert client.post(base + "/folders", json={"parent": namespace, "name": "部门-1"}).status_code == 201
            actor[0] = hr
            assert client.post(base + "/departments", json={"name": "无权创建"}).status_code == 403
            assert client.post(base + "/sync").status_code == 403
            assert client.post(base + "/folders", json={"parent": role_path, "name": "错部门", "department_id": 2}).status_code == 422
            draft = {"parent": role_path, "name": "开发岗位", "department_id": 1}
            invalid = client.post(base + "/folders", json={**draft, "details": {"planned_headcount": -1}})
            assert invalid.status_code == 422 and position not in source.folders
            created = client.post(base + "/folders", json={
                **draft, "details": {"jd": "开发招聘系统", "source_category": "研发", "required_skills": ["Python", "python"]},
            })
            assert created.status_code == 201, created.json()
            job = created.json()["job_id"]
            assert "开发招聘系统" in source.folders[position]["岗位说明.md"].decode()
            assert "Python" in source.folders[position]["岗位说明.md"].decode()
            assert tuple(connection.execute(text("""
                SELECT jd,source_category,required_skills FROM job WHERE id=:id
            """), {"id": job}).one()) == ("开发招聘系统", "研发", ["Python"])
            assert client.post(base + "/folders", json={"parent": position, "name": "新的子目录"}).status_code == 422
            visible = {row["path"] for row in client.get(base).json()["folders"]}
            assert {namespace, role_path, position} <= visible
            actor[0] = AuthContext(3, "", "", "dept_hr", 1, [2])
            assert position not in {row["path"] for row in client.get(base).json()["folders"]}
            assert client.post(base + f"/jobs/{job}/uploads?request_id={uuid4()}",
                               files={"file": ("合成简历.pdf", b"%PDF-sample")}).status_code == 404
            connection.execute(text("UPDATE job SET status='open' WHERE id=:job"), {"job": job})
            actor[0] = hr
            assert client.post(base + f"/jobs/{job}/uploads?request_id={uuid4()}",
                               files={"file": ("浏览器上传.pdf", b"%PDF-upload")}).status_code == 201

            source.folders[position]["合成简历.pdf"] = b"%PDF-first"
            source.versions[file_path] = "20260822140000"
            first = catalog.synchronize()
            assert first["added"] == 2
            application = connection.execute(text("SELECT application_id FROM ftp_catalog_file WHERE path=:p"),
                                             {"p": file_path}).scalar_one()
            source.downloads.clear()
            assert catalog.synchronize()["unchanged"] >= 2
            assert source.downloads == []
            original = connection.execute(text("""
                SELECT d.object_key FROM ftp_catalog_file f JOIN resume_version v ON v.id=f.version_id
                JOIN resume_document d ON d.id=v.document_id WHERE f.path=:path
            """), {"path": file_path}).scalar_one()
            (tmp_path / original).write_bytes(b"local corruption")
            verified = catalog.synchronize(verify_content=True)
            assert verified["repaired"] == 1 and verified["unchanged"] == 1
            assert source.downloads.count(file_path) == 2
            restored = connection.execute(text("""
                SELECT d.object_key FROM ftp_catalog_file f JOIN resume_version v ON v.id=f.version_id
                JOIN resume_document d ON d.id=v.document_id WHERE f.path=:path
            """), {"path": file_path}).scalar_one()
            assert (tmp_path / restored).read_bytes() == b"%PDF-first"
            source.folders[position]["合成简历.pdf"] = b"%PDF-other"
            assert catalog.synchronize()["updated"] == 0
            assert catalog.synchronize(verify_content=True)["updated"] == 1
            source.folders[position]["合成简历.pdf"] = b"%PDF-second"
            source.versions[file_path] = "20260822140100"
            source.fail_read = True
            try:
                catalog.synchronize()
            except OSError:
                pass
            else:
                raise AssertionError("FTP 下载失败应中止同步")
            assert connection.execute(text("SELECT modified FROM ftp_catalog_file WHERE path=:p"),
                                      {"p": file_path}).scalar_one() == "20260822140000"
            source.fail_read = False
            assert catalog.synchronize()["updated"] == 1
            assert connection.execute(text("SELECT pending_version_id FROM application WHERE id=:id"),
                                      {"id": application}).scalar_one() is not None
            del source.folders[position]["合成简历.pdf"]
            assert catalog.synchronize()["deleted"] == 1
            assert connection.execute(text("SELECT deleted_at FROM application WHERE id=:id"),
                                      {"id": application}).scalar_one() is not None
            del source.folders[role_path]["开发岗位"]
            catalog.synchronize()
            assert connection.execute(text("SELECT hidden FROM job WHERE id=:id"), {"id": job}).scalar_one()
        transaction.rollback()


def test_sync_discovers_ftp_departments_and_nested_jobs(monkeypatch, tmp_path):
    source = MemorySource()
    root = "新归档部门-" + uuid4().hex
    category = root + "/招聘项目"
    job = category + "/测试岗位"
    empty = root + "/空分类"
    for path in (root, category, job, empty):
        source.mkdir(path)
    source.upload(job, "样本.pdf", b"%PDF-sample")
    monkeypatch.setattr("app.core.storage.get_settings", lambda: SimpleNamespace(storage_root=str(tmp_path)))
    with owner_engine.connect() as connection, connection.begin() as transaction:
        outcome = catalog._apply(connection, source, None, [], verify_content=True)
        assert outcome["added"] == 1 and outcome["unassigned"] == 0
        rows = connection.execute(text("""
            SELECT f.path,f.parent_path,f.depth,f.kind,d.name AS department
            FROM ftp_catalog_folder f JOIN department d ON d.id=f.department_id
            WHERE f.path = ANY(:paths) ORDER BY f.depth,f.path
        """), {"paths": [root, category, job, empty]}).mappings().all()
        found = {row["path"]: (row["parent_path"], row["depth"], row["kind"], row["department"]) for row in rows}
        assert found == {root: (None, 1, "department", root), category: (root, 2, "folder", root),
                         empty: (root, 2, "job", root), job: (category, 3, "job", root)}
        assert connection.execute(text("""
            SELECT count(*) FROM department_admin da JOIN department d ON d.id=da.department_id WHERE d.name=:name
        """), {"name": root}).scalar_one() == 0
        assert catalog._apply(connection, source, None, [], verify_content=True)["unchanged"] == 1
        transaction.rollback()


def test_ftp_negotiates_utf8_before_opening_the_catalog(monkeypatch):
    calls = []

    class Client:
        def __init__(self, encoding):
            calls.append(("encoding", encoding))

        def __enter__(self):
            return self

        def __exit__(self, *result):
            return None

        def connect(self, host, port, timeout):
            calls.append(("connect", port))

        def login(self, user, password):
            calls.append(("login", user))

        def sendcmd(self, command):
            calls.append(("option", command))
            return "200 UTF8 enabled"

        def cwd(self, path):
            calls.append(("cwd", path))

    monkeypatch.setattr(ftp, "FTP", Client)
    settings = Settings(resume_ftp_host="test.invalid", resume_ftp_user="fixture",
                        resume_ftp_password="fixture", resume_ftp_tls=False, resume_ftp_root="/岗位目录")
    with ftp.open_source(settings):
        assert calls[-2:] == [("option", "OPTS UTF8 ON"), ("cwd", "/岗位目录")]


def test_stale_connection_reconnects_and_retries(monkeypatch):
    """长连接被 IIS 空闲超时掎断：整操作重试一次（重连后接着干），无配置的测试桩原样抛。"""
    attempts = []

    class Flaky:
        def __init__(self, tag):
            self.tag = tag

        def mlsd(self, location, facts):
            attempts.append(self.tag)
            if self.tag == "first":
                raise EOFError("服务器空闲超时已掎断连接")
            return [("候选人.pdf", {"type": "file", "size": "10", "modify": "20261201000000"})]

    monkeypatch.setattr(ftp, "_connect_client", lambda settings: Flaky("second"))
    source = ftp.FtpSource(Flaky("first"), settings=SimpleNamespace())
    assert [entry.name for entry in source.list("")] == ["候选人.pdf"]
    assert attempts == ["first", "second"]
    assert source.client.tag == "second"
    with pytest.raises(EOFError):
        ftp.FtpSource(Flaky("first")).list("")
    assert attempts == ["first", "second", "first"]


def test_purge_tombstone_blocks_resync_and_sweep(monkeypatch, tmp_path):
    """网站清理申请→FTP 反向删除闭环：墓碑防复活（B）、任务接力（C）、重复投递（D）、同步兜底（A）。"""
    source = MemorySource()
    admin = AuthContext(1, "", "", "super_admin", 1, [1, 2])
    namespace = "墓碑-" + uuid4().hex
    role_path = f"{namespace}/部门-1"
    position = f"{role_path}/开发岗位"
    file_path = f"{position}/候选人.pdf"
    monkeypatch.setattr(ftp, "enabled", lambda settings=None: True)

    @contextmanager
    def open_source():
        yield source

    monkeypatch.setattr(ftp, "open_source", open_source)
    monkeypatch.setattr(api.register_ftp_upload, "apply_async", lambda **kwargs: None)
    monkeypatch.setattr("app.core.storage.get_settings", lambda: type("Local", (), {"storage_root": str(tmp_path)})())
    monkeypatch.setattr(catalog, "fresh_departments", lambda connection, auth: auth.departments)
    monkeypatch.setattr(api, "fresh_departments", lambda connection, auth: auth.departments)
    monkeypatch.setitem(app.dependency_overrides, require_auth, lambda: admin)

    with owner_engine.connect() as connection, connection.begin() as transaction:
        class IsolatedEngine:
            @contextmanager
            def begin(self):
                with connection.begin_nested():
                    yield connection

        monkeypatch.setattr(catalog, "owner_engine", IsolatedEngine())
        monkeypatch.setattr(api, "owner_engine", IsolatedEngine())
        monkeypatch.setattr("worker.tasks.ftp_catalog.owner_engine", IsolatedEngine())
        with TestClient(app) as client:
            base = "/api/v1/job-catalog"
            assert client.post(base + "/departments", json={"name": namespace + "-部门"}).status_code == 201
            assert client.post(base + "/folders", json={"name": namespace}).status_code == 201
            assert client.post(base + "/folders", json={"parent": namespace, "name": "部门-1"}).status_code == 201
            created = client.post(base + "/folders", json={
                "parent": role_path, "name": "开发岗位", "department_id": 1,
            })
            assert created.status_code == 201, created.json()
            connection.execute(text("UPDATE job SET status='open' WHERE id=:job"),
                               {"job": created.json()["job_id"]})

            source.folders[position]["候选人.pdf"] = b"%PDF-first"
            source.versions[file_path] = "20261201000000"
            assert catalog.synchronize()["added"] == 1
            def mark_removed(path):
                row = connection.execute(text("""
                    SELECT a.id,a.candidate_id FROM application a
                    JOIN ftp_catalog_file f ON f.application_id=a.id WHERE f.path=:p
                """), {"p": path}).mappings().one()
                [(marked_path, removed_at)] = workflow.purge_application(connection, row, admin.user_id, "测试清理")
                assert marked_path == path and removed_at is not None
                assert connection.execute(text(
                    "SELECT 1 FROM application WHERE id=:a"), {"a": row["id"]}).first() is None
                return removed_at.isoformat()

            token = mark_removed(file_path)

            # 场景 B：删除任务重试期间同步先跑——墓碑保留，文件不复活
            source.fail_delete = True
            blocked = catalog.synchronize()
            assert blocked["added"] == 0 and blocked["deleted"] == 0
            assert connection.execute(text(
                "SELECT present, removed_at IS NOT NULL FROM ftp_catalog_file WHERE path=:p"),
                {"p": file_path}).one() == (True, True)
            assert connection.execute(text(
                "SELECT 1 FROM ftp_catalog_file WHERE path=:p AND application_id IS NOT NULL"),
                {"p": file_path}).first() is None

            # 场景 C：worker 反向删除任务——先删远端，成功后才清墓碑
            source.fail_delete = False
            assert delete_ftp_catalog_file(file_path, token) == {"status": "deleted", "path": file_path}
            assert "候选人.pdf" not in source.folders[position]
            assert connection.execute(text(
                "SELECT present, removed_at FROM ftp_catalog_file WHERE path=:p"),
                {"p": file_path}).one() == (False, None)

            # 场景 D：重复投递（墓碑已清）安全跳过
            assert delete_ftp_catalog_file(file_path, token) == {"status": "skipped", "path": file_path}

            # 场景 A：任务重试耗尽后由下一次同步兜底接力
            second = f"{position}/第二候选人.pdf"
            source.folders[position]["第二候选人.pdf"] = b"%PDF-two"
            source.versions[second] = "20261202000000"
            assert catalog.synchronize()["added"] == 1
            mark_removed(second)
            assert catalog.synchronize()["deleted"] == 1
            assert connection.execute(text(
                "SELECT present, removed_at FROM ftp_catalog_file WHERE path=:p"),
                {"p": second}).one() == (False, None)
            assert "第二候选人.pdf" not in source.folders[position]

            # 远端同名换版即使大小、时间戳相同也需保留，并由下轮同步重新入库。
            source.folders[position]["候选人.pdf"] = b"%PDF-third"
            assert catalog.synchronize()["added"] == 1
            replaced_token = mark_removed(file_path)
            assert delete_ftp_catalog_file(file_path)["status"] == "skipped"
            assert delete_ftp_catalog_file(file_path, token)["status"] == "skipped"
            source.folders[position]["候选人.pdf"] = b"%PDF-fresh"
            assert delete_ftp_catalog_file(file_path, replaced_token)["status"] == "replaced"
            assert source.folders[position]["候选人.pdf"] == b"%PDF-fresh"
            assert catalog.synchronize()["added"] == 1

            # 同步兜底采用同一版本检查。远端已经删除时，任务应幂等完成。
            mark_removed(file_path)
            source.folders[position]["候选人.pdf"] = b"%PDF-sweep"
            result = catalog.synchronize()
            assert result["added"] == 1 and result["deleted"] == 0
            assert source.folders[position]["候选人.pdf"] == b"%PDF-sweep"
            missing_token = mark_removed(file_path)
            del source.folders[position]["候选人.pdf"]
            assert delete_ftp_catalog_file(file_path, missing_token)["status"] == "missing"
            assert connection.execute(text(
                "SELECT present, removed_at FROM ftp_catalog_file WHERE path=:p"),
                {"p": file_path}).one() == (False, None)
        transaction.rollback()
