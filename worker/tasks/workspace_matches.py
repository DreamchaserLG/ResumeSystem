"""后台计算简历管理页尚未缓存的岗位匹配分。"""
import logging
from secrets import token_hex

from fastapi import HTTPException
from redis.exceptions import RedisError

from app.core.auth import AuthContext
from app.core.cache import get_redis
from app.core.cards import warm_workspace_matches
from app.core.db import owner_engine, rls_session
from app.core.screening import UNLOCK
from app.core.workflow import fresh_departments
from worker.celery_app import celery_app

logger = logging.getLogger(__name__)
REFRESH_WINDOW_SECONDS = 180


def _release(lock, token):
    try:
        get_redis().eval(UNLOCK, 1, lock, token)
    except RedisError:
        logger.warning("暂时无法释放简历匹配刷新锁")


def queue_workspace_matches(auth):
    departments = sorted(set(auth.departments))
    lock = f"rs:workspace-score-refresh:{auth.role}:" + ",".join(map(str, departments))
    token = token_hex(16)
    try:
        if not get_redis().set(lock, token, nx=True, ex=REFRESH_WINDOW_SECONDS):
            return
    except RedisError:
        return
    try:
        refresh_workspace_matches.apply_async(
            args=[auth.user_id, auth.role, auth.perm_version, departments, lock, token],
            expires=REFRESH_WINDOW_SECONDS, retry=False,
        )
    except Exception as error:
        logger.warning("简历匹配刷新任务暂时无法加入队列，异常类型：%s", type(error).__name__)
        _release(lock, token)


@celery_app.task(name="worker.refresh_workspace_matches", ignore_result=True,
                 soft_time_limit=90, time_limit=100)
def refresh_workspace_matches(user_id, role, perm_version, expected_departments, lock, token):
    try:
        auth = AuthContext(user_id, "", "", role, perm_version, expected_departments)
        with owner_engine.begin() as connection:
            departments = fresh_departments(connection, auth)
        if sorted(set(departments)) != expected_departments:
            return
        with rls_session(departments=departments, user_id=user_id, repeatable_read=True) as session:
            warm_workspace_matches(session, departments)
    except HTTPException:
        return
    finally:
        _release(lock, token)
