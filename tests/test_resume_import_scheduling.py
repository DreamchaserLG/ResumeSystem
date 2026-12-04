"""上传状态、路由和 OCR 容错回归。"""
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from fastapi.testclient import TestClient
import numpy as np
from sqlalchemy import text

from app.api import ftp_catalog as api
from app.core import ftp_catalog as catalog
from app.core import ftp_source as ftp
from app.core.auth import AuthContext, require_recruitment_access
from app.core.db import owner_engine
from app.main import app
from app.parsing import ocr
from test_ftp_catalog import MemorySource
from worker.queues import BULK_PARSE, USER_PARSE
from worker.tasks import ftp_catalog as tasks


def test_ST_S04_01_manual_ftp_import_is_targeted_and_recoverable(monkeypatch, tmp_path):
    source = MemorySource()
    parent, short = f"验收-{uuid4().hex}", "技术岗位"
    folder = f"{parent}/{short}"
    source.mkdir(parent)
    source.mkdir(folder)
    actor = [AuthContext(2, "", "", "dept_hr", 1, [1], [folder])]
    other = AuthContext(3, "", "", "dept_hr", 1, [1], [f"{parent}/另一岗位"])
    register = Mock()
    parse = Mock()

    @contextmanager
    def open_source():
        yield source

    monkeypatch.setattr(ftp, "enabled", lambda: True)
    monkeypatch.setattr(ftp, "open_source", open_source)
    monkeypatch.setattr("app.core.storage.get_settings", lambda: SimpleNamespace(storage_root=str(tmp_path)))
    monkeypatch.setattr(catalog, "fresh_departments", lambda _, auth: auth.departments)
    monkeypatch.setitem(app.dependency_overrides, require_recruitment_access, lambda: actor[0])
    monkeypatch.setattr(tasks.process_resume, "apply_async", parse)
    monkeypatch.setattr(tasks.register_ftp_upload, "apply_async", register)

    with owner_engine.connect() as connection, connection.begin():
        class IsolatedEngine:
            @contextmanager
            def begin(self):
                with connection.begin_nested():
                    yield connection

        monkeypatch.setattr(catalog, "owner_engine", IsolatedEngine())
        monkeypatch.setattr(tasks, "owner_engine", IsolatedEngine())
        job = connection.execute(text("""
            INSERT INTO job(title,department_id,status) VALUES(:title,1,'open') RETURNING id
        """), {"title": folder}).scalar_one()
        catalog._write_folder(connection, catalog.Folder(parent, 1, False, []), None)
        connection.execute(text("""
            INSERT INTO ftp_catalog_folder (path,department_id,job_id,managed_job)
            VALUES(:path,1,:job,false)
        """), {"path": folder, "job": job})
        endpoint = f"/api/v1/job-catalog/jobs/{job}/uploads"
        keys = [str(uuid4()), str(uuid4())]
        with TestClient(app) as client:
            for number, key in enumerate(keys):
                contents = f"%PDF-1.4 sample{number}".encode()
                register.side_effect = ConnectionError if number else None
                reply = client.post(endpoint, params={"request_id": key}, files={"file": ("合成.pdf", contents)})
                assert reply.status_code == 201
                assert client.get(f"{endpoint}/{key}").json() == {"status": "stored"}
            register.side_effect = None
            register.reset_mock()
            tasks.reconcile_ftp_uploads.run()
            assert [call.kwargs["args"][1] for call in register.call_args_list] == keys

            # 两份网页上传在单独登记后即路由到用户队列，从未运行整树同步。
            for key in keys:
                version = tasks.register_ftp_upload.run(job, key)["version_id"]
                assert version is not None
                result = client.get(f"{endpoint}/{key}").json()
                assert result["status"] == "parsing" and result["version_id"] == version
                assert parse.call_args.kwargs["queue"] == USER_PARSE
            assert parse.call_count == 2
            tasks.register_ftp_upload.run(job, keys[0])
            assert parse.call_count == 2
            repeat = client.post(endpoint, params={"request_id": keys[0]},
                                 files={"file": ("合成.pdf", b"%PDF-1.4 sample0")})
            conflict = client.post(endpoint, params={"request_id": keys[0]},
                                   files={"file": ("合成.pdf", b"%PDF-1.4 changed")})
            assert repeat.status_code == 201 and conflict.status_code == 409
            assert len([name for name in source.folders[folder] if name.endswith(".pdf")]) == 2
            actor[0] = other
            assert client.get(f"{endpoint}/{keys[0]}").status_code == 404
            actor[0] = AuthContext(2, "", "", "dept_hr", 1, [1], [folder])
            connection.execute(text("UPDATE resume_version SET status='published' WHERE id=:v"), {"v": version})
            assert client.get(f"{endpoint}/{keys[1]}").json()["status"] == "published"

            source.upload(folder, "夜间样本.pdf", b"%PDF-1.4 bulk")
            entry = next(e for e in source.list(folder) if e.name == "夜间样本.pdf")
            catalog._write_file(connection, source, catalog.Folder(folder, 1, True, [entry]), job, entry, None, [])
            assert tasks._queue_parses() == 1 and parse.call_args.kwargs["queue"] == BULK_PARSE
        connection.rollback()


def test_UT_S04_01_empty_layout_numpy_result(monkeypatch):
    monkeypatch.setattr(ocr, "_layout_model", SimpleNamespace(predict=lambda _: [{"boxes": np.array([])}]))
    monkeypatch.setattr(ocr, "_layout_unavailable", False)
    assert ocr.get_layout_regions("unused.png") == []


def test_UT_S04_02_nightly_sync_retries_busy_catalog(monkeypatch):
    from celery.exceptions import Retry
    import pytest

    scan = Mock(side_effect=[{"status": "busy"}, {"status": "complete", "queued": 2}])
    monkeypatch.setattr(tasks.sync_ftp_catalog, "run", scan)
    retry = Mock(side_effect=Retry)
    monkeypatch.setattr(tasks.sync_ftp_job_catalog_nightly, "retry", retry)
    with pytest.raises(Retry):
        tasks.sync_ftp_job_catalog_nightly.run()
    retry.assert_called_once_with(countdown=300)
    assert tasks.sync_ftp_job_catalog_nightly.run()["queued"] == 2
