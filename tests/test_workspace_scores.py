from types import SimpleNamespace
from unittest.mock import Mock

from app.core import workspace_scores


def score_input(app_id, stamp, version=1, *, job=10, unassigned=False):
    return SimpleNamespace(id=app_id, job_id=job, version_id=version, stamp=stamp,
                           unassigned=unassigned, policy_version=2)


def test_workspace_scores_refreshes_only_missing_or_changed_inputs(monkeypatch):
    rows = [score_input(1, "first"), score_input(2, "second"), score_input(1, "other", job=11, unassigned=True)]
    stored = {}
    lookups = Mock(side_effect=lambda *_args, **_kwargs: [
        row for row in rows if stored.get((row.id, row.job_id)) != row.stamp
    ])
    monkeypatch.setattr(workspace_scores, "score_inputs", lookups)

    def save(updates):
        stored.update({(row["application"], row["job"]): row["stamp"] for row in updates})
        return len(updates)

    monkeypatch.setattr(workspace_scores, "write_scores", save)
    retrieval = Mock(side_effect=lambda _session, _deps, job, *, workspace_ids, unassigned: {"candidates": {
        row.id: {"version_id": row.version_id, "score": None if row.id == 2 else {"total": 62.5},
                 "match_skills": [], "details": []}
        for row in rows if row.id in workspace_ids and row.job_id == job
    }})
    monkeypatch.setattr(workspace_scores, "retrieval", retrieval)

    assert workspace_scores.refresh_scores(None, [1]) == 3
    assert lookups.call_args.kwargs == {"include_unassigned": True, "pending_only": True}
    assert workspace_scores.refresh_scores(None, [1]) == 0
    rows[0] = score_input(1, "revised", 2)
    rows.append(score_input(4, "new"))
    assert workspace_scores.refresh_scores(None, [1]) == 2
    assert [call.kwargs["workspace_ids"] for call in retrieval.call_args_list] == [[1, 2], [1], [1, 4]]
    assert retrieval.call_args_list[1].kwargs["unassigned"] is True
    assert workspace_scores.refresh_scores(None, [1]) == 0


def test_stored_job_ranking_uses_current_scores_only_for_complete_pool(monkeypatch):
    rows = [score_input(1,"one"),score_input(2,"two")]
    rows[0].payload = {"source":"title","score":{"total":65},"eligible":True}
    rows[1].payload = {"source":"title","score":{"total":80},"eligible":True}
    monkeypatch.setattr(workspace_scores,"score_inputs",lambda *_args,**_kw: rows)
    monkeypatch.setattr(workspace_scores,"candidate_pool",lambda *_args: [
        {"id":1,"indexed":True},{"id":2,"indexed":True},
    ])
    assert workspace_scores.stored_job_ranking(Mock(),[1],10)["order"] == [2,1]
    rows[1].payload = None
    assert workspace_scores.stored_job_ranking(Mock(),[1],10) is None


def test_ST_S02_06_postgres_match_is_shared_by_cards_and_report_and_expires_after_jd_edit(monkeypatch):
    from fastapi.testclient import TestClient
    from sqlalchemy import text

    from app.api import hr as hr_api, uploads
    from app.core import cards as card_module
    from app.core.db import owner_engine, rls_session
    from app.core.job_candidate_snapshots import refresh_job_candidate_snapshots, snapshot_actor
    from app.core.vector_index import DEFINITION_VERSION, MODEL_VERSION, SLICE_VERSION
    from app.main import app
    from test_v1_workflow import docx_bytes, login
    from worker.tasks.parse import process_resume

    monkeypatch.setattr(uploads, "schedule_parse", lambda version: process_resume.run(version))
    monkeypatch.setattr(hr_api, "schedule_parse", lambda version: None)
    with TestClient(app) as client:
        hr = login(client, "hr.tech@company.internal", "hr123456")
        other = login(client, "hr.market@company.internal", "dev123456")
        # FTP 启用期间岗位经 SQL 直插创建（建岗门见 hr.py write_job）
        with owner_engine.begin() as connection:
            job_id = connection.execute(text(
                "INSERT INTO job(title,department_id,jd,status) VALUES('岗位持久化测试',1,'负责 Python 开发','open') RETURNING id"
            )).scalar_one()
        uploaded = client.post("/api/v1/applications", params={"job_id":job_id}, headers=hr, files={
            "file": ("saved-match.docx", docx_bytes([
                "基本信息", "姓名：林验收", "专业技能", "Python",
            ]), "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
        })
        assert uploaded.status_code == 202, uploaded.text
        app_id, version = (uploaded.json()[key] for key in ("application_id", "version_id"))
        params = {"job":job_id, "version":version, "model":MODEL_VERSION, "slice":SLICE_VERSION,
                  "definition":DEFINITION_VERSION}
        with owner_engine.begin() as connection:
            connection.execute(text("""
                INSERT INTO resume_retrieval_index(version_id,policy_version,slice_version,model_version,source_hash)
                SELECT :version,policy_version,:slice,:model,'fixture' FROM search_state
            """), params)
            connection.execute(text("""
                INSERT INTO job_retrieval_index(job_id,model_version,snapshot,rules,definition_version,source)
                SELECT id,:model,snapshot,'{}'::jsonb,:definition,'jd' FROM job_retrieval_input WHERE id=:job
            """), params)
            connection.execute(text("""
                INSERT INTO job_requirement(job_id,model_version,requirement_no,kind,original_text,mandatory,weight,evidence_kinds,terms)
                VALUES (:job,:model,1,'skill','Python',true,1,ARRAY[]::text[],ARRAY['python'])
            """), params)
        with rls_session([1], repeatable_read=True) as session:
            workspace_scores.refresh_scores(session, [1])
        with rls_session([1], repeatable_read=True) as session:
            assert workspace_scores.refresh_scores(session, [1]) == 0
            saved = workspace_scores.stored_match(session, [1], job_id, app_id)
            assert saved["match_skills"] == [{"name":"Python", "matched":True}]
        with rls_session([2], repeatable_read=True) as session:
            assert workspace_scores.stored_match(session, [2], job_id, app_id) is None

        def no_recompute(*args, **kwargs):
            raise AssertionError("A stored score must be reused")

        candidate_url = f"/api/v1/jobs/{job_id}/candidates"
        summary_url = candidate_url + "?view=summary"
        report_url = f"{candidate_url}/{app_id}/evidence"
        talent_search = "/api/v1/talent/search"
        with monkeypatch.context() as isolated:
            isolated.setattr(workspace_scores, "retrieval", no_recompute)
            cards = client.post("/api/v1/hr/resume-cards/search", headers=hr, json={"semantic_query":"林验", "sort":"relevance", "job_id":job_id})
            assert cards.status_code == 200, cards.text
            assert [row["id"] for row in cards.json()["items"]] == [app_id]
            assert cards.json()["items"][0]["match_score"] == saved["score"]
            assert workspace_scores.refresh_rank_cache() > 0
            assert f'"application_id":{app_id},' in workspace_scores.cached_rank_values()
            workspace_search = "/api/v1/hr/resume-cards/search?workspace_view=true"
            search_body = {"semantic_query":"林验", "sort":"relevance", "job_id":job_id}
            cached = client.post(workspace_search, headers=hr, json=search_body).json()
            assert [row["id"] for row in cached["items"]] == [app_id]
            assert cached["items"][0]["match_score"] == saved["score"]
            assert client.post(workspace_search, headers=other, json=search_body).json()["items"] == []
            with monkeypatch.context() as no_cache:
                no_cache.setattr(card_module,"cached_rank_values",lambda: "[]")
                fallback = client.post(workspace_search, headers=hr, json=search_body).json()
            assert fallback == cached
            candidates = client.get(candidate_url, headers=hr).json()
            assert candidates["items"][0]["match_score"] == saved["score"]
            pending_card = client.get(summary_url, headers=hr).json()["items"][0]
            assert pending_card["id"] == app_id and pending_card["snapshot_pending"]
            assert pending_card["match_score"] == saved["score"]
            actor = snapshot_actor()
            with rls_session(actor.departments, user_id=actor.user_id, repeatable_read=True) as session:
                assert refresh_job_candidate_snapshots(session, actor) > 0
            with rls_session(actor.departments, user_id=actor.user_id, repeatable_read=True) as session:
                assert refresh_job_candidate_snapshots(session, actor) == 0
            projected = client.get(summary_url, headers=hr).json()["items"][0]
            assert projected["name"] == candidates["items"][0]["name"]
            assert projected["match_score"] == saved["score"] and not projected["snapshot_pending"]
            assert client.get(summary_url, headers=other).status_code == 404
            report = client.get(report_url, headers=hr)
            assert report.status_code == 200, report.text
            assert report.json()["score"] == saved["score"] and report.json()["requirements"] == saved["details"]
            assert client.get(report_url, headers=other).status_code == 404
            before = client.post(talent_search, headers=hr, json={"job_id":job_id})
            assert before.status_code == 200, before.text
            assert before.json()["items"] == []

            added = client.post("/api/v1/talent", headers=hr, json={"application_id":app_id})
            assert added.status_code == 201 and not added.json()["duplicate"]
            talent_id = added.json()["id"]
            duplicate = client.post("/api/v1/talent", headers=hr, json={"application_id":app_id})
            assert duplicate.json() == {"id":talent_id, "duplicate":True}
            members = client.post(talent_search, headers=hr, json={"ability_query":"Python", "job_id":job_id})
            assert members.status_code == 200, members.text
            assert members.json()["counts"] == {"uncontacted":1}
            assert members.json()["items"][0]["match_score"] == saved["score"]
            assert members.json()["items"][0]["talent_id"] == talent_id
            # hired 状态视图已收敛为超管专属（talent.py）：HR 访问得 403，超管视角为空列表
            empty = client.post(talent_search+"?status=hired", headers=hr, json={"job_id":job_id})
            assert empty.status_code == 403
            admin = login(client, "admin@company.internal", "admin123")
            admin_empty = client.post(talent_search+"?status=hired", headers=admin, json={"job_id":job_id})
            assert admin_empty.status_code == 200 and admin_empty.json()["items"] == []
            assert client.post(talent_search, headers=other, json={"job_id":job_id}).json()["items"] == []
            workspace_url = f"/api/v1/talent/{talent_id}/workspace"
            assert client.get(workspace_url, headers=other).status_code == 404
            note = client.post(f"/api/v1/talent/{talent_id}/followups", headers=hr,
                               json={"content":"已联系", "status":"interviewing"})
            assert note.status_code == 201
            current = client.get(workspace_url, headers=hr).json()
            assert current["version_id"] == version and current["followups"]["items"][0]["body"] == "已联系"

        reparse = client.post(f"/api/v1/hr/applications/{app_id}/reparse", headers=hr)
        assert reparse.status_code == 202, reparse.text
        params["version"] = reparse.json()["version_id"]
        waiting = client.post(talent_search, headers=hr, json={"job_id":job_id, "parse_status":"parsing"}).json()["items"][0]
        assert waiting["parse_status"] == "parsing" and waiting["version_id"] == version
        assert waiting["match_score"] == saved["score"]
        process_resume.run(params["version"])
        assert client.get(report_url, headers=hr).json()["score"] is None
        pending_card = client.get(summary_url, headers=hr).json()["items"][0]
        assert pending_card["version_id"] == params["version"] and pending_card["snapshot_pending"]
        assert pending_card["match_pending"] and pending_card.get("match_score") is None
        with owner_engine.begin() as connection:
            assert "python" in connection.execute(text("""
                SELECT body FROM resume_ability_input WHERE version_id=:version
            """), params).scalar_one()
            connection.execute(text("""
                INSERT INTO resume_retrieval_index(version_id,policy_version,slice_version,model_version,source_hash)
                SELECT :version,policy_version,:slice,:model,'reparsed' FROM search_state
            """), params)
        with rls_session([1], repeatable_read=True) as session:
            assert workspace_scores.refresh_scores(session, [1]) == 1
        updated = client.get(report_url, headers=hr).json()
        assert updated["score"] == saved["score"] and updated["version_id"] == params["version"]
        updated_talent = client.post(talent_search+"?status=interviewing", headers=hr, json={"job_id":job_id}).json()["items"][0]
        assert updated_talent["talent_id"] == talent_id
        assert updated_talent["version_id"] == params["version"] and updated_talent["match_score"] == saved["score"]
        assert client.get(workspace_url, headers=hr).json()["version_id"] == params["version"]

        with owner_engine.begin() as connection:
            connection.execute(text("UPDATE job SET jd='岗位职责已更改' WHERE id=:job"), params)
        stale = client.post(workspace_search, headers=hr, json=search_body).json()["items"][0]
        assert stale.get("match_score") is None
        pending = client.get(f"/api/v1/jobs/{job_id}/candidates", headers=hr).json()
        # 分数失效后：序列化省略 match_score 键（None 不落响应）；过期语义由下方 evidence 报告 score=None 权威钉住
        assert pending["items"][0].get("match_score") is None
        assert client.get(report_url, headers=hr).json()["score"] is None
