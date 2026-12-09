from datetime import datetime,timedelta
from pathlib import Path

import pytest
from sqlalchemy import text

from app.core.config import get_settings
from app.core.db import owner_engine
from app.core.moka_direct_fields import needs_original, snapshot, stable_url
from app.core.moka_direct_publish import SHANGHAI, identity, publish_snapshot
from app.core.moka_name import apply_verified_fields
from app.core.workflow import corrected_version, new_version, replay_reviews
from scripts.sync_moka134 import original_fallback, ready_probe


def source_item(sid="990000901",job="QA-job-one"):
    return {"resume_id":sid,"name":"测试候选","moka_resume_id":sid,"moka_job_id":job,"file_name":"source.pdf",
            "file_url":"http://10.162.0.134/profile/moka/qa/source.pdf","expected_salary_min":10000,
            "expected_salary_max":15000,"work_years":2,"phone":"13800000011","email":"moka-test@example.invalid",
            "update_time":datetime(2026,12,9,9,1),
            "raw_data":{"jobInfo":{"title":"财务专员"},"basicInfo":{
                "candidateId":"qa-moka-person-one","applicationId":"qa-"+sid,"gender":"女",
                "birthDate":"1998-12-01","label":["示例标签"],"skill":"Excel；中文业务分析",
                "experienceInfo":[{"company":"测试企业","title":"财务助理","startDate":"2021-01",
                    "summary":"完成财务核对。\n输出部门报表。","department":"测试部门","leader":"负责人","underlingNumber":2,
                    "reasonForLeaving":"异地迁居"}],
                "projectInfo":[{"projectName":"信息核验","projectDescription":"校验数据来源并记录差异。","title":"项目成员"}],
                "educationInfo":[{"school":"测试大学","academicDegree":"本科","speciality":"会计"}],
            }}}


def test_UT_S04_101_ready_requires_quiet_batch():
    now=datetime(2026,12,9,9,7,tzinfo=SHANGHAI)
    batch={"sync_batch_no":"test", "n":102, "pending":0,"changed":now-timedelta(minutes=6)}
    assert ready_probe([batch],now,300)
    assert not ready_probe([],now,300)
    assert ready_probe([{**batch,"pending":1}],now,300)
    assert not ready_probe([{**batch,"changed":now-timedelta(minutes=1)}],now,300)


def test_UT_S04_102_authoritative_mapping():
    profile=snapshot(source_item())
    assert profile["records"][0][1]["description"]=="完成财务核对。\n输出部门报表。"
    assert profile["records"][0][1]["direct_report_count"]==2
    assert profile["records"][1][1]["degree_level"]=="bachelor"
    assert profile["records"][2][1]["project_name"]=="信息核验"
    assert profile["salary_min"]==10000 and profile["gender"]=="female"
    assert snapshot({**source_item(),"raw_data":{"basicInfo":{"aimSalary":"150000元/年"}}})["salary_period"]=="year"
    with pytest.raises(ValueError):
        stable_url("https://example.invalid/profile/moka/not-a-source.pdf")


def test_UT_S04_104_original_fallback_requires_no_structured_body():
    import pymupdf

    assert not needs_original(snapshot(source_item()))
    assert not needs_original(snapshot({"raw_data":{"basicInfo":{"skill":"Excel"}}}))
    assert needs_original(snapshot({"raw_data":{"basicInfo":{"name":"测试候选人"}}}))
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((70,80),"Project experience and candidate original document")
        parsed = original_fallback(document.tobytes(),".pdf")
    assert any(span.extraction_method=="pdf_text" and "Project experience" in span.raw_text
               for span in parsed.spans if span.raw_text)


class LocalFtp:
    def __init__(self):
        self.stored={}

    def upload(self, folder, name, data):
        self.stored[folder+"/"+name]=data

    def modified(self, path):
        return "20261209090000"

    def fingerprint(self,path,entry):
        return len(self.stored[path]),self.modified(path)

    def read(self,path,size,modified):
        return self.stored[path]


@pytest.fixture
def legacy_source(tmp_path,monkeypatch):
    settings=get_settings()
    if settings.app_env!="test" or owner_engine.url.database!="moka134_direct_test":
        pytest.skip("仅限独立的 134 迁移测试库")
    monkeypatch.setattr(settings,"storage_root",str(tmp_path))
    with owner_engine.connect() as cn:
        tx=cn.begin()
        try:
            candidate=cn.execute(text("INSERT INTO candidate DEFAULT VALUES RETURNING id")).scalar_one()
            doc=cn.execute(text("""
                INSERT INTO resume_document(candidate_id,object_key,mime_type,sha256)
                VALUES(:candidate,'qa-source-fixture','application/pdf',repeat('a',64)) RETURNING id
            """),{"candidate":candidate}).scalar_one()
            version=cn.execute(text("""
                INSERT INTO resume_version(document_id,version_no,parser_version,status,published_at)
                VALUES(:doc,1,'qa','published',now()) RETURNING id
            """),{"doc":doc}).scalar_one()
            ids={"v":version,"doc":doc,"candidate":candidate}
            cn.execute(text("INSERT INTO resume_record(version_id,record_no,kind) VALUES(:v,1,'profile'),(:v,2,'education')"),ids)
            cn.execute(text("INSERT INTO resume_profile(version_id,record_no,name) VALUES(:v,1,'原件姓名')"),ids)
            cn.execute(text("""
                INSERT INTO resume_education(version_id,record_no,school_raw,major)
                VALUES(:v,2,'示例大学','原件专业')
            """),ids)
            cn.execute(text("""
                INSERT INTO moka_verified_fields(document_id,sha256,source_resume_id,fields)
                VALUES(:doc,repeat('a',64),'990001111',
                    '{"name":"来源姓名","education":[{"school":"示例大学"}]}')
            """),ids)
            yield cn,ids
        finally:
            tx.rollback()


def test_UT_S04_12_verified_file_uses_source_name(legacy_source):
    cn,ids=legacy_source
    apply_verified_fields(cn,ids["v"])
    row=cn.execute(text("""
        SELECT p.name,r.moka_source_id,r.moka_source_fields
        FROM resume_profile p JOIN resume_record r USING(version_id,record_no) WHERE p.version_id=:v
    """),ids).one()
    assert tuple(row)==("来源姓名","990001111",["profile.name"])


def test_UT_S04_13_digest_mismatch_keeps_original(legacy_source):
    cn,ids=legacy_source
    cn.execute(text("UPDATE moka_verified_fields SET sha256=repeat('b',64) WHERE document_id=:doc"),ids)
    apply_verified_fields(cn,ids["v"])
    assert cn.execute(text("SELECT name FROM resume_profile WHERE version_id=:v"),ids).scalar_one()=="原件姓名"


def test_UT_S04_14_legacy_missing_major_keeps_original(legacy_source):
    cn,ids=legacy_source
    apply_verified_fields(cn,ids["v"])
    assert tuple(cn.execute(text("""
        SELECT school_raw,major FROM resume_education WHERE version_id=:v
    """),ids).one())==("示例大学","原件专业")


def legacy_application(cn,ids):
    return cn.execute(text("""
        INSERT INTO application(job_id,candidate_id,submitted_department_id,handling_department_id,
                                submitted_version_id,active_version_id,status)
        SELECT id,:candidate,department_id,department_id,:v,:v,'active' FROM job WHERE id=1
        RETURNING id,pending_version_id,active_version_id
    """),ids).mappings().one()


def test_ST_S04_04_manual_name_legacy_replay_is_idempotent(legacy_source):
    from app.api.hr import Correction

    cn,ids=legacy_source
    application=legacy_application(cn,ids)
    correction=Correction(version_id=ids["v"],record_no=1,field_key="profile.name",
                          value="管理员姓名",action="correct",reason="人工验收")
    corrected_version(cn,application,correction)
    version=new_version(cn,ids["v"],"parsed")
    params={"v":version,"a":application["id"]}
    cn.execute(text("UPDATE application SET pending_version_id=:v WHERE id=:a"),params)
    apply_verified_fields(cn,version)
    for _ in range(2):
        replay_reviews(cn,version)
        assert cn.execute(text("SELECT name FROM resume_profile WHERE version_id=:v"),params).scalar_one()=="管理员姓名"


def test_ST_S04_05_moka_fields_respect_department_scope(legacy_source):
    cn,ids=legacy_source
    legacy_application(cn,ids)
    apply_verified_fields(cn,ids["v"])
    department=cn.execute(text("SELECT department_id FROM job WHERE id=1")).scalar_one()
    cn.execute(text("SET LOCAL ROLE rs_app"))
    cn.execute(text("SELECT set_config('app.departments','0',true)"))
    assert cn.execute(text("SELECT name FROM resume_profile WHERE version_id=:v"),ids).scalar_one_or_none() is None
    cn.execute(text("SELECT set_config('app.departments',:dept,true)"),{"dept":str(department)})
    assert cn.execute(text("SELECT name FROM resume_profile WHERE version_id=:v"),ids).scalar_one()=="来源姓名"


def test_ST_S04_103_direct_publish_reapplication(tmp_path,monkeypatch):
    settings=get_settings()
    if settings.app_env!="test" or owner_engine.url.database!="moka134_direct_test":
        pytest.skip("仅限独立的 134 迁移测试库")
    monkeypatch.setattr(settings,"storage_root",str(tmp_path))
    with owner_engine.connect() as cn:
        tx=cn.begin()
        try:
            assert cn.execute(text("SELECT current_database()")).scalar_one()=="moka134_direct_test"
            values=cn.execute(text("""
                SELECT j.id,j.title,f.path,f.department_id FROM ftp_catalog_folder f JOIN job j ON j.id=f.job_id
                WHERE f.present AND NOT j.hidden ORDER BY j.id LIMIT 2
            """)).mappings().all()
            target, alternate=values
            ftp=LocalFtp()
            item=snapshot(source_item())
            args=(item,target,None,b"%PDF-qa-original",".pdf",ftp,cn,[])
            assert publish_snapshot(*args)[0]=="published"
            app=cn.execute(text("""
                SELECT a.id,a.candidate_id,a.active_version_id FROM application a
                JOIN resume_source_import i ON i.application_id=a.id WHERE i.source_resume_id=:sid
            """),{"sid":item["id"]}).mappings().one()
            old_version=app["active_version_id"]
            current=cn.execute(text("SELECT count(*) FROM resume_source_span WHERE version_id=:v AND extraction_method='moka_field' AND NOT(locator ? 'page')"),
                               {"v":old_version}).scalar_one()
            assert current>=8
            assert cn.execute(text("SELECT count(*) FROM resume_search_record WHERE version_id=:v"),{"v":old_version}).scalar_one()>=2
            assert publish_snapshot(item,target,app["candidate_id"],b"%PDF-qa-original",".pdf",ftp,cn,[])[0]=="unchanged"
            cn.execute(text("UPDATE application SET recruitment_stage='rejected' WHERE id=:id"),{"id":app["id"]})
            cn.execute(text("""
                INSERT INTO talent(candidate_id,active_version_id,status,source_application_id)
                VALUES(:c,:v,'blacklist',:a)
            """),{"c":app["candidate_id"],"v":old_version,"a":app["id"]})
            next_item=snapshot(source_item("990000902"))
            next_item["records"][0][1]["description"]="更新后的职责。"
            next_item["source_updated"]+=timedelta(minutes=1)
            person=identity(cn,next_item,[])
            assert person==app["candidate_id"]
            assert publish_snapshot(next_item,target,person,b"%PDF-qa-new",".pdf",ftp,cn,[])[0]=="published"
            latest=cn.execute(text("""
                SELECT a.status,a.recruitment_stage,a.active_version_id,t.status AS talent_status
                FROM application a JOIN talent t USING(candidate_id) WHERE a.id=:id
            """),{"id":app["id"]}).mappings().one()
            assert (latest["status"],latest["recruitment_stage"],latest["talent_status"])==("closed","rejected","blacklist")
            assert latest["active_version_id"]!=old_version
            assert cn.execute(text("SELECT status FROM resume_version WHERE id=:id"),{"id":old_version}).scalar_one()=="superseded"
            assert cn.execute(text("SELECT description FROM resume_work WHERE version_id=:v"),
                              {"v":latest["active_version_id"]}).scalar_one()=="更新后的职责。"
            assert cn.execute(text("SELECT raw_text FROM resume_source_span WHERE version_id=:v AND locator->>'field_key'='skill.description'"),
                              {"v":latest["active_version_id"]}).scalar_one()=="Excel；中文业务分析"
            assert publish_snapshot(item,target,person,b"%PDF-qa-original",".pdf",ftp,cn,[])[0]=="older"
            third=snapshot(source_item("temp-990000903","QA-new-job"))
            assert publish_snapshot(third,alternate,person,b"%PDF-qa-new-job",".pdf",ftp,cn,[])[0]=="published"
            assert cn.execute(text("""
                SELECT recruitment_stage FROM application WHERE candidate_id=:c AND job_id=:j
            """),{"c":person,"j":alternate["id"]}).scalar_one()=="review"
            assert cn.execute(text("""
                SELECT count(*) FROM moka_verified_fields WHERE source_resume_id='temp-990000903'
            """)).scalar_one()==1
        finally:
            tx.rollback()
