"""仅限测试库。验证部门隔离，并清理每次运行的临时数据。"""
from hashlib import sha256
import os
from secrets import token_urlsafe
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.auth import SESSION_PREFIX
from app.core.cache import get_redis
from app.core.config import get_settings
from app.core.db import engine, owner_engine
from app.core.security import hash_password
from app.core.vector_index import MODEL_VERSION, SLICE_VERSION
from app.main import app


TEST_DATABASE = "resume_keyword_test"
REDIS_MARKER = "rs:qa:keyword-isolation"


def _require_test_environment():
    message = "仅限测试库：需要 APP_ENV=test、专用 PostgreSQL 和已标记的隔离 Redis"
    marker = os.environ.get("RESUME_KEYWORD_TEST_RUN_ID")
    if (
        get_settings().app_env != "test"
        or not marker
        or any(bind.url.database != TEST_DATABASE for bind in (owner_engine, engine))
    ):
        raise RuntimeError(message)
    for bind in (owner_engine, engine):
        with bind.connect() as connection:
            if connection.execute(text("SELECT current_database()")).scalar_one() != TEST_DATABASE:
                raise RuntimeError(message)
    if get_redis().get(REDIS_MARKER) != marker:
        raise RuntimeError(message)


def _cleanup_test_data(candidate, seed):
    user_ids = [row[2] for row in seed]
    params = {
        "candidate": candidate,
        "users": user_ids,
        "applications": [row[3] for row in seed],
        "documents": [row[6] for row in seed],
    }
    try:
        cache = get_redis()
        for email, _, user, *_ in seed:
            cache.delete(f"{SESSION_PREFIX}{user}", "rs:login:attempts:" + sha256(email.encode()).hexdigest())
            for key in cache.scan_iter(match=f"rs:card-keyword:v3:{user}:*"):
                cache.delete(key)
    finally:
        with owner_engine.begin() as connection:
            connection.execute(text("DELETE FROM audit_log WHERE actor_id=ANY(:users)"), params)
            connection.execute(text("DELETE FROM department_admin WHERE user_id=ANY(:users)"), params)
            connection.execute(text("DELETE FROM application WHERE id=ANY(:applications)"), params)
            connection.execute(text("DELETE FROM resume_version WHERE document_id=ANY(:documents)"), params)
            connection.execute(text("DELETE FROM resume_document WHERE id=ANY(:documents)"), params)
            connection.execute(text("DELETE FROM candidate WHERE id=:candidate"), params)
            connection.execute(text("DELETE FROM app_user WHERE id=ANY(:users)"), params)


def _run_keyword_department_isolation():
    _require_test_environment()
    key = uuid4().hex
    base = "/api/v1/hr/resume-cards/search?workspace_view=true"
    seed = []
    vectors = ["[" + ",".join("1" if n == j else "0" for n in range(1024)) + "]" for j in range(2)]
    with owner_engine.begin() as cn:
        grantor = cn.execute(text("SELECT user_id FROM system_admin ORDER BY user_id LIMIT 1")).scalar_one()
        policy = cn.execute(text("SELECT policy_version FROM search_state WHERE singleton")).scalar_one()
        subject = cn.execute(text("INSERT INTO candidate DEFAULT VALUES RETURNING id")).scalar_one()
        departments = cn.execute(text("""
            SELECT DISTINCT ON (department_id) department_id,id FROM job
            WHERE NOT hidden ORDER BY department_id,id LIMIT 2
        """)).all()
        assert len(departments) == 2
        for i,(department,job) in enumerate(departments):
            email = f"qa-scope-{key}-{i}@test.invalid"
            secret=token_urlsafe(24)
            args={"email":email,"password":hash_password(secret),"dept":department,"job":job,
                  "grantor":grantor,"candidate":subject,"key":f"qa-{key}-{i}","policy":policy,
                  "name":f"隔离测试姓名{i}","body":f"隔离独有词{i}",
                  "model":MODEL_VERSION,"slice":SLICE_VERSION,"vector":vectors[i]}
            args["user"]=cn.execute(text("""
                INSERT INTO app_user(display_name,email,password_hash)
                VALUES('部门隔离测试',:email,:password) RETURNING id
            """),args).scalar_one()
            cn.execute(text("""
                INSERT INTO department_admin(department_id,user_id,granted_by)
                VALUES(:dept,:user,:grantor)
            """),args)
            args["document"]=cn.execute(text("""
                INSERT INTO resume_document(candidate_id,object_key,mime_type,sha256)
                VALUES(:candidate,:key,'application/pdf',:key) RETURNING id
            """),args).scalar_one()
            args["version"]=cn.execute(text("""
                INSERT INTO resume_version(document_id,version_no,parser_version,extractor_version,status,published_at)
                VALUES(:document,1,'qa','qa','published',now()) RETURNING id
            """),args).scalar_one()
            cn.execute(text("""
                INSERT INTO resume_record(version_id,record_no,kind)
                VALUES(:version,1,'profile'),(:version,2,'work'),(:version,3,'project')
            """),args)
            cn.execute(text("""
                INSERT INTO resume_profile(version_id,record_no,name) VALUES(:version,1,:name)
            """),args)
            cn.execute(text("""
                INSERT INTO resume_search_record(version_id,record_no,policy_version,text_norm)
                VALUES(:version,2,:policy,'隔离共同词'),(:version,3,:policy,:body)
            """),args)
            application_id=cn.execute(text("""
                INSERT INTO application(job_id,candidate_id,submitted_department_id,handling_department_id,
                    submitted_version_id,active_version_id)
                VALUES(:job,:candidate,:dept,:dept,:version,:version) RETURNING id
            """),args).scalar_one()
            cn.execute(text("""
                INSERT INTO resume_retrieval_index(version_id,policy_version,slice_version,model_version,source_hash)
                VALUES(:version,:policy,:slice,:model,:key) ON CONFLICT DO NOTHING
            """),args)
            args["chunk"]=cn.execute(text("""
                INSERT INTO resume_retrieval_chunk(version_id,record_no,chunk_no,evidence_kind,policy_version,
                    slice_version,field_keys,body,token_count)
                VALUES(:version,2,1,'work',:policy,:slice,ARRAY['work.description'],:body,8) RETURNING id
            """),args).scalar_one()
            cn.execute(text("""
                INSERT INTO resume_chunk_embedding(chunk_id,model_version,input_hash,embedding)
                VALUES(:chunk,:model,:key,CAST(:vector AS vector))
            """),args)
            seed.append((email,secret,args["user"],application_id,job,department,args["document"]))
    try:
        with TestClient(app) as client:
            headers=[]
            for email,password,*_ in seed:
                response=client.post("/api/v1/auth/login",json={"email":email,"password":password})
                assert response.status_code==200,response.status_code
                headers.append({"X-Session-Token":response.json()["token"]})

            def ids(i,body,total):
                response=client.post(base,headers=headers[i],json=body)
                assert response.status_code==200,response.status_code
                result=response.json()
                assert result["total"]==total,(i,body,result["total"])
                return [item["id"] for item in result["items"]]

            for i,(_,_,_,own_app,*_) in enumerate(seed):
                other=1-i
                for _ in range(2):
                    assert ids(i,{"query":"隔离共同词","size":1},1)==[own_app]
                assert ids(i,{"query":"隔离共同词 隔离独有词"+str(i)},1)==[own_app]
                assert ids(i,{"query":"隔离共同词","page":2,"size":1},1)==[]
                assert ids(i,{"query":"隔离独有词"+str(other)},0)==[]
                assert ids(i,{"query":"隔离共同词","job_id":seed[other][4]},0)==[]
                assert ids(i,{"query":"隔离共同词","department_id":seed[other][5]},0)==[]
                assert ids(i,{"semantic_query":f"隔离测试姓名{i}"},1)==[own_app]
                assert ids(i,{"semantic_query":f"隔离测试姓名{other}"},0)==[]

            def encode(values, **kwargs):
                return {value:vectors[int(value[-1])] for value in values}

            from app.core.semantic_search import _role_query_vector
            _role_query_vector.cache_clear()
            try:
                with patch("app.core.semantic_search.encode_queries",side_effect=encode):
                    for i in range(2):
                        assert ids(i,{"semantic_query":f"vectorcheck{i}"},1)==[seed[i][3]]
                        assert ids(i,{"semantic_query":f"vectorcheck{1-i}"},0)==[]
            finally:
                _role_query_vector.cache_clear()
            with owner_engine.begin() as cn:
                cn.execute(text("DELETE FROM department_admin WHERE user_id=:id"),{"id":seed[0][2]})
                cn.execute(text("UPDATE app_user SET perm_version=perm_version+1 WHERE id=:id"),{"id":seed[0][2]})
            revoked=client.post(base,headers=headers[0],json={"query":"隔离共同词","size":1})
            assert revoked.status_code==401
            assert ids(1,{"query":"隔离共同词","size":1},1)==[seed[1][3]]
    finally:
        _cleanup_test_data(subject, seed)


def test_ST_S02_10_keyword_and_semantic_department_isolation():
    if get_settings().app_env != "test" or not os.environ.get("RESUME_KEYWORD_TEST_RUN_ID"):
        import pytest
        pytest.skip("仅限已预置的隔离测试库")
    _run_keyword_department_isolation()


if __name__=="__main__":
    _run_keyword_department_isolation()
    print("ST-S02-10 PASS: two real logins, shared candidate isolation, keyword and vector checks, cache, paging and revocation")
