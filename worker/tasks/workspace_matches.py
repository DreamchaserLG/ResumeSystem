"""后台计算简历管理页尚未缓存的岗位匹配分。"""
import logging
from secrets import token_hex

from fastapi import HTTPException
from redis.exceptions import RedisError

from app.core.auth import AuthContext
from app.core.cache import get_redis
from app.core.cards import warm_transfer_match, warm_workspace_matches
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


def queue_transfer_match(auth, application_id, job_id):
    """调剂成功后调度单条匹配重算：只需预热该（申请, 目标岗位）组合。"""
    try:
        refresh_transfer_match.apply_async(
            args=[auth.user_id, auth.role, auth.perm_version, sorted(set(auth.departments)),
                  application_id, job_id],
            expires=120, retry=False,
        )
    except Exception as error:
        logger.warning("调剂匹配重算任务暂时无法加入队列，异常类型：%s", type(error).__name__)


@celery_app.task(name="worker.refresh_transfer_match", ignore_result=True,
                 soft_time_limit=60, time_limit=70)
def refresh_transfer_match(user_id, role, perm_version, expected_departments, application_id, job_id):
    try:
        auth = AuthContext(user_id, "", "", role, perm_version, expected_departments)
        with owner_engine.begin() as connection:
            departments = fresh_departments(connection, auth)
        with rls_session(departments=departments, user_id=user_id, repeatable_read=True) as session:
            warm_transfer_match(session, departments, application_id, job_id)
    except HTTPException:
        return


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
