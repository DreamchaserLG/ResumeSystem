"""Moka 源库权威字段合并。

FTP 简历原件的 PDF 解析可能缺失姓名或经历结构（导出水印干扰、模板复杂），
Moka 源库（AUTHORITY_MYSQL_* 指向的 resume_ai 库）保存了同步时的结构化
数据（姓名、工作经历、教育经历），覆盖面接近全量。本模块在解析发布前按
源库记录补全展示字段：

- 姓名：PDF 抽取的 profile.name 为空且源库有姓名时补写 resume_profile；
- 工作经历：源库 experienceInfo 的公司按 norm 无法对应现有 resume_work
  时补行（resume_record + resume_work）；已有行不覆盖，仍以原文证据为准；
- 教育经历：源库 educationInfo 的学校无法对应现有 resume_education 时补行。

补行不携带原文证据（不写 resume_record_source/evidence_link），因此不会
进经历索引与匹配评分；页面展示字段得以及时补全。源库不可达或未配置时仅
记日志并跳过合并，解析主流程不受影响。
"""
import datetime as dt
import hashlib
import json
import logging
import os
import re
import threading
import time

from sqlalchemy import text

logger = logging.getLogger("authority.merge")

# Moka 学位中文值 → 本库 degree_level 枚举
_DEGREE_MAP = {
    "博士": "phd",
    "硕士": "master",
    "mba": "master",
    "本科": "bachelor",
    "大专": "associate",
    "专科": "associate",
    "高中": "high_school",
    "中专": "high_school",
    "初中及以下": "high_school",
}

# 补行固定 anchor：与 record_anchor(kind, []) 一致（无原文证据的记录）
def _anchor(kind: str) -> str:
    raw = json.dumps([kind, []], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


WORK_ANCHOR = _anchor("work")
EDUCATION_ANCHOR = _anchor("education")

_cache: dict[int, dict | None] = {}
_cache_at = 0.0
_CACHE_TTL = 900.0
_MYSQL_DOWN_UNTIL = 0.0
_MYSQL_DOWN_SECONDS = 60.0
_LOCK = threading.Lock()


def _norm(value: str | None) -> str:
    return "".join((value or "").split()).lower()


def resume_id_from_filename(filename: str | None) -> int | None:
    """FTP 文件名 {姓名}_{resume_id}.pdf → resume_id；其他命名返回 None。"""
    stem = (filename or "").rsplit("/", 1)[-1]
    stem = stem.rsplit(".", 1)[0]
    match = re.fullmatch(r".*?_(\d{1,8})", stem)
    return int(match.group(1)) if match else None


def _month_date(value) -> dt.date | None:
    """'2022-04'/'2022.04'/'2022-04-01' → date；解析失败返回 None。"""
    if not value:
        return None
    raw = str(value).strip()
    for fmt in ("%Y-%m-%d", "%Y-%m", "%Y.%m.%d", "%Y.%m", "%Y/%m/%d", "%Y/%m"):
        try:
            return dt.datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    return None


def _connect():
    host = os.environ.get("AUTHORITY_MYSQL_HOST")
    if not host:
        return None
    import pymysql

    return pymysql.connect(
        host=host,
        port=int(os.environ.get("AUTHORITY_MYSQL_PORT", "13306")),
        user=os.environ.get("AUTHORITY_MYSQL_USER", "resume"),
        password=os.environ.get("AUTHORITY_MYSQL_PASSWORD", ""),
        database=os.environ.get("AUTHORITY_MYSQL_DB", "resume_ai"),
        charset="utf8mb4",
        connect_timeout=5,
        read_timeout=15,
        cursorclass=pymysql.cursors.DictCursor,
    )


def _authority(resume_id: int) -> dict | None:
    """源库权威记录（进程缓存）；不可用或缺失返回 None。"""
    global _cache, _cache_at, _MYSQL_DOWN_UNTIL
    now = time.monotonic()
    if now < _MYSQL_DOWN_UNTIL:
        return None
    with _LOCK:
        if _cache and now - _cache_at > _CACHE_TTL:
            _cache = {}
        if not _cache:
            _cache_at = now
        if resume_id in _cache:
            return _cache[resume_id]
        record = _fetch_authority(resume_id)
        _cache[resume_id] = record
        return record


def _fetch_authority(resume_id: int) -> dict | None:
    global _MYSQL_DOWN_UNTIL
    try:
        connection = _connect()
        if connection is None:
            return None
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT r.name, t.raw_data FROM res_resume r"
                    " LEFT JOIN res_moka_resume_temp t ON t.moka_resume_id=r.moka_resume_id"
                    " WHERE r.resume_id=%s",
                    (resume_id,),
                )
                row = cursor.fetchone()
        finally:
            connection.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("权威源库暂不可达，本次解析跳过合并（%s: %s）", type(exc).__name__, exc)
        _MYSQL_DOWN_UNTIL = time.monotonic() + _MYSQL_DOWN_SECONDS
        return None
    if not row:
        return None
    basic: dict = {}
    raw = row.get("raw_data")
    if raw:
        try:
            basic = json.loads(raw).get("basicInfo") or {}
        except ValueError:
            logger.warning("源库 raw_data 解析失败 resume_id=%s", resume_id)
    name = (row.get("name") or "").strip() or str(basic.get("name") or "").strip()
    works = []
    for item in basic.get("experienceInfo") or []:
        company = str(item.get("company") or "").strip()
        if not company:
            continue
        works.append({
            "company": company,
            "title": str(item.get("title") or "").strip() or None,
            "start_date": _month_date(item.get("startDate")),
            "end_date": None if item.get("now") else _month_date(item.get("endDate")),
            "start_period_raw": str(item.get("startDate") or "").strip() or None,
            "end_period_raw": "至今" if item.get("now") else (str(item.get("endDate") or "").strip() or None),
            "is_current": bool(item.get("now")),
            "description": str(item.get("summary") or "").strip() or None,
        })
    educations = []
    for item in basic.get("educationInfo") or []:
        school = str(item.get("school") or "").strip()
        if not school:
            continue
        degree_raw = str(item.get("academicDegree") or "").strip()
        educations.append({
            "school_raw": school,
            "degree_level": _DEGREE_MAP.get(degree_raw.lower(), degree_raw.lower() or None),
            "major": str(item.get("speciality") or "").strip() or None,
            "start_date": _month_date(item.get("startDate")),
            "end_date": _month_date(item.get("endDate")),
            "start_period_raw": str(item.get("startDate") or "").strip() or None,
            "end_period_raw": str(item.get("endDate") or "").strip() or None,
        })
    if not name and not works and not educations:
        return None
    return {"name": name, "works": works, "educations": educations}


def _match_school_id(connection, school_raw: str):
    key = _norm(school_raw)
    if not key:
        return None
    rows = connection.execute(text(
        "SELECT id, canonical_name FROM school"
        " UNION ALL SELECT school_id, alias_normalized FROM school_alias"
    )).all()
    for identifier, alias in rows:
        if _norm(alias) == key:
            return identifier
    return None


def _insert_work_rows(connection, version_id: int, missing: list[dict]) -> int:
    next_no = connection.execute(text(
        "SELECT coalesce(max(record_no),0) FROM resume_record WHERE version_id=:v"
    ), {"v": version_id}).scalar_one()
    inserted = 0
    for item in missing:
        next_no += 1
        connection.execute(text(
            "INSERT INTO resume_record (version_id,record_no,kind,review_anchor)"
            " VALUES (:v,:no,'work',:anchor)"
        ), {"v": version_id, "no": next_no, "anchor": WORK_ANCHOR})
        connection.execute(text(
            "INSERT INTO resume_work (version_id,record_no,company,title,start_date,end_date,"
            " start_period_raw,end_period_raw,is_current,description)"
            " VALUES (:v,:no,:company,:title,:start_date,:end_date,:start_period_raw,:end_period_raw,:is_current,:description)"
        ), {"v": version_id, "no": next_no, **item})
        inserted += 1
    return inserted


def _insert_education_rows(connection, version_id: int, missing: list[dict]) -> int:
    next_no = connection.execute(text(
        "SELECT coalesce(max(record_no),0) FROM resume_record WHERE version_id=:v"
    ), {"v": version_id}).scalar_one()
    inserted = 0
    for item in missing:
        school_id = _match_school_id(connection, item["school_raw"])
        next_no += 1
        connection.execute(text(
            "INSERT INTO resume_record (version_id,record_no,kind,review_anchor)"
            " VALUES (:v,:no,'education',:anchor)"
        ), {"v": version_id, "no": next_no, "anchor": EDUCATION_ANCHOR})
        connection.execute(text(
            "INSERT INTO resume_education (version_id,record_no,school_raw,school_id,degree_level,"
            " major,start_date,end_date,start_period_raw,end_period_raw)"
            " VALUES (:v,:no,:school_raw,:school_id,:degree_level,:major,:start_date,:end_date,:start_period_raw,:end_period_raw)"
        ), {"v": version_id, "no": next_no, "school_id": school_id, **item})
        inserted += 1
    return inserted


def merge_authority_fields(connection, version_id: int, original_filename: str | None) -> dict:
    """发布前补全源库权威姓名与缺失的经历结构；失败不影响解析主流程。"""
    try:
        return _merge(connection, version_id, original_filename)
    except Exception as exc:  # noqa: BLE001
        logger.warning("权威字段合并失败，继续按 PDF 抽取结果发布 version %s（%s: %s）",
                       version_id, type(exc).__name__, exc)
        return {}


def _merge(connection, version_id: int, original_filename: str | None) -> dict:
    resume_id = resume_id_from_filename(original_filename)
    if resume_id is None:
        return {}
    data = _authority(resume_id)
    if not data:
        return {}
    summary: dict = {}
    if data["name"]:
        updated = connection.execute(text(
            "UPDATE resume_profile SET name=:name"
            " WHERE version_id=:v AND (name IS NULL OR btrim(name)='')"
        ), {"v": version_id, "name": data["name"]}).rowcount
        if updated:
            summary["name"] = data["name"]
    companies = {_norm(value) for value in connection.execute(
        text("SELECT company FROM resume_work WHERE version_id=:v"), {"v": version_id}
    ).scalars()}
    missing_works = [item for item in data["works"] if _norm(item["company"]) not in companies]
    if missing_works:
        summary["works"] = _insert_work_rows(connection, version_id, missing_works)
    schools = {_norm(value) for value in connection.execute(
        text("SELECT school_raw FROM resume_education WHERE version_id=:v"), {"v": version_id}
    ).scalars()}
    missing_edu = [item for item in data["educations"] if _norm(item["school_raw"]) not in schools]
    if missing_edu:
        summary["educations"] = _insert_education_rows(connection, version_id, missing_edu)
    if summary:
        logger.info("authority merged for version %s: %s", version_id, summary)
    return summary
