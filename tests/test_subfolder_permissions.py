"""S03 子文件夹权限（UT/ST）— 规格：logos/resources/test/core-S03-test-cases.md。

授权单位扩展为任意层级文件夹路径：user_folder_perm 为授权事实源（'*'=全公司），
翻译层继续落 department_admin（RLS 零改动）；岗位页与目录树按授权前缀隔离，
未绑定文件夹的岗位按部门回退，遗留部门授权回退顶层映射显示。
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
    """顶层 T(D1)/F2(D2)；子目录 T/S1(D1)、T/S2(D1)、T/S3(无部门，继承祖先)；
    全链无部门的独立子目录 Tfree/X；返回 id/path 映射。"""
    with owner_engine.begin() as db:
        dept_a = db.execute(text(
            "INSERT INTO department(name,status) VALUES(:n,'active') RETURNING id"),
            {"n": f"子文件夹测试部A-{tag}"}).scalar_one()
        dept_b = db.execute(text(
            "INSERT INTO department(name,status) VALUES(:n,'active') RETURNING id"),
            {"n": f"子文件夹测试部B-{tag}"}).scalar_one()
        top, top_b = f"T招聘-{tag}", f"F2招聘-{tag}"
        s1, s2, s3 = f"{top}/S1-{tag}", f"{top}/S2-{tag}", f"{top}/S3-{tag}"
        free, free_x = f"T自由-{tag}", f"T自由-{tag}/X-{tag}"
        for path, dept in ((top, dept_a), (top_b, dept_b), (s1, dept_a), (s2, dept_a),
                           (s3, None), (free, None), (free_x, None)):
            db.execute(text("""
                INSERT INTO ftp_catalog_folder(path,department_id,present)
                VALUES(:p,:d,true)
                ON CONFLICT(path) DO UPDATE SET department_id=:d, present=true
            """), {"p": path, "d": dept})
    return {"dept_a": dept_a, "dept_b": dept_b,
            "top": top, "top_b": top_b, "s1": s1, "s2": s2, "s3": s3,
            "free": free, "free_x": free_x}


def _cleanup_folders(context: dict) -> None:
    with owner_engine.begin() as db:
        for key in ("top", "top_b", "s1", "s2", "s3", "free", "free_x"):
            db.execute(text("DELETE FROM ftp_catalog_folder WHERE path=:p"), {"p": context[key]})
        db.execute(text("DELETE FROM department WHERE id IN (:a,:b)"),
                   {"a": context["dept_a"], "b": context["dept_b"]})


def _mk_user(client, headers, tag: str, folder_paths=None) -> dict:
    body = {"email": f"subfolder-{tag}-{uuid4().hex[:8]}@company.internal",
            "password": "subfolder-pass!", "display_name": f"子文件夹验证-{tag}",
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


def _perms_of(user_id: int) -> set[str]:
    with owner_engine.connect() as db:
        return {row[0] for row in db.execute(
            text("SELECT folder_path FROM user_folder_perm WHERE user_id=:u"), {"u": user_id})}


def _bind_job(dept_id: int, path: str | None, title: str) -> int:
    """建岗位；path 非空时把岗位绑定到该文件夹。返回 job_id。"""
    with owner_engine.begin() as db:
        job_id = db.execute(text(
            "INSERT INTO job(title,department_id,status) VALUES(:t,:d,'open') RETURNING id"),
            {"t": title, "d": dept_id}).scalar_one()
        if path:
            db.execute(text(
                "UPDATE ftp_catalog_folder SET job_id=:j WHERE path=:p"),
                {"j": job_id, "p": path})
        return job_id


def _unbind_job(job_id: int, paths: list[str]) -> None:
    with owner_engine.begin() as db:
        for path in paths:
            db.execute(text(
                "UPDATE ftp_catalog_folder SET job_id=NULL WHERE path=:p"), {"p": path})
        db.execute(text("DELETE FROM job WHERE id=:j"), {"j": job_id})


def _sign_in_as(client, user: dict):
    session = sign_in(client, {"email": user["email"], "password": user["password"]}).json()
    return {"X-Session-Token": session["token"]}


def test_UT_S03_01_grant_subfolder_path():
    tag = uuid4().hex[:8]
    context = _setup_folders(tag)
    try:
        with TestClient(app) as client:
            admin = sign_in(client, ADMIN).json()
            headers = {"X-Session-Token": admin["token"]}
            user = _mk_user(client, headers, tag)
            response = client.put(f"/api/v1/admin/users/{user['user_id']}/folders",
                                  json={"folders": [context["s1"]]}, headers=headers)
            assert response.status_code == 200
            assert response.json() == {"ok": True, "folders": [context["s1"]]}
            assert _perms_of(user["user_id"]) == {context["s1"]}
            assert _grants_of(user["user_id"]) == {context["dept_a"]}
    finally:
        _cleanup_folders(context)


def test_UT_S03_02_department_inherited_from_nearest_ancestor():
    tag = uuid4().hex[:8]
    context = _setup_folders(tag)
    try:
        with TestClient(app) as client:
            admin = sign_in(client, ADMIN).json()
            headers = {"X-Session-Token": admin["token"]}
            user = _mk_user(client, headers, tag)
            # T/S3 自身未绑定部门，部门继承最近祖先 T（D1）
            response = client.put(f"/api/v1/admin/users/{user['user_id']}/folders",
                                  json={"folders": [context["s3"]]}, headers=headers)
            assert response.status_code == 200
            assert response.json()["folders"] == [context["s3"]]
            assert _grants_of(user["user_id"]) == {context["dept_a"]}
    finally:
        _cleanup_folders(context)


def test_UT_S03_03_invalid_paths_rejected_without_change():
    tag = uuid4().hex[:8]
    context = _setup_folders(tag)
    try:
        with TestClient(app) as client:
            admin = sign_in(client, ADMIN).json()
            headers = {"X-Session-Token": admin["token"]}
            user = _mk_user(client, headers, tag, folder_paths=[context["s1"]])
            path = f"/api/v1/admin/users/{user['user_id']}/folders"
            # 全链无部门绑定的独立子目录
            unbound = client.put(path, json={"folders": [context["free_x"]]}, headers=headers)
            assert unbound.status_code == 422
            # 不存在的路径
            missing = client.put(path, json={"folders": ["不存在的目录-x/y"]}, headers=headers)
            assert missing.status_code == 404
            # 全公司不能与其他文件夹混选；重复项拒绝
            mixed = client.put(path, json={"folders": ["*", context["s1"]]}, headers=headers)
            assert mixed.status_code == 422
            duplicated = client.put(path, json={"folders": [context["s1"], context["s1"]]},
                                    headers=headers)
            assert duplicated.status_code == 422
            assert _grants_of(user["user_id"]) == {context["dept_a"]}
            assert _perms_of(user["user_id"]) == {context["s1"]}
    finally:
        _cleanup_folders(context)


def test_UT_S03_04_mixed_levels_then_all_company_replacement():
    tag = uuid4().hex[:8]
    context = _setup_folders(tag)
    try:
        with TestClient(app) as client:
            admin = sign_in(client, ADMIN).json()
            headers = {"X-Session-Token": admin["token"]}
            user = _mk_user(client, headers, tag, folder_paths=[context["s1"]])
            path = f"/api/v1/admin/users/{user['user_id']}/folders"
            response = client.put(path, json={"folders": [context["top"], context["top_b"]]},
                                  headers=headers)
            assert response.status_code == 200
            assert _grants_of(user["user_id"]) == {context["dept_a"], context["dept_b"]}
            assert _perms_of(user["user_id"]) == {context["top"], context["top_b"]}
            response = client.put(path, json={"folders": ["*"]}, headers=headers)
            assert response.status_code == 200
            with owner_engine.connect() as db:
                active = {row[0] for row in db.execute(
                    text("SELECT id FROM department WHERE status='active'"))}
            assert _grants_of(user["user_id"]) == active
            assert _perms_of(user["user_id"]) == {"*"}
    finally:
        _cleanup_folders(context)


def test_UT_S03_05_organization_shows_exact_paths():
    tag = uuid4().hex[:8]
    context = _setup_folders(tag)
    try:
        with TestClient(app) as client:
            admin = sign_in(client, ADMIN).json()
            headers = {"X-Session-Token": admin["token"]}
            user = _mk_user(client, headers, tag, folder_paths=[context["s1"]])
            users = client.get("/api/v1/admin/organization", headers=headers).json()["users"]
            row = next(item for item in users if item["id"] == user["user_id"])
            assert row["folders"] == [context["s1"]]
            assert row["departments"] == [context["dept_a"]]
    finally:
        _cleanup_folders(context)


def test_UT_S03_06_create_user_with_subfolder_and_cascade_cleanup():
    tag = uuid4().hex[:8]
    context = _setup_folders(tag)
    try:
        with TestClient(app) as client:
            admin = sign_in(client, ADMIN).json()
            headers = {"X-Session-Token": admin["token"]}
            user = _mk_user(client, headers, tag, folder_paths=[context["s1"]])
            assert user["folders"] == [context["s1"]]
            assert _perms_of(user["user_id"]) == {context["s1"]}
            assert _grants_of(user["user_id"]) == {context["dept_a"]}
            client.delete(f"/api/v1/admin/users/{user['user_id']}",
                          headers=headers).raise_for_status()
            # 账号删除后 user_folder_perm 级联清除
            assert _perms_of(user["user_id"]) == set()
    finally:
        _cleanup_folders(context)


def test_UT_S03_07_legacy_department_grant_falls_back_to_top_folders():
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
            # 遗留部门授权无路径行 → 回退为该部门的顶层文件夹映射
            assert row["folders"] == [context["top"]]
            assert row["departments"] == [context["dept_a"]]
            assert _perms_of(user["user_id"]) == set()
    finally:
        _cleanup_folders(context)


def test_ST_S03_01_prefix_scopes_jobs_and_catalog_tree():
    tag = uuid4().hex[:8]
    context = _setup_folders(tag)
    job_a = job_b = job_c = None
    candidate = document = version = application = None
    granted = f"{context['top']}/岗位%_{tag}"
    sibling = f"{context['top']}/岗位外_{tag}"
    path_a, path_b = f"{granted}/招聘", f"{sibling}/招聘"
    dept = context["dept_a"]
    try:
        with owner_engine.begin() as db:
            db.execute(text("INSERT INTO ftp_catalog_folder(path,department_id) VALUES(:p,:d)"),
                       [{"p": p, "d": dept} for p in (granted, sibling, path_a, path_b)])
        job_a = _bind_job(dept, path_a, f"子树岗位A-{tag}")
        job_b = _bind_job(dept, path_b, f"子树岗位B-{tag}")
        job_c = _bind_job(dept, None, f"部门岗位C-{tag}")
        with owner_engine.begin() as db:
            candidate = db.execute(text("INSERT INTO candidate DEFAULT VALUES RETURNING id")).scalar_one()
            document = db.execute(text("""
                INSERT INTO resume_document(candidate_id,object_key,mime_type,sha256)
                VALUES (:c,:key,'application/pdf',:key) RETURNING id
            """), {"c": candidate, "key": tag}).scalar_one()
            version = db.execute(text("""
                INSERT INTO resume_version(document_id,version_no,parser_version)
                VALUES (:doc,1,'test') RETURNING id
            """), {"doc": document}).scalar_one()
            application = db.execute(text("""
                INSERT INTO application(job_id,submitted_job_id,candidate_id,submitted_department_id,
                                        handling_department_id,submitted_version_id)
                VALUES (:job,:job,:c,:d,:d,:version) RETURNING id
            """), {"job": job_b, "c": candidate, "d": dept, "version": version}).scalar_one()
        with TestClient(app) as client:
            admin = sign_in(client, ADMIN).json()
            headers = {"X-Session-Token": admin["token"]}
            user = _mk_user(client, headers, tag, folder_paths=[granted])
            hr_headers = _sign_in_as(client, user)
            items = client.get("/api/v1/jobs", headers=hr_headers).json()["items"]
            titles = {item["title"] for item in items}
            assert f"子树岗位A-{tag}" in titles
            assert f"子树岗位B-{tag}" not in titles
            # 未绑定文件夹的 D1 岗位按部门回退可见
            assert f"部门岗位C-{tag}" in titles
            assert client.get(f"/api/v1/jobs/{job_a}/candidates?ranking=sql", headers=hr_headers).status_code == 200
            assert client.get(f"/api/v1/jobs/{job_b}/candidates?ranking=sql", headers=hr_headers).status_code == 404
            catalog = client.get("/api/v1/job-catalog", headers=hr_headers).json()
            if catalog.get("enabled"):
                visible = {f["path"] for f in catalog["folders"]}
                assert {context["top"], granted, path_a} <= visible
                assert not {sibling, path_b} & visible
    finally:
        with owner_engine.begin() as db:
            db.execute(text("DELETE FROM application WHERE id=:id"), {"id": application})
            db.execute(text("DELETE FROM resume_version WHERE id=:id"), {"id": version})
            db.execute(text("DELETE FROM resume_document WHERE id=:id"), {"id": document})
            db.execute(text("DELETE FROM candidate WHERE id=:id"), {"id": candidate})
        for job_id, paths in ((job_a, [path_a]), (job_b, [path_b]), (job_c, [])):
            if job_id:
                _unbind_job(job_id, paths)
        with owner_engine.begin() as db:
            db.execute(text("DELETE FROM ftp_catalog_folder WHERE path=ANY(:paths)"),
                       {"paths": [path_a, path_b, granted, sibling]})
        _cleanup_folders(context)


def test_ST_S03_02_all_company_grant_keeps_full_visibility():
    tag = uuid4().hex[:8]
    context = _setup_folders(tag)
    job_a = job_b = None
    try:
        job_a = _bind_job(context["dept_a"], context["s1"], f"全司岗位A-{tag}")
        job_b = _bind_job(context["dept_b"], None, f"全司岗位B-{tag}")
        with TestClient(app) as client:
            admin = sign_in(client, ADMIN).json()
            headers = {"X-Session-Token": admin["token"]}
            user = _mk_user(client, headers, tag, folder_paths=["*"])
            hr_headers = _sign_in_as(client, user)
            titles = {item["title"] for item in
                      client.get("/api/v1/jobs", headers=hr_headers).json()["items"]}
            assert {f"全司岗位A-{tag}", f"全司岗位B-{tag}"} <= titles
            catalog = client.get("/api/v1/job-catalog", headers=hr_headers).json()
            if catalog.get("enabled"):
                visible = {f["path"] for f in catalog["folders"]}
                assert {context["top"], context["top_b"], context["s1"]} <= visible
    finally:
        _unbind_job(job_a, [context["s1"]])
        _unbind_job(job_b, [])
        _cleanup_folders(context)


def test_ST_S03_03_permission_change_invalidates_and_rescopes():
    tag = uuid4().hex[:8]
    context = _setup_folders(tag)
    job_a = job_b = None
    try:
        job_a = _bind_job(context["dept_a"], context["s1"], f"切换岗位A-{tag}")
        job_b = _bind_job(context["dept_a"], context["s2"], f"切换岗位B-{tag}")
        with TestClient(app) as client:
            admin = sign_in(client, ADMIN).json()
            admin_headers = {"X-Session-Token": admin["token"]}
            user = _mk_user(client, admin_headers, tag, folder_paths=[context["s1"]])
            old_headers = _sign_in_as(client, user)
            assert client.get("/api/v1/auth/me", headers=old_headers).status_code == 200
            change = client.put(f"/api/v1/admin/users/{user['user_id']}/folders",
                                json={"folders": [context["s2"]]}, headers=admin_headers)
            assert change.status_code == 200
            # 授权变更后旧会话失效
            assert client.get("/api/v1/auth/me", headers=old_headers).status_code == 401
            new_headers = _sign_in_as(client, user)
            titles = {item["title"] for item in
                      client.get("/api/v1/jobs", headers=new_headers).json()["items"]}
            assert f"切换岗位B-{tag}" in titles
            assert f"切换岗位A-{tag}" not in titles
    finally:
        _unbind_job(job_a, [context["s1"]])
        _unbind_job(job_b, [context["s2"]])
        _cleanup_folders(context)


def test_ST_S03_04_legacy_department_grant_behavior_unchanged():
    tag = uuid4().hex[:8]
    context = _setup_folders(tag)
    job_a = job_b = job_c = None
    try:
        job_a = _bind_job(context["dept_a"], context["s1"], f"遗留岗位A-{tag}")
        job_b = _bind_job(context["dept_a"], context["s2"], f"遗留岗位B-{tag}")
        job_c = _bind_job(context["dept_a"], None, f"遗留岗位C-{tag}")
        with TestClient(app) as client:
            admin = sign_in(client, ADMIN).json()
            headers = {"X-Session-Token": admin["token"]}
            user = _mk_user(client, headers, tag)
            granted = client.post("/api/v1/admin/grant-dept-hr",
                                  json={"user_id": user["user_id"], "department_id": context["dept_a"]},
                                  headers=headers)
            assert granted.status_code == 200
            hr_headers = _sign_in_as(client, user)
            # 无 folder_prefixes → 走原部门规则：同部门全部岗位可见
            titles = {item["title"] for item in
                      client.get("/api/v1/jobs", headers=hr_headers).json()["items"]}
            assert {f"遗留岗位A-{tag}", f"遗留岗位B-{tag}", f"遗留岗位C-{tag}"} <= titles
            catalog = client.get("/api/v1/job-catalog", headers=hr_headers).json()
            if catalog.get("enabled"):
                visible = {f["path"] for f in catalog["folders"]}
                assert {context["top"], context["s1"], context["s2"]} <= visible
    finally:
        _unbind_job(job_a, [context["s1"]])
        _unbind_job(job_b, [context["s2"]])
        _unbind_job(job_c, [])
        _cleanup_folders(context)


def test_ST_S03_05_clear_script_covers_user_folder_perm():
    snapshot = None
    perm_snapshot = None
    tag = uuid4().hex[:8]
    context = _setup_folders(tag)
    try:
        with TestClient(app) as client:
            admin = sign_in(client, ADMIN).json()
            headers = {"X-Session-Token": admin["token"]}
            user = _mk_user(client, headers, tag, folder_paths=[context["s1"]])
        with owner_engine.begin() as db:
            snapshot = db.execute(text(
                "SELECT department_id,user_id,granted_by FROM department_admin")).all()
            perm_snapshot = db.execute(text(
                "SELECT user_id,folder_path,granted_by FROM user_folder_perm")).all()
            assert perm_snapshot  # 前置：user_folder_perm 有数据
        script_content = Path("scripts/clear_department_grants.sql").read_text(encoding="utf-8")
        with owner_engine.begin() as db:
            db.execute(text(script_content))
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
        _cleanup_folders(context)
