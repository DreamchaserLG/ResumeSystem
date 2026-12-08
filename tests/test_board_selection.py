"""验证看板按时间、状态、部门和岗位交叉筛选。"""
from contextlib import contextmanager
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.api import statistics
from app.core.auth import AuthContext, require_recruitment_access
from app.core.db import owner_engine
from app.core.ftp_structure import read_catalog_folders, recruiting_structure
from app.main import app


def test_board_selection_period_status_and_scope(monkeypatch):
    actor = [AuthContext(1, "", "", "super_admin", 1, [1, 2])]
    monkeypatch.setitem(app.dependency_overrides, require_recruitment_access, lambda: actor[0])
    with owner_engine.begin() as db:
        @contextmanager
        def read(**options):
            with db.begin_nested():
                db.execute(text("SET LOCAL ROLE rs_app"))
                db.execute(text("SELECT set_config('app.user_id','1',true),set_config('app.departments','1,2',true)"))
                yield db
                db.execute(text("RESET ROLE"))

        monkeypatch.setattr(statistics, "rls_session", read)

        def directory():
            db.execute(text("RESET ROLE"))
            try:
                return recruiting_structure(*read_catalog_folders(db))
            finally:
                db.execute(text("SET LOCAL ROLE rs_app"))

        monkeypatch.setattr("app.core.recruitment_board.refresh_recruiting_structure", directory)

        def attach_folder(department, job):
            root = f"测试看板目录-{uuid4().hex}"
            db.execute(text("""
                INSERT INTO ftp_catalog_folder(path,department_id,job_id)
                VALUES (:root,:department,NULL),(:root || '/岗位',:department,:job)
            """), {"root":root,"department":department,"job":job})
            return root

        def create_job(name, department, status):
            return db.execute(text("INSERT INTO job(title,department_id,status) VALUES (:title,:dept,:status) RETURNING id"),
                              {"title": name, "dept": department, "status": status}).scalar_one()

        main = create_job("看板筛选岗位", 1, "open")
        other = create_job("另一部门岗位", 2, "closed")
        attach_folder(1, main)
        attach_folder(2, other)
        extra_department = db.execute(text("INSERT INTO department(name) VALUES (:name) RETURNING id"),
                                      {"name":f"看板部门-{uuid4()}"}).scalar_one()
        temporary_job = create_job("临时目录岗位", extra_department, "paused")
        db.execute(text("UPDATE job SET hidden=true WHERE id=:job"), {"job":temporary_job})

        school = db.execute(text("INSERT INTO school(canonical_name) VALUES (:name) RETURNING id"),
                            {"name": f"测试院校-{uuid4()}"}).scalar_one()
        db.execute(text("""
            INSERT INTO school_tag(school_id,tag_code,list_version,source)
            SELECT :id,tag,'test','test'
            FROM unnest(ARRAY['is_985','is_211','is_double_first_class']) tag
        """), {"id": school})

        def applicant(dept, job, days, tracked=False):
            candidate = db.execute(text("INSERT INTO candidate DEFAULT VALUES RETURNING id")).scalar_one()
            sha = uuid4().hex
            document = db.execute(text("""
                INSERT INTO resume_document(candidate_id,object_key,mime_type,sha256)
                VALUES(:person,:key,'application/pdf',:key) RETURNING id
            """), {"person": candidate, "key": sha}).scalar_one()
            version = db.execute(text("""
                INSERT INTO resume_version(document_id,version_no,parser_version,status,published_at)
                VALUES (:doc,1,'test','published',now()) RETURNING id
            """), {"doc": document}).scalar_one()
            if tracked:
                db.execute(text("""
                    INSERT INTO resume_record(version_id,record_no,kind) VALUES (:version,1,'education')
                """), {"version": version})
                db.execute(text("""
                    INSERT INTO resume_education(version_id,record_no,school_raw,school_id,degree_level)
                    VALUES (:version,1,'测试院校',:school,'master')
                """), {"version": version, "school": school})
            for day in days:
                application = db.execute(text("""
                    INSERT INTO application(job_id,candidate_id,submitted_department_id,handling_department_id,
                                            submitted_version_id,active_version_id,submitted_at)
                    VALUES (:job,:person,:dept,:dept,:version,:version,CAST(:day AS timestamptz)) RETURNING id
                """), {"job": job, "person": candidate, "dept": dept, "version": version,
                        "day": day+"T09:00:00+08:00"}).scalar_one()
            if tracked:
                db.execute(text("""
                    INSERT INTO talent(candidate_id,active_version_id,source_application_id,status)
                    VALUES (:person,:version,:application,'interviewing')
                """), {"person": candidate, "version": version, "application": application})

        applicant(1, main, ["2024-03-12", "2024-03-13"], tracked=True)
        applicant(1, main, ["2024-03-01"])
        applicant(1, main, ["2024-01-20"])
        applicant(2, other, ["2024-03-12"])

        with TestClient(app) as client:
            path = "/api/v1/statistics/board"

            def select(period, **filters):
                response = client.get(path, params={"period": period, "anchor": "2024-03-12", **filters})
                assert response.status_code == 200, response.text
                return response.json()

            week = select("week", department_id=1, job_id=main)
            assert week["period"]["start"] == "2024-03-11"
            assert week["selection"]["people"] == week["profiles"]["covered"] == 1
            assert week["profiles"]["tier"] == {"is_985": 1}
            assert week["profiles"]["degree"] == [{"code": "master", "people": 1}]
            assert "schools" not in week["profiles"]
            assert week["selection"]["statuses"] == {"interviewing": 1}
            assert week["totals"]["applications"] == 2
            month = select("month", job_id=main, status="unassigned")
            assert month["scope"]["status"] == "unassigned" and month["selection"]["people"] == 1
            assert month["selection"]["jobs"][0]["id"] == main
            year = select("year", job_id=main)
            assert year["selection"]["people"] == 3
            assert year["profiles"]["tier"] == {"is_985": 1, "unknown": 2}
            assert select("week", job_id=other, job_status="open")["selection"]["people"] == 0
            assert select("week", job_id=other, job_status="closed")["selection"]["people"] == 1
            assert "demographics" not in week
            assert extra_department not in {item["id"] for item in week["options"]["departments"]}
            root = attach_folder(extra_department, temporary_job)
            with_hidden_job = select("week", department_id=extra_department)
            assert with_hidden_job["scope"]["department_id"] == extra_department
            assert temporary_job not in {item["id"] for item in with_hidden_job["options"]["jobs"]}
            db.execute(text("UPDATE job SET hidden=false WHERE id=:job"), {"job":temporary_job})
            added = select("week", department_id=extra_department)
            assert added["scope"]["department_id"] == extra_department
            assert extra_department in {item["id"] for item in added["options"]["departments"]}
            assert temporary_job in {item["id"] for item in added["options"]["jobs"]}
            db.execute(text("UPDATE ftp_catalog_folder SET present=false WHERE path IN (:path,:path || '/岗位')"), {"path":root})
            moved = select("week", department_id=extra_department)
            assert moved["scope"]["department_id"] is None
            assert "department_unavailable" in moved["scope"]["adjustments"]
            assert extra_department not in {item["id"] for item in moved["options"]["departments"]}
            db.execute(text("UPDATE job SET hidden=true WHERE id=:job"), {"job": main})
            hidden = select("week", department_id=1, job_id=main)
            assert "job_unavailable" in hidden["scope"]["adjustments"]
            assert main not in {item["id"] for item in hidden["selection"]["jobs"]}
            assert hidden["profiles"]["covered"] == hidden["selection"]["people"]
            actor[0] = AuthContext(2, "", "", "dept_hr", 1, [1])
            assert client.get(path).status_code == 403
        db.rollback()


def test_board_reads_the_live_database_session(monkeypatch):
    admin = AuthContext(1, "", "", "super_admin", 1, [1, 2])
    monkeypatch.setitem(app.dependency_overrides, require_recruitment_access, lambda: admin)
    with TestClient(app) as client:
        response = client.get("/api/v1/statistics/board", params={"period": "month"})
    assert response.status_code == 200, response.text
    assert response.json()["period"]["kind"] == "month"
    assert "selection" in response.json()


def test_explicit_gender_from_private_pdf_text():
    from types import SimpleNamespace

    from app.core.extraction import private_card_fields

    def span(raw, confidence=None):
        return SimpleNamespace(raw_text=raw, is_sensitive=True, ocr_confidence=confidence)

    document = SimpleNamespace(spans=[span("性别：女", 0.98)])
    assert private_card_fields(document, {"gender"}) == {"gender": "female"}
    assert private_card_fields(document, set()) == {}
    document.spans.append(span("Gender: male", 0.95))
    assert private_card_fields(document, {"gender"}) == {}
    document.spans = [span("性别：男", 0.5)]
    assert private_card_fields(document, {"gender"}) == {}
