"""认证路由：登录 / 登出 / 当前会话。

登录即权限验证：邮箱 + 密码 → PBKDF2 校验 → 角色与部门集合由授权表算出（02 §1）。
失败（密码错误/账号禁用）写 auth_fail 审计并统一返回 401，不区分具体原因（防枚举）。
"""
from hashlib import sha256

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from redis.exceptions import RedisError
from sqlalchemy import text

from app.core.audit import write_audit
from app.core.auth import (
    AuthContext,
    create_session,
    delete_session,
    require_auth,
)
from app.core.db import SessionLocal, owner_engine
from app.core.cache import get_redis
from app.core.security import verify_password

router = APIRouter(prefix="/auth", tags=["auth"])
LOGIN_WINDOW = 60
LOGIN_ATTEMPTS = 5
COUNT_LOGIN = """
local attempts = redis.call('INCR', KEYS[1])
if attempts == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end
return {attempts, redis.call('TTL', KEYS[1])}
"""


class LoginIn(BaseModel):
    email: str
    password: str
    replace_login: str | None = Field(default=None,pattern=r"^[0-9a-f]{32}$")


class SessionOut(BaseModel):
    user_id: int
    display_name: str
    email: str
    role: str
    departments: list[int]
    display_departments: list[str]


@router.post("/login")
def login(body: LoginIn):
    email = body.email.strip().lower()
    key = "rs:login:attempts:" + sha256(email.encode()).hexdigest()
    try:
        cache = get_redis()
        attempts, ttl = cache.eval(COUNT_LOGIN, 1, key, LOGIN_WINDOW)
    except RedisError:
        raise HTTPException(503, "登录服务暂不可用，请稍后重试") from None
    if attempts > LOGIN_ATTEMPTS:
        raise HTTPException(429, "登录尝试过多，请稍后重试", headers={"Retry-After": str(max(ttl, 1))})
    s = SessionLocal()
    try:
        row = s.execute(
            text(
                "SELECT id, display_name, email, password_hash, status, perm_version"
                " FROM app_user WHERE email = :e"
            ),
            {"e": email},
        ).fetchone()
    finally:
        s.close()

    if row is None or row.status != "active" or not verify_password(
        body.password, row.password_hash
    ):
        write_audit(
            actor_id=row.id if row else None,
            action="auth_fail",
            target_type="user",
            target_id=body.email[:64],
            result="denied",
        )
        raise HTTPException(status_code=401, detail="邮箱或密码错误")

    try:
        cache.delete(key)
    except RedisError:
        pass
    # 超管可按字段策略预览简历及证据。下载原件使用独立的授权流程。
    role = "super_admin" if _is_super_admin(row.id) else "dept_hr"
    departments = _departments_of(row.id)
    if role == "dept_hr" and not departments:
        write_audit(row.id, "auth_fail", "user", row.email, "no_scope")
        raise HTTPException(status_code=403, detail="账号尚未授权任何部门，请联系管理员")

    user = {
        "id": row.id,
        "email": row.email,
        "display_name": row.display_name,
        "role": role,
        "departments": departments,
        "folder_prefixes": _folder_prefixes_of(row.id) if role == "dept_hr" else [],
        "perm_version": int(row.perm_version),
    }
    token, payload, conflict = create_session(user, body.replace_login)
    if conflict:
        raise HTTPException(409, detail={"code":"login_conflict","message":"登录未完成，请重试。",
                                         "replace_login":conflict})
    write_audit(row.id, "login", "user", row.email, detail={"role":role,"takeover":bool(body.replace_login)})

    return {
        "token": token,
        "session": {
            "user_id": payload["user_id"],
            "display_name": payload["display_name"],
            "email": payload["email"],
            "role": payload["role"],
            "departments": payload["departments"],
            "display_departments": _department_names(departments),
        },
    }


@router.post("/logout")
def logout(request: Request, auth: AuthContext = Depends(require_auth)):
    token = request.headers.get("X-Session-Token", "")
    delete_session(token)
    write_audit(auth.user_id, "logout", "user", auth.email)
    return {"ok": True}


@router.get("/me")
def me(auth: AuthContext = Depends(require_auth)):
    return {
        "user_id": auth.user_id,
        "display_name": auth.display_name,
        "email": auth.email,
        "role": auth.role,
        "departments": auth.departments,
        "display_departments": _department_names(auth.departments),
    }


def _is_super_admin(user_id: int) -> bool:
    s = SessionLocal()
    try:
        return (
            s.execute(
                text("SELECT 1 FROM system_admin WHERE user_id = :i"), {"i": user_id}
            ).fetchone()
            is not None
        )
    finally:
        s.close()


def _departments_of(user_id: int) -> list[int]:
    s = SessionLocal()
    try:
        rows = s.execute(
            text("SELECT department_id FROM department_admin WHERE user_id = :i"),
            {"i": user_id},
        ).fetchall()
        return [int(r[0]) for r in rows]
    finally:
        s.close()


def _folder_prefixes_of(user_id: int) -> list[str]:
    """user_folder_perm 授权路径（'*'=全公司）；遗留部门授权无路径行返回空。

    经 owner 通道读：该表对 rs_app 是自读 RLS（未设 app.user_id 时不可见），
    登录构建会话属鉴权面操作，与 admin.py:416 的设计注释一致。
    """
    with owner_engine.connect() as s:
        return [
            str(r[0])
            for r in s.execute(
                text("SELECT folder_path FROM user_folder_perm WHERE user_id = :i ORDER BY folder_path"),
                {"i": user_id},
            ).fetchall()
        ]


def _department_names(ids: list[int]) -> list[str]:
    if not ids:
        return []
    s = SessionLocal()
    try:
        rows = s.execute(
            text("SELECT name FROM department WHERE id = ANY(:ids)"),
            {"ids": ids},
        ).fetchall()
        return [r[0] for r in rows]
    finally:
        s.close()
