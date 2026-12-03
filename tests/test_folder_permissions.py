"""S01 用户文件夹权限（UT/ST）— 规格：logos/resources/test/core-S01-test-cases.md。

授权单位 = 岗位管理顶层文件夹（ftp_catalog_folder 中不含 "/" 且 department_id 非空的 path），
服务端翻译为 department_admin 部门授权；"*" = 全公司（全部 active 部门）。
"""
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.db import owner_engine
from app.main import app
from conftest import sign_in

ADMIN = {"email": "admin@company.internal", "password": "admin123"}


def _setup_folders(tag: str) -> dict:
    """创建两个绑定部门的顶层文件夹 + 一个未绑定部门的顶层文件夹，返回 id/path 映射。"""
    with owner_engine.begin() as db:
        dept_a = db.execute(text(
            "INSERT INTO department(name,status) VALUES(:n,'active') RETURNING id"),
            {"n": f"文件夹权限测试部A-{tag}"}).scalar_one()
        dept_b = db.execute(text(
            "INSERT INTO department(name,status) VALUES(:n,'active') RETURNING id"),
            {"n": f"文件夹权限测试部B-{tag}"}).scalar_one()
        folder_a, folder_b, folder_free = f"A招聘-{tag}", f"B招聘-{tag}", f"未绑定-{tag}"
        for path, dept in ((folder_a, dept_a), (folder_b, dept_b), (folder_free, None)):
            db.execute(text("""
                INSERT INTO ftp_catalog_folder(path,department_id,present)
                VALUES(:p,:d,true)
                ON CONFLICT(path) DO UPDATE SET department_id=:d, present=true
            """), {"p": path, "d": dept})
    return {"dept_a": dept_a, "dept_b": dept_b,
            "folder_a": folder_a, "folder_b": folder_b, "folder_free": folder_free}


def _cleanup_folders(context: dict) -> None:
    with owner_engine.begin() as db:
        for key in ("folder_a", "folder_b", "folder_free"):
            db.execute(text("DELETE FROM ftp_catalog_folder WHERE path=:p"), {"p": context[key]})
        db.execute(text("DELETE FROM department WHERE id IN (:a,:b)"),
                   {"a": context["dept_a"], "b": context["dept_b"]})


def _mk_user(client, headers, tag: str, folder_paths=None) -> dict:
    body = {"email": f"foldperm-{tag}-{uuid4().hex[:8]}@company.internal",
            "password": "foldperm-pass!", "display_name": f"文件夹权限验证-{tag}",
            "phone": "13800000000", "office": "测试"}
    if folder_paths is not None:
        body["folder_paths"] = folder_paths
    response = client.post("/api/v1/admin/users", json=body, headers=headers)
    response.raise_for_status()
    return {**body, "user_id": response.json()["user_id"],
            "folders": response.json().get("folders", [])}


def _grants_of(user_id: int) -> set[int]:
    with owner_engine.connect() as db:
        return {row[0] for row in db.execute(
            text("SELECT department_id FROM department_admin WHERE user_id=:u"), {"u": user_id})}


def _perm_version(user_id: int) -> int:
    with owner_engine.connect() as db:
        return db.execute(text(
            "SELECT perm_version FROM app_user WHERE id=:u"), {"u": user_id}).scalar_one()


def test_UT_S01_01_grant_single_top_folder():
    tag = uuid4().hex[:8]
    context = _setup_folders(tag)
    try:
        with TestClient(app) as client:
            admin = sign_in(client, ADMIN).json()
            headers = {"X-Session-Token": admin["token"]}
            user = _mk_user(client, headers, tag)
            response = client.put(f"/api/v1/admin/users/{user['user_id']}/folders",
                                  json={"folders": [context["folder_a"]]}, headers=headers)
            assert response.status_code == 200
            assert response.json() == {"ok": True, "folders": [context["folder_a"]]}
            assert _grants_of(user["user_id"]) == {context["dept_a"]}
    finally:
        _cleanup_folders(context)


def test_UT_S01_02_grant_all_folders_means_whole_company():
    tag = uuid4().hex[:8]
    context = _setup_folders(tag)
    try:
        with TestClient(app) as client:
            admin = sign_in(client, ADMIN).json()
            headers = {"X-Session-Token": admin["token"]}
            user = _mk_user(client, headers, tag)
            response = client.put(f"/api/v1/admin/users/{user['user_id']}/folders",
                                  json={"folders": ["*"]}, headers=headers)
            assert response.status_code == 200
            assert response.json()["folders"] == ["*"]
            with owner_engine.connect() as db:
                active = {row[0] for row in db.execute(
                    text("SELECT id FROM department WHERE status='active'"))}
            assert _grants_of(user["user_id"]) == active
    finally:
        _cleanup_folders(context)


def test_UT_S01_03_invalid_folders_rejected_without_change():
    tag = uuid4().hex[:8]
    context = _setup_folders(tag)
    try:
        with TestClient(app) as client:
            admin = sign_in(client, ADMIN).json()
            headers = {"X-Session-Token": admin["token"]}
            user = _mk_user(client, headers, tag, folder_paths=[context["folder_a"]])
            path = f"/api/v1/admin/users/{user['user_id']}/folders"
            missing = client.put(path, json={"folders": ["不存在的目录-x"]}, headers=headers)
            assert missing.status_code == 404
            # 子文件夹权限（S03）后：不存在的任意层级路径 → 404（不再限制只能授予顶层）
            nested = client.put(path, json={"folders": [context["folder_a"] + "/子目录"]}, headers=headers)
            assert nested.status_code == 404
            unbound = client.put(path, json={"folders": [context["folder_free"]]}, headers=headers)
            assert unbound.status_code == 422
            mixed = client.put(path, json={"folders": ["*", context["folder_a"]]}, headers=headers)
            assert mixed.status_code == 422
            assert _grants_of(user["user_id"]) == {context["dept_a"]}
    finally:
        _cleanup_folders(context)


def test_UT_S01_04_diff_update_bumps_perm_version_and_audits():
    tag = uuid4().hex[:8]
    context = _setup_folders(tag)
    try:
        with TestClient(app) as client:
            admin = sign_in(client, ADMIN).json()
            headers = {"X-Session-Token": admin["token"]}
            user = _mk_user(client, headers, tag, folder_paths=[context["folder_a"]])
            user_id = user["user_id"]
            before = _perm_version(user_id)
            response = client.put(f"/api/v1/admin/users/{user_id}/folders",
                                  json={"folders": [context["folder_a"], context["folder_b"]]},
                                  headers=headers)
            assert response.status_code == 200
            assert _grants_of(user_id) == {context["dept_a"], context["dept_b"]}
            assert _perm_version(user_id) == before + 1
            with owner_engine.connect() as db:
                detail = db.execute(text("""
                    SELECT detail FROM audit_log
                    WHERE action='permission_grant' AND target_id=:t AND actor_id=:a
                    ORDER BY id DESC LIMIT 1
                """), {"t": str(user_id), "a": admin["session"]["user_id"]}).scalar_one()
            assert context["dept_b"] in detail["departments"]
            assert context["folder_b"] in detail["folders"]
    finally:
        _cleanup_folders(context)


def test_UT_S01_05_super_admin_and_self_are_not_editable():
    tag = uuid4().hex[:8]
    context = _setup_folders(tag)
    try:
        with TestClient(app) as client:
            admin = sign_in(client, ADMIN).json()
            headers = {"X-Session-Token": admin["token"]}
            email = f"foldperm-super-{tag}@company.internal"
            with owner_engine.begin() as db:
                other_admin = db.execute(text(
                    "INSERT INTO app_user(email,display_name) VALUES(:e,'超管验证') RETURNING id"),
                    {"e": email}).scalar_one()
                db.execute(text("INSERT INTO system_admin(user_id) VALUES(:i)"), {"i": other_admin})
            try:
                self_response = client.put(
                    f"/api/v1/admin/users/{admin['session']['user_id']}/folders",
                    json={"folders": [context["folder_a"]]}, headers=headers)
                assert self_response.status_code == 409
                super_response = client.put(f"/api/v1/admin/users/{other_admin}/folders",
                                            json={"folders": [context["folder_a"]]}, headers=headers)
                assert super_response.status_code == 403
            finally:
                with owner_engine.begin() as db:
                    db.execute(text("DELETE FROM app_user WHERE id=:i"), {"i": other_admin})
    finally:
        _cleanup_folders(context)


def test_UT_S01_06_create_user_with_folder_paths():
    tag = uuid4().hex[:8]
    context = _setup_folders(tag)
    try:
        with TestClient(app) as client:
            admin = sign_in(client, ADMIN).json()
            headers = {"X-Session-Token": admin["token"]}
            user = _mk_user(client, headers, tag, folder_paths=[context["folder_a"]])
            assert user["folders"] == [context["folder_a"]]
            assert _grants_of(user["user_id"]) == {context["dept_a"]}
            client.delete(f"/api/v1/admin/users/{user['user_id']}", headers=headers).raise_for_status()
    finally:
        _cleanup_folders(context)


def test_UT_S01_07_create_user_without_folders_is_unassigned():
    tag = uuid4().hex[:8]
    context = _setup_folders(tag)
    try:
        with TestClient(app) as client:
            admin = sign_in(client, ADMIN).json()
            headers = {"X-Session-Token": admin["token"]}
            user = _mk_user(client, headers, tag)
            assert user["folders"] == []
            assert _grants_of(user["user_id"]) == set()
            client.delete(f"/api/v1/admin/users/{user['user_id']}", headers=headers).raise_for_status()
    finally:
        _cleanup_folders(context)


def test_UT_S01_08_organization_reverse_resolves_folders():
    tag = uuid4().hex[:8]
    context = _setup_folders(tag)
    try:
        with TestClient(app) as client:
            admin = sign_in(client, ADMIN).json()
            headers = {"X-Session-Token": admin["token"]}
            user = _mk_user(client, headers, tag, folder_paths=[context["folder_a"]])
            users = client.get("/api/v1/admin/organization", headers=headers).json()["users"]
            row = next(item for item in users if item["id"] == user["user_id"])
            assert row["folders"] == [context["folder_a"]]
            assert row["departments"] == [context["dept_a"]]
    finally:
        _cleanup_folders(context)


def test_ST_S01_01_folder_change_invalidates_existing_session():
    tag = uuid4().hex[:8]
    context = _setup_folders(tag)
    try:
        with TestClient(app) as client:
            admin = sign_in(client, ADMIN).json()
            admin_headers = {"X-Session-Token": admin["token"]}
            user = _mk_user(client, admin_headers, tag, folder_paths=[context["folder_a"]])
            hr_session = sign_in(client, {"email": user["email"], "password": user["password"]}).json()
            old_token = {"X-Session-Token": hr_session["token"]}
            assert client.get("/api/v1/auth/me", headers=old_token).status_code == 200
            change = client.put(f"/api/v1/admin/users/{user['user_id']}/folders",
                                json={"folders": [context["folder_b"]]}, headers=admin_headers)
            assert change.status_code == 200
            assert client.get("/api/v1/auth/me", headers=old_token).status_code == 401
            fresh = sign_in(client, {"email": user["email"], "password": user["password"]}).json()
            assert client.get("/api/v1/auth/me",
                              headers={"X-Session-Token": fresh["token"]}).status_code == 200
    finally:
        _cleanup_folders(context)


def test_ST_S01_02_folder_grant_scopes_job_visibility():
    tag = uuid4().hex[:8]
    context = _setup_folders(tag)
    job_a = job_b = None
    try:
        with owner_engine.begin() as db:
            job_a = db.execute(text(
                "INSERT INTO job(title,department_id,status) VALUES(:t,:d,'open') RETURNING id"),
                {"t": f"岗位A-{tag}", "d": context["dept_a"]}).scalar_one()
            job_b = db.execute(text(
                "INSERT INTO job(title,department_id,status) VALUES(:t,:d,'open') RETURNING id"),
                {"t": f"岗位B-{tag}", "d": context["dept_b"]}).scalar_one()
        with TestClient(app) as client:
            admin = sign_in(client, ADMIN).json()
            admin_headers = {"X-Session-Token": admin["token"]}
            user = _mk_user(client, admin_headers, tag, folder_paths=[context["folder_a"]])
            hr = sign_in(client, {"email": user["email"], "password": user["password"]}).json()
            items = client.get("/api/v1/jobs",
                               headers={"X-Session-Token": hr["token"]}).json()["items"]
            titles = {item["title"] for item in items}
            assert f"岗位A-{tag}" in titles
            assert f"岗位B-{tag}" not in titles
    finally:
        with owner_engine.begin() as db:
            db.execute(text("DELETE FROM job WHERE id IN (:a,:b)"), {"a": job_a, "b": job_b})
        _cleanup_folders(context)


def test_ST_S01_03_all_company_grant_sees_every_folder_and_job():
    tag = uuid4().hex[:8]
    context = _setup_folders(tag)
    job_a = job_b = None
    try:
        with owner_engine.begin() as db:
            job_a = db.execute(text(
                "INSERT INTO job(title,department_id,status) VALUES(:t,:d,'open') RETURNING id"),
                {"t": f"全公司岗位A-{tag}", "d": context["dept_a"]}).scalar_one()
            job_b = db.execute(text(
                "INSERT INTO job(title,department_id,status) VALUES(:t,:d,'open') RETURNING id"),
                {"t": f"全公司岗位B-{tag}", "d": context["dept_b"]}).scalar_one()
        with TestClient(app) as client:
            admin = sign_in(client, ADMIN).json()
            admin_headers = {"X-Session-Token": admin["token"]}
            user = _mk_user(client, admin_headers, tag, folder_paths=["*"])
            hr = sign_in(client, {"email": user["email"], "password": user["password"]}).json()
            hr_headers = {"X-Session-Token": hr["token"]}
            titles = {item["title"] for item in
                      client.get("/api/v1/jobs", headers=hr_headers).json()["items"]}
            assert {f"全公司岗位A-{tag}", f"全公司岗位B-{tag}"} <= titles
            catalog = client.get("/api/v1/job-catalog", headers=hr_headers).json()
            if catalog.get("enabled"):
                top = {f["path"] for f in catalog["folders"] if "/" not in f["path"]}
                assert {context["folder_a"], context["folder_b"]} <= top
            assert client.get("/api/v1/admin/organization", headers=hr_headers).status_code == 403
    finally:
        with owner_engine.begin() as db:
            db.execute(text("DELETE FROM job WHERE id IN (:a,:b)"), {"a": job_a, "b": job_b})
        _cleanup_folders(context)


def test_ST_S01_04_clear_grants_script_is_idempotent():
    snapshot = None
    perm_snapshot = None
    try:
        with owner_engine.begin() as db:
            snapshot = db.execute(text(
                "SELECT department_id,user_id,granted_by FROM department_admin")).all()
            # 脚本同时清零 user_folder_perm（S03 起），一并快照以便恢复
            perm_snapshot = db.execute(text(
                "SELECT user_id,folder_path,granted_by FROM user_folder_perm")).all()
        script = Path("scripts/clear_department_grants.sql").read_text(encoding="utf-8")
        for _ in range(2):
            with owner_engine.begin() as db:
                db.execute(text(script))
        with owner_engine.connect() as db:
            assert db.execute(text("SELECT count(*) FROM department_admin")).scalar_one() == 0
            assert db.execute(text("SELECT count(*) FROM user_folder_perm")).scalar_one() == 0
    finally:
        if snapshot is not None:
            with owner_engine.begin() as db:
                for row in snapshot:
                    db.execute(text("""
                        INSERT INTO department_admin(department_id,user_id,granted_by)
                        VALUES(:d,:u,:g) ON CONFLICT DO NOTHING
                    """), {"d": row[0], "u": row[1], "g": row[2]})
                for row in perm_snapshot or []:
                    db.execute(text("""
                        INSERT INTO user_folder_perm(user_id,folder_path,granted_by)
                        VALUES(:u,:p,:g) ON CONFLICT DO NOTHING
                    """), {"u": row[0], "p": row[1], "g": row[2]})


def test_ST_S01_05_legacy_department_endpoints_stay_compatible():
    tag = uuid4().hex[:8]
    context = _setup_folders(tag)
    try:
        with TestClient(app) as client:
            admin = sign_in(client, ADMIN).json()
            headers = {"X-Session-Token": admin["token"]}
            user = _mk_user(client, headers, tag)
            granted = client.post("/api/v1/admin/grant-dept-hr",
                                  json={"user_id": user["user_id"], "department_id": context["dept_a"]},
                                  headers=headers)
            assert granted.status_code == 200
            users = client.get("/api/v1/admin/organization", headers=headers).json()["users"]
            row = next(item for item in users if item["id"] == user["user_id"])
            assert row["departments"] == [context["dept_a"]]
            assert row["folders"] == [context["folder_a"]]
            revoked = client.post("/api/v1/admin/revoke-dept-hr",
                                  json={"user_id": user["user_id"], "department_id": context["dept_a"]},
                                  headers=headers)
            assert revoked.status_code == 200
            assert _grants_of(user["user_id"]) == set()
    finally:
        _cleanup_folders(context)
