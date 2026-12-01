"""Exercise administrator account lifecycle against real sessions and persistence."""
import base64
from io import BytesIO
from uuid import uuid4

from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import text

from app.core.db import owner_engine
from app.main import app
from conftest import sign_in


def test_admin_can_disable_enable_and_remove_accounts():
    login = "/api/v1/auth/login"
    me = "/api/v1/auth/me"
    directory = "/api/v1/admin/organization"
    with TestClient(app) as client:
        admin = sign_in(client,{"email":"admin@company.internal","password":"admin123"})
        admin.raise_for_status()
        admin_id = admin.json()["session"]["user_id"]
        headers = {"X-Session-Token":admin.json()["token"]}
        body = {"email":f"lifecycle-{uuid4().hex[:10]}@company.internal","password":"verify-1234!",
                "display_name":"账号生命周期验证","department_id":1}
        created = client.post("/api/v1/admin/users",json=body,headers=headers)
        created.raise_for_status()
        user_id = created.json()["user_id"]
        path = f"/api/v1/admin/users/{user_id}"
        credentials = {key:body[key] for key in ("email","password")}
        hr = sign_in(client,credentials)
        hr.raise_for_status()
        old_token = {"X-Session-Token":hr.json()["token"]}
        assert client.put(path+"/status",json={"status":"disabled"},headers=old_token).status_code==403
        assert client.delete(path,headers=old_token).status_code==403
        assert client.delete(f"/api/v1/admin/users/{admin_id}",headers=headers).status_code==409
        assert client.put(f"/api/v1/admin/users/{admin_id}/status",json={"status":"disabled"},headers=headers).status_code==409
        assert client.put(path+"/status",json={"status":"disabled"},headers=headers).json()["status"]=="disabled"
        assert client.post(login,json=credentials).status_code==401
        listing = client.get(directory,headers=headers).json()["users"]
        assert next(row for row in listing if row["id"]==user_id)["status"]=="disabled"
        assert client.put(path+"/status",json={"status":"active"},headers=headers).json()["status"]=="active"
        assert client.get(me,headers=old_token).status_code==401
        active = sign_in(client,credentials)
        active.raise_for_status()
        active_token = {"X-Session-Token":active.json()["token"]}
        profile = client.post("/api/v1/auth/profile",headers=active_token,data={"display_name":body["display_name"],"office":"暂存资料"})
        profile.raise_for_status()
        assert client.delete(path,headers=headers).json()["ok"]
        assert client.get(me,headers=active_token).status_code==401
        assert client.post(login,json=credentials).status_code==401
        assert client.put(path+"/status",json={"status":"active"},headers=headers).status_code==404
        assert client.post("/api/v1/admin/grant-dept-hr",json={"user_id":user_id,"department_id":1},headers=headers).status_code==404
        assert user_id not in {item["id"] for item in client.get(directory,headers=headers).json()["users"]}
        with owner_engine.connect() as db:
            params={"id":user_id}
            saved=db.execute(text("SELECT status,password_hash FROM app_user WHERE id=:id"),params).one()
            assert tuple(saved)==("deleted","")
            assert not db.execute(text("SELECT 1 FROM user_profile WHERE user_id=:id"),params).first()
            assert not db.execute(text("SELECT 1 FROM department_admin WHERE user_id=:id"),params).first()
            assert db.execute(text("SELECT 1 FROM audit_log WHERE actor_id=:id AND action='login'"),params).first()
            assert db.execute(text("SELECT 1 FROM audit_log WHERE action='user_delete' AND target_id=:target"),
                              {"target":str(user_id)}).first()
        invited=client.post("/api/v1/admin/users",json=body,headers=headers)
        invited.raise_for_status()
        assert invited.json()["user_id"]!=user_id
        client.delete(f"/api/v1/admin/users/{invited.json()['user_id']}",headers=headers).raise_for_status()


def test_admin_creates_account_with_contact_and_avatar():
    image=BytesIO()
    Image.new("RGB",(32,32),(19,142,126)).save(image,format="PNG")
    with TestClient(app) as client:
        admin=sign_in(client,{"email":"admin@company.internal","password":"admin123"})
        admin.raise_for_status()
        headers={"X-Session-Token":admin.json()["token"]}
        body={"email":f"profile-{uuid4().hex[:10]}@company.internal","password":"verify-1234!",
              "display_name":"新建账号资料验证","department_id":1,"phone":"+86 138 0000 0000",
              "office":"南京总部","avatar_base64":base64.b64encode(image.getvalue()).decode()}
        response=client.post("/api/v1/admin/users",json=body,headers=headers)
        response.raise_for_status()
        user_id=response.json()["user_id"]
        try:
            directory=client.get("/api/v1/admin/organization",headers=headers).json()["users"]
            assert next(row for row in directory if row["id"]==user_id)["has_avatar"] is True
            avatar=client.get(f"/api/v1/admin/users/{user_id}/avatar",headers=headers)
            assert avatar.status_code==200
            assert avatar.headers["content-type"]=="image/webp"
            hr=sign_in(client,{"email":body["email"],"password":body["password"]})
            hr.raise_for_status()
            profile=client.get("/api/v1/auth/profile",headers={"X-Session-Token":hr.json()["token"]})
            profile.raise_for_status()
            assert profile.json()["phone"]==body["phone"]
            assert profile.json()["office"]==body["office"]
        finally:
            client.delete(f"/api/v1/admin/users/{user_id}",headers=headers).raise_for_status()


def test_super_administrator_cannot_manage_another_super_administrator():
    with TestClient(app) as client:
        admin = sign_in(client,{"email":"admin@company.internal","password":"admin123"}).json()
        headers = {"X-Session-Token":admin["token"]}
        email = f"super-{uuid4().hex}@company.internal"
        with owner_engine.begin() as db:
            other = db.execute(text("""
                INSERT INTO app_user(email,display_name) VALUES(:email,'超级管理员验证') RETURNING id
            """), {"email":email}).scalar_one()
            db.execute(text("INSERT INTO system_admin(user_id) VALUES(:id)"), {"id":other})
        try:
            path = f"/api/v1/admin/users/{other}"
            assert client.put(path+"/status",headers=headers,json={"status":"disabled"}).status_code == 403
            assert client.delete(path,headers=headers).status_code == 403
            for action in ("grant","revoke"):
                assert client.post(f"/api/v1/admin/{action}-dept-hr",headers=headers,
                                   json={"user_id":other,"department_id":1}).status_code == 403
        finally:
            with owner_engine.begin() as db:
                db.execute(text("DELETE FROM app_user WHERE id=:id"), {"id":other})
