"""数据库访问：SQLAlchemy engine + 请求级会话。

RLS 约定（02 §2.2）：业务查询在一个显式事务内，先 set_config('app.*', ..., true)
再执行查询；本文件提供 with_rls_session(ctx) 帮助函数，ctx 为授权上下文。
"""
from collections.abc import Iterator
from contextlib import contextmanager
import re
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings


def build_engine(url: str | None = None):
    s = url or get_settings().app_database_url
    # psycopg3 驱动；禁用自动预编译语句（prepare_threshold=None）：
    # 批量解析下 worker 子进程按 --max-memory-per-child 周期性重启，
    # 重启后连接上服务端已存在的预编译语句名（_pg3_*）与新客户端
    # 缓存错乱，触发 DuplicatePreparedStatement 持续失败，禁用根治。
    return create_engine(
        s.replace("postgresql://", "postgresql+psycopg://"),
        pool_pre_ping=True,
        hide_parameters=True,
        connect_args={"prepare_threshold": None},
    )


engine = build_engine()  # rs_app：非 owner 角色，RLS 生效
owner_engine = build_engine(get_settings().database_url)  # 迁移/种子专用
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


@contextmanager
def prefilter_snapshot(session):
    """让受限范围的预筛选与权限查询读取同一数据库快照。"""
    snapshot = session.execute(text("SELECT pg_export_snapshot()")).scalar_one()
    if not re.fullmatch(r"[0-9A-Fa-f]+-[0-9A-Fa-f]+-[0-9]+", snapshot):
        raise ValueError("无效的 PostgreSQL 快照编号")
    with owner_engine.connect() as connection:
        connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        connection.exec_driver_sql(f"SET TRANSACTION SNAPSHOT '{snapshot}'")
        yield connection


def authorized_version_ids(session, scoped_sql, params):
    return session.execute(text(f"""
        WITH active AS MATERIALIZED (
            SELECT visible.id,visible.version_id FROM ({scoped_sql}) visible
            WHERE visible.version_id IS NOT NULL
        ), authorized AS MATERIALIZED (
            SELECT DISTINCT a.version_id FROM active a JOIN application_version_history h
              ON h.application_id=a.id AND h.version_id=a.version_id
        ), remaining AS MATERIALIZED (
            SELECT DISTINCT a.version_id FROM active a
            WHERE NOT EXISTS (SELECT 1 FROM authorized v WHERE v.version_id=a.version_id)
        )
        SELECT version_id FROM authorized
        UNION ALL
        SELECT version_id FROM remaining WHERE app_can_read_resume_version(version_id)
    """), params).scalars().all()


@contextmanager
def rls_session(
    departments: list[int] | None = None,
    client_id: int | None = None,
    application_ids: list[int] | None = None,
    user_id: int | None = None,
    repeatable_read: bool = False,
) -> Iterator[Session]:
    """开启一个带 RLS 上下文的事务会话。

    ctx 键映射 02 §2.2 的会话变量；一律事务级 set_config，提交/回滚后自动清除。
    """
    s = SessionLocal()
    try:
        trans = s.begin()
        if repeatable_read:
            s.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        set_map: dict[str, str] = {}
        if departments:
            set_map["app.departments"] = ",".join(str(d) for d in departments)
        if client_id is not None:
            set_map["app.client_id"] = str(client_id)
        if application_ids:
            set_map["app.application_ids"] = ",".join(str(a) for a in application_ids)
        if user_id is not None:
            set_map["app.user_id"] = str(user_id)
        for key, val in set_map.items():
            s.execute(text("SELECT set_config(:k, :v, true)"), {"k": key, "v": val})
        yield s
        trans.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def ping_db() -> bool:
    try:
        with engine.connect() as cn:
            cn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def ping_db_detailed() -> dict[str, Any]:
    """健康检查详情：数据库版本、迁移状态。"""
    try:
        with engine.connect() as cn:
            version = cn.execute(text("SELECT version()")).scalar_one()
            applied = cn.execute(
                text("SELECT count(*) FROM schema_migrations")
            ).scalar_one()
            return {"ok": True, "pg": version.split(",")[0], "migrations": applied}
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}
