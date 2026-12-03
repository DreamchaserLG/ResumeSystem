"""调剂后异步重算匹配度：单条预热与端点调度。"""
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.api import uploads
from app.core import cards
from app.core.db import owner_engine
from app.main import app
from test_v1_workflow import docx_bytes, login
from worker.tasks.parse import process_resume
from worker.tasks.workspace_matches import refresh_transfer_match


def test_UT_transfer_warm_match_skips_missing_row(monkeypatch):
    """申请已不在目标岗位（又被调剂/不存在）时不产出匹配分。"""
    session = MagicMock()
    session.execute.return_value.first.return_value = None
    monkeypatch.setattr(cards, "card_policy", lambda _s: (1, {("skill.name", "filter")}))
    monkeypatch.setattr(cards, "end_month", lambda: 2026 * 12 + 12)
    assert cards.warm_transfer_match(session, (1,), 7, 3) is False


def test_UT_transfer_warm_match_writes_cache(monkeypatch):
    """命中申请后按该（申请, 岗位）组合重算并写回缓存。"""
    saved = {}
    redis = MagicMock()
    redis.mget.side_effect = lambda keys: [saved.get(key) for key in keys]
    pipeline = redis.pipeline.return_value.__enter__.return_value
    pipeline.set.side_effect = lambda key, value, **_: saved.update({key: value})
    monkeypatch.setattr(cards, "get_redis", lambda: redis)
    monkeypatch.setattr(cards, "catalog_for", lambda _: {})
    monkeypatch.setattr(cards, "card_policy", lambda _s: (1, {("skill.name", "filter")}))
    monkeypatch.setattr(cards, "end_month", lambda: 2026 * 12 + 12)

    captured = {}

    def score_first(_session, _departments, job_id, *, workspace_ids, skill_catalog, scores_only):
        captured["job_id"] = job_id
        captured["app_ids"] = list(workspace_ids)
        return {"candidates": {app_id: {"version_id": 6, "score": {"total": 55}, "match_skills": []}
                               for app_id in workspace_ids}}

    monkeypatch.setattr(cards, "retrieval", MagicMock(side_effect=score_first))

    row = SimpleNamespace(id=9, job_id=2, version_id=6, job_revision="3", resume_revision="4")
    session = MagicMock()
    session.execute.return_value.first.return_value = row
    assert cards.warm_transfer_match(session, (1,), 9, 2) is True
    assert captured == {"job_id": 2, "app_ids": [9]}
    assert len(saved) == 1
    assert json.loads(next(iter(saved.values())))["score"]["total"] == 55


def test_ST_transfer_triggers_async_recompute(monkeypatch):
    """调剂成功后返回 match_recompute 标记并调度单条重算任务。"""
    monkeypatch.setattr(uploads, "schedule_parse", lambda version: process_resume.run(version))
    queued = []
    monkeypatch.setattr(refresh_transfer_match, "apply_async", lambda *, args, **_: queued.append(args))
    with TestClient(app) as client:
        hr = login(client, "hr.tech@company.internal", "hr123456")
        with owner_engine.begin() as cn:
            source = cn.execute(text(
                "INSERT INTO job(title,department_id,status) VALUES('调剂重算源岗位',1,'open') RETURNING id")).scalar_one()
            target = cn.execute(text(
                "INSERT INTO job(title,department_id,status) VALUES('调剂重算目标岗位',1,'open') RETURNING id")).scalar_one()
        assert client.put(f"/api/v1/hr/jobs/{source}", headers=hr, json={
            "title": "调剂重算源岗位", "department_id": 1, "rounds": []}).status_code == 200
        assert client.put(f"/api/v1/hr/jobs/{target}", headers=hr, json={
            "title": "调剂重算目标岗位", "department_id": 1, "rounds": []}).status_code == 200
        data = docx_bytes(["基本信息", "姓名：调剂重算", "工作经历", "公司： 示例科技有限公司", "使用 Go 开发"])
        upload = client.post(f"/api/v1/applications?job_id={source}", headers=hr, files={
            "file": ("transfer-match.docx", data,
                     "application/vnd.openxmlformats-officedocument.wordprocessingml.document")})
        assert upload.status_code == 202, upload.text
        application_id = upload.json()["application_id"]
        base = f"/api/v1/hr/applications/{application_id}"
        detail = client.get(base + "?include_evidence=false", headers=hr).json()
        moved = client.post(base + "/transfer", headers=hr, json={
            "job_id": target, "reason": "匹配度重算验证", "workflow_version": detail["workflow_version"]})
        assert moved.status_code == 200, moved.text
        assert moved.json()["match_recompute"] is True
        assert moved.json()["job_id"] == target
        # TestClient 同步执行 BackgroundTasks：任务以 (申请, 目标岗位) 入队。
        assert queued and queued[0][4] == application_id and queued[0][5] == target
        # 再调剂回源岗位同样触发。
        queued.clear()
        detail = client.get(base + "?include_evidence=false", headers=hr).json()
        back = client.post(base + "/transfer", headers=hr, json={
            "job_id": source, "reason": "回退验证", "workflow_version": detail["workflow_version"]})
        assert back.status_code == 200, back.text
        assert queued and queued[0][5] == source
