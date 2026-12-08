"""岗位列表快照只缓存展示数据，读取时仍以当前申请权限和评分版本为准。"""
import json

from sqlalchemy import text

from app.core.auth import AuthContext
from app.core.cards import CardQuery, card_policy, cards, end_month
from app.core.db import owner_engine
from app.core.recruitment import stage
from app.core.screening import VISIBLE
from app.core.workspace_scores import score_joins, score_parameters

SNAPSHOT_FIELDS = ("name", "gender", "target_role", "has_avatar", "page_count", "tags")
EMPTY_CARD = {"name":None,"gender":None,"target_role":None,"has_avatar":False,"page_count":0,"tags":[]}


def snapshot_actor():
    with owner_engine.connect() as connection:
        actor = connection.execute(text("""
            SELECT u.id,u.perm_version FROM system_admin s JOIN app_user u ON u.id=s.user_id
            WHERE u.status='active' ORDER BY u.id LIMIT 1
        """)).one_or_none()
        if actor is None:
            return None
        departments = connection.execute(text("SELECT id FROM department ORDER BY id")).scalars().all()
    return AuthContext(actor.id,"","","super_admin",actor.perm_version,departments)


def refresh_job_candidate_snapshots(session, auth):
    policy, _ = card_policy(session)
    month = end_month()
    pending = session.execute(text(f"""
        SELECT a.id FROM application a LEFT JOIN job j ON j.id=a.job_id
        LEFT JOIN job_candidate_snapshot snapshot ON snapshot.application_id=a.id
            AND snapshot.version_id=a.active_version_id AND snapshot.policy_version=:policy
            AND snapshot.display_month=:month AND snapshot.job_title=coalesce(j.title,'简历库')
        WHERE {VISIBLE} AND a.active_version_id IS NOT NULL AND snapshot.application_id IS NULL
        ORDER BY a.id DESC LIMIT 250
    """), {"deps":auth.departments,"month":month,"policy":policy}).scalars().all()
    count = 0
    for start in range(0,len(pending),50):
        batch = pending[start:start+50]
        rows = cards(session,auth,CardQuery(size=len(batch)),projection_ids=batch)["items"]
        values = [
            {"id":row["id"],"version":row["version_id"],"policy":policy,"month":month,"title":row["job_title"],
             "payload":json.dumps({key:row[key] for key in SNAPSHOT_FIELDS},ensure_ascii=False)}
            for row in rows if row["version_id"] is not None
        ]
        if not values:
            continue
        with owner_engine.begin() as connection:
            result = connection.execute(text("""
                INSERT INTO job_candidate_snapshot(application_id,version_id,policy_version,display_month,job_title,payload)
                SELECT a.id,a.active_version_id,s.policy_version,:month,:title,CAST(:payload AS jsonb)
                FROM application a LEFT JOIN job j ON a.job_id=j.id
                CROSS JOIN search_state s
                WHERE a.id=:id AND a.deleted_at IS NULL AND a.active_version_id=:version
                  AND s.singleton AND s.policy_version=:policy AND coalesce(j.title,'简历库')=:title
                  AND (extract(year FROM now() AT TIME ZONE 'Asia/Shanghai')*12+
                       extract(month FROM now() AT TIME ZONE 'Asia/Shanghai'))=:month
                ON CONFLICT(application_id) DO UPDATE SET version_id=excluded.version_id,
                    policy_version=excluded.policy_version,display_month=excluded.display_month,
                    job_title=excluded.job_title,payload=excluded.payload
            """), values)
            count += max(0,result.rowcount)
    return count


def job_candidate_summary(session, auth, job, page, size, *, unassigned=False):
    session.execute(text("SET LOCAL jit=off"))
    scope = "a.job_id IS NULL AND a.status<>'closed' AND a.handling_department_id=:department" if unassigned else "a.job_id=:job"
    params = {**score_parameters(),"job":job["id"],"department":job["department_id"],"deps":auth.departments,
              "size":size,"offset":(page-1)*size,"month":end_month()}
    rows = session.execute(text(f"""
        WITH scoped AS MATERIALIZED (
            SELECT a.id,a.candidate_id,a.job_id,a.active_version_id AS version_id,a.status,a.workflow_version,
                   a.pending_version_id,a.submitted_version_id,a.recruitment_stage,a.interview_round_id
            FROM application a WHERE {VISIBLE} AND {scope}
        ), slice AS MATERIALIZED (
            SELECT a.*,t.id IS NOT NULL AS in_talent,t.status AS talent_status,t.status_label AS talent_status_label,
                   saved.payload AS match,saved.match_total, st.policy_version,
                   saved.application_id IS NOT NULL AS ranked,
                   saved.application_id IS NULL AND t.id IS NOT NULL AS pending_in_talent,
                   count(*) OVER () AS total,count(ridx.version_id) OVER () AS indexed,
                   count(*) FILTER (WHERE saved.payload->>'eligible'='true') OVER () AS eligible
            FROM scoped a
            LEFT JOIN talent t ON t.candidate_id=a.candidate_id AND t.removed_at IS NULL
            {score_joins(":job")}
            ORDER BY ranked DESC,saved.match_total DESC NULLS LAST,pending_in_talent DESC,a.id DESC
            LIMIT :size OFFSET :offset
        )
        SELECT a.*,coalesce(j.title,'简历库') AS job_title,ir.name AS round_name,
               snapshot.payload,v.status AS parse_status
        FROM slice a LEFT JOIN job j ON j.id=a.job_id
        LEFT JOIN job_interview_round ir ON ir.id=a.interview_round_id
        LEFT JOIN job_candidate_snapshot snapshot ON snapshot.application_id=a.id AND snapshot.version_id=a.version_id
            AND snapshot.policy_version=a.policy_version AND snapshot.display_month=:month
            AND snapshot.job_title=coalesce(j.title,'简历库')
        LEFT JOIN resume_version v ON v.id=coalesce(a.pending_version_id,a.version_id,a.submitted_version_id)
            AND v.id=ANY(ARRAY(SELECT coalesce(x.pending_version_id,x.version_id,x.submitted_version_id) FROM slice x))
        ORDER BY ranked DESC,match_total DESC NULLS LAST,pending_in_talent DESC,a.id DESC
    """),params).mappings().all()
    total = rows[0]["total"] if rows else (
        session.execute(text(f"SELECT count(*) FROM application a WHERE {VISIBLE} AND {scope}"),params).scalar_one()
        if page>1 else 0
    )
    items = []
    for row in rows:
        match = row["match"] or {}
        items.append({
            **(row["payload"] or EMPTY_CARD),
            **{key:row[key] for key in ("id","candidate_id","job_id","version_id","job_title","status",
                                       "workflow_version","in_talent","talent_status","talent_status_label")},
            "stage":stage(row["recruitment_stage"],row["interview_round_id"],row["round_name"]),
            "parse_status":row["parse_status"],
            "match_percent":row["match_total"],"match_score":match.get("score"),
            "retrieval_status":match.get("status"),"skill_coverage":match.get("skill_coverage"),
            "match_pending":not match and row["status"]!="closed" and row["parse_status"] in ("published","parsed","parsing"),
            "snapshot_pending":row["payload"] is None and row["version_id"] is not None,
        })
    source = next((row["match"].get("source") for row in rows if row["match"]),None)
    retrieval = {"source":source or "pending","indexed":rows[0]["indexed"] if rows else 0,
                 "eligible":rows[0]["eligible"] if rows else 0}
    return {"items":items,"total":total,"page":page,"size":size,
            "available_facets":[],"school_filters":False,"matched_requirements":0,"retrieval":retrieval}
