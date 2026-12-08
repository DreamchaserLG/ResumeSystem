"""Talent library and follow-ups for candidates selected from the resume library."""
from datetime import date, datetime
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.core.auth import AuthContext, require_recruitment_access
from app.core.cards import CardQuery, cards
from app.core.db import owner_engine, rls_session
from app.core.extraction import masked
from app.core.onboarding import MONTH_PATTERN, TALENT_ONBOARDED_MONTH_SQL, archive_month_date, onboarding_month_from_folders
from app.core.recruitment import rounds_for
from app.core.screening import VISIBLE, _trusted
from app.core.storage import open_file
from app.core.talent_status import STATUS_OPTIONS, Status
from app.core.workflow import audit, fresh_departments

router = APIRouter(prefix="/talent", tags=["talent pool"])

SHANGHAI = ZoneInfo("Asia/Shanghai")
FOLLOWUP_FIELDS = "id,author_id,author_name,body,status,status_label,created_at"

SKILL_TAG = f"""SELECT DISTINCT cg.code,cg.display_order
    FROM resume_skill k JOIN skill sk ON sk.id=k.skill_id
    JOIN capability_group cg ON cg.code=sk.capability_code
    WHERE k.version_id=v.id AND {_trusted("k", "skill.name")}"""

CARD = f"""
    SELECT t.id,t.candidate_id,t.status,t.status_label,t.entered_at,t.updated_at,
           ({TALENT_ONBOARDED_MONTH_SQL}) AS onboarded_month,
           a.id AS application_id,j.title AS job_title,t.onboarding_source_path AS archive_path,
           d.id AS department_id,d.name AS department_name,
           CASE WHEN flags.name THEN coalesce(p.name,regexp_replace(t.onboarding_source_path,'^.*/','')) END AS name,
           CASE WHEN flags.city THEN p.city END AS city,
           CASE WHEN flags.role THEN p.target_role END AS target_role,
           v.id AS version_id,v.status AS parse_status,
           CASE WHEN flags.skills THEN ARRAY(
               SELECT c.code FROM ({SKILL_TAG}) c ORDER BY c.display_order,c.code
           ) ELSE ARRAY[]::text[] END AS capabilities
    FROM talent t
    LEFT JOIN application a ON a.id=t.source_application_id AND a.deleted_at IS NULL
    LEFT JOIN department d ON d.id=a.handling_department_id
    JOIN resume_version v ON v.id=coalesce(a.active_version_id,
        CASE WHEN t.onboarding_source_path IS NOT NULL THEN t.active_version_id END)
    LEFT JOIN resume_profile p ON p.version_id=v.id
    LEFT JOIN job j ON j.id=a.job_id
    CROSS JOIN LATERAL (
        SELECT coalesce(bool_or(field_key='profile.name' AND purpose='preview'),false) AS name,
               coalesce(bool_or(field_key='profile.city' AND purpose='preview'),false) AS city,
               coalesce(bool_or(field_key='profile.target_role' AND purpose='preview'),false) AS role,
               coalesce(bool_or(field_key='skill.name' AND purpose='preview'),false) AS skills,
               coalesce(bool_or(field_key='skill.name' AND purpose='filter'),false) AS filter_skills
        FROM field_usage_policy JOIN field_definition USING(field_key)
        JOIN search_state USING(policy_version)
        WHERE allowed AND field_definition.status='active'
    ) flags
"""


def _lock_talent(connection, talent_id, auth, *, include_removed=False):
    departments = fresh_departments(connection, auth)
    row = connection.execute(text("""
        SELECT t.status,t.status_label,t.onboarded_month,t.onboarding_folders,t.removed_at,t.onboarding_source_path
        FROM application a JOIN talent t ON t.source_application_id=a.id
        WHERE t.id=:id AND a.deleted_at IS NULL AND a.handling_department_id=ANY(CAST(:deps AS bigint[]))
          AND (:admin OR t.status<>'hired')
          AND (:include_removed OR t.removed_at IS NULL)
        FOR UPDATE OF a,t
    """), {"id":talent_id,"deps":departments,"admin":auth.role=="super_admin",
            "include_removed":include_removed}).mappings().one_or_none()
    if row is None and auth.role=="super_admin":
        row = connection.execute(text(f"""
            SELECT t.status,t.status_label,({TALENT_ONBOARDED_MONTH_SQL}) AS onboarded_month,
                   t.onboarding_folders,t.removed_at,t.onboarding_source_path
            FROM talent t WHERE t.id=:id AND t.onboarding_source_path IS NOT NULL
              AND (:include_removed OR t.removed_at IS NULL) FOR UPDATE
        """), {"id":talent_id,"include_removed":include_removed}).mappings().one_or_none()
    if row is None:
        raise HTTPException(404, "人才不存在")
    return row


def _ensure_visible(session, talent_id):
    if not session.execute(text("SELECT 1 FROM talent WHERE id=:id AND removed_at IS NULL"), {"id":talent_id}).first():
        raise HTTPException(404, "人才不存在")


@router.get("/status-options")
def status_options(auth: AuthContext = Depends(require_recruitment_access)):
    return {"items": [option for option in STATUS_OPTIONS if option["code"]!="hired" or auth.role=="super_admin"]}


def _require_onboarding_access(auth):
    if auth.role != "super_admin":
        raise HTTPException(403, "仅超级管理员可访问和确认入职")


@router.get("")
def list_talent(
    status: Status | None = None,
    department_id: int | None = Query(default=None, gt=0),
    capability: str | None = Query(default=None, max_length=80),
    query: str = Query(default="", max_length=200),
    offset: int = Query(0, ge=0),
    limit: int = Query(24, ge=1, le=100),
    auth: AuthContext = Depends(require_recruitment_access),
):
    if status == "hired":
        _require_onboarding_access(auth)
    if department_id is not None and auth.role != "super_admin":
        raise HTTPException(403, "部门筛选仅供超级管理员使用")
    where = ["t.removed_at IS NULL"]
    params = {"status":status,"limit":limit,"offset":offset}
    if department_id is not None:
        where.append("a.handling_department_id=:department")
        params["department"] = department_id
    if query.strip():
        where.append("""(strpos(lower(CASE WHEN flags.name THEN coalesce(p.name,regexp_replace(t.onboarding_source_path,'^.*/','')) ELSE '' END),lower(:q))>0
            OR strpos(lower(CASE WHEN flags.role THEN p.target_role ELSE '' END),lower(:q))>0)""")
        params["q"] = query.strip()
    if capability:
        where.append(f"flags.filter_skills AND EXISTS (SELECT 1 FROM ({SKILL_TAG}) cap WHERE cap.code=:cap)")
        params["cap"] = capability
    filters = " WHERE " + " AND ".join(where)
    with rls_session(departments=auth.departments, user_id=auth.user_id) as session:
        rows = session.execute(text(f"""
            WITH filtered AS MATERIALIZED ({CARD}{filters}),
            counts AS (SELECT status,count(*) AS total FROM filtered GROUP BY status),
            paged AS (
                SELECT * FROM filtered WHERE CAST(:status AS text) IS NULL OR status=:status
                ORDER BY updated_at DESC,id DESC LIMIT :limit OFFSET :offset
            )
            SELECT coalesce((SELECT jsonb_agg(to_jsonb(p) ORDER BY p.updated_at DESC,p.id DESC) FROM paged p),'[]') AS items,
                   coalesce((SELECT jsonb_object_agg(status,total) FROM counts),'{{}}') AS counts
        """), params).mappings().one()
    total = rows["counts"].get(status,0) if status else sum(rows["counts"].values())
    return {"items":rows["items"],"counts":rows["counts"],"total":total}


@router.post("/search")
def search_talent(body: CardQuery, status: Status | None = None,
                  entered_month: str | None = Query(default=None, pattern=MONTH_PATTERN),
                  onboarded_month: str | None = Query(default=None, pattern=MONTH_PATTERN),
                  talent_id: int | None = Query(default=None, gt=0),
                  auth: AuthContext = Depends(require_recruitment_access)):
    if status == "hired" or onboarded_month:
        _require_onboarding_access(auth)
    if body.department_id is not None and auth.role != "super_admin":
        raise HTTPException(403, "部门筛选仅供超级管理员使用")
    with rls_session(departments=auth.departments, user_id=auth.user_id, repeatable_read=True) as session:
        return cards(session, auth, body, card_matches=True, talent_pool=True, talent_status=status,
                     talent_entered_month=date.fromisoformat(entered_month + "-01") if entered_month else None,
                     talent_onboarded_month=date.fromisoformat(onboarded_month + "-01") if onboarded_month else None,
                     talent_id=talent_id)


def _interviews(session, talent_id):
    return [dict(row) for row in session.execute(text("""
        SELECT id,scheduled_at,note,created_at FROM talent_interview
        WHERE talent_id=:id ORDER BY scheduled_at,id
    """), {"id":talent_id}).mappings()]


def _followup_page(session, talent_id, before=None):
    rows = session.execute(text(f"""
        SELECT {FOLLOWUP_FIELDS} FROM talent_followup
        WHERE talent_id=:id AND deleted_at IS NULL
          AND (CAST(:before AS bigint) IS NULL OR id<:before)
        ORDER BY id DESC LIMIT 51
    """), {"id":talent_id,"before":before}).mappings().all()
    return {"items":[dict(row) for row in rows[:50]],"next":rows[49]["id"] if len(rows)>50 else None}


@router.get("/{talent_id}")
def talent_detail(talent_id: int, auth: AuthContext = Depends(require_recruitment_access)):
    with rls_session(departments=auth.departments, user_id=auth.user_id) as session:
        row = session.execute(text(CARD + " WHERE t.id=:id AND t.removed_at IS NULL"), {"id":talent_id}).mappings().one_or_none()
        if row is None:
            raise HTTPException(404, "人才不存在")
        return dict(row, interviews=_interviews(session, talent_id))


@router.get("/{talent_id}/workspace")
def talent_workspace(talent_id: int, auth: AuthContext = Depends(require_recruitment_access)):
    with rls_session(departments=auth.departments, user_id=auth.user_id) as session:
        row = session.execute(text(f"""
            SELECT a.id,v.id AS version_id,a.job_id,d.mime_type,
                   ({TALENT_ONBOARDED_MONTH_SQL}) AS onboarded_month,t.onboarding_source_path
            FROM talent t LEFT JOIN application a ON a.id=t.source_application_id
            LEFT JOIN resume_version v ON v.id=coalesce(a.active_version_id,
                CASE WHEN t.onboarding_source_path IS NOT NULL THEN t.active_version_id END)
            LEFT JOIN resume_document d ON d.id=v.document_id
            WHERE t.id=:id AND t.removed_at IS NULL AND
                ((a.id IS NOT NULL AND {VISIBLE}) OR
                 (t.onboarding_source_path IS NOT NULL AND app_is_super_admin()))
        """), {"id":talent_id,"deps":auth.departments}).mappings().one_or_none()
        if row is None:
            raise HTTPException(404, "人才不存在")
        rounds = rounds_for(session, row["job_id"]) if row["job_id"] is not None else []
        result = {"version_id":row["version_id"],"original_mime_type":row["mime_type"],"rounds":rounds,
                  "onboarded_month":row["onboarded_month"],
                  "interviews":_interviews(session, talent_id),"followups":_followup_page(session, talent_id)}
        if row["onboarding_source_path"]:
            audit(session,auth.user_id,"view_resume_detail",talent_id,{"version_id":row["version_id"]},target_type="talent")
        else:
            audit(session,auth.user_id,"view_resume_detail",row["id"],{"version_id":row["version_id"]})
    return result


@router.get("/{talent_id}/archive-original")
def archive_original(talent_id: int, auth: AuthContext = Depends(require_recruitment_access)):
    _require_onboarding_access(auth)
    with rls_session(departments=auth.departments,user_id=auth.user_id) as session:
        document = session.execute(text("""
            SELECT d.object_key,d.original_filename,d.mime_type
            FROM talent t JOIN resume_version v ON v.id=t.active_version_id
            JOIN resume_document d ON d.id=v.document_id
            WHERE t.id=:id AND t.removed_at IS NULL AND t.onboarding_source_path IS NOT NULL
        """), {"id":talent_id}).mappings().one_or_none()
        if document is None:
            raise HTTPException(404,"归档简历不存在")
        try:
            path = open_file(document["object_key"])
        except FileNotFoundError:
            raise HTTPException(404,"归档原件不可用") from None
        audit(session,auth.user_id,"view_resume_original",talent_id,target_type="talent")
    return FileResponse(path,media_type=document["mime_type"],filename=document["original_filename"],
                        headers={"Cache-Control":"private, no-store","X-Content-Type-Options":"nosniff"})


class TalentIn(BaseModel):
    application_id: int = Field(gt=0)


def _ensure_talent(connection, application_id, auth):
    departments = fresh_departments(connection, auth)
    row = connection.execute(text("""
        SELECT candidate_id,active_version_id FROM application
        WHERE id=:id AND deleted_at IS NULL AND handling_department_id=ANY(CAST(:deps AS bigint[]))
          AND (:admin OR NOT app_candidate_onboarded(candidate_id))
        FOR UPDATE
    """), {"id":application_id,"deps":departments,"admin":auth.role=="super_admin"}).mappings().one_or_none()
    if row is None:
        raise HTTPException(404, "简历不存在")
    if row["active_version_id"] is None:
        raise HTTPException(409, "请等待简历解析完成")
    params = {"candidate":row["candidate_id"],"version":row["active_version_id"],
              "application":application_id,"actor":auth.user_id,"deps":departments,"admin":auth.role=="super_admin"}
    talent_id = connection.execute(text("""
        INSERT INTO talent(candidate_id,active_version_id,source_application_id,entered_by)
        VALUES(:candidate,:version,:application,:actor)
        ON CONFLICT(candidate_id) DO UPDATE SET removed_at=NULL,updated_at=now()
        WHERE talent.removed_at IS NOT NULL AND (:admin OR talent.status<>'hired')
          AND EXISTS (
              SELECT 1 FROM application origin
              WHERE origin.id=talent.source_application_id AND origin.deleted_at IS NULL
                AND origin.handling_department_id=ANY(CAST(:deps AS bigint[]))
          )
        RETURNING id
    """), params).scalar_one_or_none()
    if talent_id is None:
        existing = connection.execute(text("""
            SELECT t.id FROM talent t JOIN application a ON a.id=t.source_application_id
            WHERE t.candidate_id=:candidate AND t.removed_at IS NULL AND a.deleted_at IS NULL
              AND a.handling_department_id=ANY(CAST(:deps AS bigint[]))
              AND (:admin OR t.status<>'hired')
        """), params).scalar_one_or_none()
        if existing is None:
            raise HTTPException(409, "该简历暂无法转入人才库")
        return {"id":existing,"duplicate":True}
    audit(connection, auth.user_id, "talent_add", talent_id, {}, target_type="talent")
    return {"id":talent_id,"duplicate":False}


@router.post("", status_code=201)
def add_talent(body: TalentIn, auth: AuthContext = Depends(require_recruitment_access)):
    with owner_engine.begin() as connection:
        return _ensure_talent(connection, body.application_id, auth)


@router.delete("/{talent_id}")
def remove_talent(talent_id: int, auth: AuthContext = Depends(require_recruitment_access)):
    with owner_engine.begin() as connection:
        current = _lock_talent(connection, talent_id, auth, include_removed=True)
        if current["removed_at"] is None:
            connection.execute(text("UPDATE talent SET removed_at=now(),updated_at=now() WHERE id=:id"), {"id":talent_id})
            audit(connection, auth.user_id, "talent_remove", talent_id, {}, target_type="talent")
    return {"removed": True}


class StatusChange(BaseModel):
    status: Status | None = None
    status_label: str | None = Field(default=None, max_length=40)
    onboarded_month: str | None = Field(default=None, pattern=MONTH_PATTERN)
    onboarding_folders: list[Annotated[str, Field(min_length=1, max_length=255)]] | None = Field(default=None,min_length=1,max_length=64)


class StatusIn(StatusChange):
    status: Status


class FollowupIn(StatusChange):
    content: str = Field(default="", max_length=1000)


def _status_label(status, label):
    if status != "custom":
        return None
    label = masked((label or "").strip())
    if not label:
        raise HTTPException(422, "请填写自定义状态")
    return label


def _onboarding_details(change, current, auth):
    if change.status != "hired":
        if change.onboarded_month or change.onboarding_folders:
            raise HTTPException(422, "入职信息仅适用于已入职状态")
        return None, None
    _require_onboarding_access(auth)
    folders = change.onboarding_folders
    month = date.fromisoformat(change.onboarded_month + "-01") if change.onboarded_month else None
    if current.get("onboarding_source_path"):
        path = current["onboarding_source_path"].rpartition("/")[0]
        archive_month = archive_month_date(path)
        archive_folders = path.split("/")
        if archive_month is None or (month is not None and month != archive_month) or (folders and folders != archive_folders):
            raise HTTPException(422, "入职月份须与 FTP 归档目录一致")
        return archive_month, archive_folders
    if folders:
        try:
            archive_month = onboarding_month_from_folders(folders)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        if month is not None and month != archive_month:
            raise HTTPException(422, "入职月份与入职目录不一致")
        month = archive_month
    elif current["status"] == "hired":
        month = month or current["onboarded_month"]
        if month == current["onboarded_month"]:
            folders = current["onboarding_folders"]
    elif current["status"] != "pending_onboard":
        raise HTTPException(409, "请先将面试通过的候选人设为待入职")
    if month is None:
        raise HTTPException(422, "请选择实际入职月份")
    if month > datetime.now(SHANGHAI).date().replace(day=1):
        raise HTTPException(422, "入职月份不能晚于当前月份")
    return month, folders


def _set_status(connection, talent_id, status, label, auth, *, onboarded_month=None, folders=None):
    connection.execute(text("""
        UPDATE talent SET status=:status,status_label=:label,updated_at=now(),
            onboarded_month=:month,onboarding_folders=CAST(:folders AS text[])
        WHERE id=:id
    """), {"id":talent_id,"status":status,"label":label,"month":onboarded_month,"folders":folders})
    detail = {"status":status}
    if onboarded_month:
        detail["onboarded_month"] = onboarded_month.strftime("%Y-%m")
    audit(connection, auth.user_id, "talent_status", talent_id, detail, target_type="talent")


@router.patch("/{talent_id}/status")
def update_status(talent_id: int, body: StatusIn, auth: AuthContext = Depends(require_recruitment_access)):
    label = _status_label(body.status, body.status_label)
    with owner_engine.begin() as connection:
        current = _lock_talent(connection, talent_id, auth)
        month, folders = _onboarding_details(body, current, auth)
        _set_status(connection, talent_id, body.status, label, auth, onboarded_month=month, folders=folders)
    return {"ok":True}


@router.get("/{talent_id}/followups")
def followups(talent_id: int, before: int | None = Query(default=None, gt=0),
              auth: AuthContext = Depends(require_recruitment_access)):
    with rls_session(departments=auth.departments, user_id=auth.user_id) as session:
        _ensure_visible(session, talent_id)
        return _followup_page(session, talent_id, before)


@router.post("/{talent_id}/followups", status_code=201)
def add_followup(talent_id: int, body: FollowupIn, auth: AuthContext = Depends(require_recruitment_access)):
    content = masked(body.content.strip())
    if not content and body.status is None:
        raise HTTPException(422, "请填写跟进内容或选择状态")
    with owner_engine.begin() as connection:
        current = _lock_talent(connection, talent_id, auth)
        month, folders = _onboarding_details(body, current, auth)
        status = body.status or current["status"]
        label = _status_label(status, body.status_label) if body.status else current["status_label"]
        if body.status:
            _set_status(connection, talent_id, status, label, auth, onboarded_month=month, folders=folders)
        else:
            connection.execute(text("UPDATE talent SET updated_at=now() WHERE id=:id"), {"id":talent_id})
        record = connection.execute(text(f"""
            INSERT INTO talent_followup(talent_id,author_id,author_name,body,status,status_label)
            VALUES(:id,:author,:name,:body,:status,:label) RETURNING {FOLLOWUP_FIELDS}
        """), {"id":talent_id,"author":auth.user_id,"name":auth.display_name,
               "body":content or "更新了人才状态","status":status,"label":label}).mappings().one()
        audit(connection, auth.user_id, "talent_followup", talent_id, {"followup_id":record["id"]}, target_type="talent")
    return dict(record, onboarded_month=month if body.status else current["onboarded_month"])


@router.delete("/{talent_id}/followups/{note_id}")
def delete_followup(talent_id: int, note_id: int, auth: AuthContext = Depends(require_recruitment_access)):
    with owner_engine.begin() as connection:
        _lock_talent(connection, talent_id, auth)
        updated = connection.execute(text("""
            UPDATE talent_followup SET deleted_at=now()
            WHERE id=:note AND talent_id=:id AND deleted_at IS NULL
              AND (author_id=:actor OR :admin)
        """), {"note":note_id,"id":talent_id,"actor":auth.user_id,"admin":auth.role=="super_admin"})
        if not updated.rowcount:
            raise HTTPException(404, "跟进不存在或无权删除")
        audit(connection, auth.user_id, "talent_followup_delete", talent_id, {"followup_id":note_id}, target_type="talent")
    return {"ok":True}


class InterviewIn(BaseModel):
    scheduled_at: datetime
    note: str | None = Field(default=None, max_length=1000)


class ApplicationInterviewIn(InterviewIn):
    application_id: int = Field(gt=0)


def _validate_interview_time(body):
    if body.scheduled_at.utcoffset() is None:
        raise HTTPException(422, "面试时间需要明确的时区")
    if body.scheduled_at <= datetime.now(SHANGHAI):
        raise HTTPException(422, "面试时间需要晚于当前时间")


def _schedule_interview(connection, talent_id, body, auth):
    current = _lock_talent(connection, talent_id, auth)
    if current["status"] == "hired":
        raise HTTPException(409, "已入职人员无需安排招聘面试")
    latest = connection.execute(text("""
        SELECT max(scheduled_at) FROM talent_interview WHERE talent_id=:id
    """), {"id":talent_id}).scalar_one()
    if latest is not None and body.scheduled_at <= latest:
        raise HTTPException(422, "新一场面试时间必须晚于已安排的最后一场")
    interview = connection.execute(text("""
        INSERT INTO talent_interview(talent_id,scheduled_at,note,created_by)
        VALUES(:id,:when,:note,:actor) RETURNING id,scheduled_at,note,created_at
    """), {"id":talent_id,"when":body.scheduled_at,
           "note":masked((body.note or "").strip()) or None,"actor":auth.user_id}).mappings().one()
    if current["status"] == "interviewing":
        connection.execute(text("UPDATE talent SET updated_at=now() WHERE id=:id"), {"id":talent_id})
    else:
        _set_status(connection, talent_id, "interviewing", None, auth)
    audit(connection, auth.user_id, "talent_interview", talent_id,
          {"interview_id":interview["id"],"scheduled_at":body.scheduled_at.isoformat()}, target_type="talent")
    return dict(interview)


@router.post("/{talent_id}/interview", status_code=201)
def schedule_interview(talent_id: int, body: InterviewIn, auth: AuthContext = Depends(require_recruitment_access)):
    _validate_interview_time(body)
    with owner_engine.begin() as connection:
        return _schedule_interview(connection, talent_id, body, auth)


@router.post("/interviews", status_code=201)
def schedule_application_interview(body: ApplicationInterviewIn, auth: AuthContext = Depends(require_recruitment_access)):
    _validate_interview_time(body)
    with owner_engine.begin() as connection:
        talent = _ensure_talent(connection, body.application_id, auth)
        saved = _schedule_interview(connection, talent["id"], body, auth)
    return {**saved, "talent_id":talent["id"], "talent_status":"interviewing"}
