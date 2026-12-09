"""134 已解析字段的有损最小投影，保留来源路径及段落。"""
from datetime import date
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import re
from urllib.parse import unquote, urlsplit, quote
from pathlib import PurePosixPath

from app.core.extraction import CONTACT, degree_value, norm
from app.core.moka_name import period, usable, usable_name
from app.parsing.watermark import has_export_watermark


def json_value(value, expected):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return expected()
    return value if isinstance(value, expected) else expected()


def source_id(value):
    return str(value).strip()[:160] if value is not None else ""


def string(value):
    if isinstance(value, str):
        return value.strip()
    return ""


def description(*values):
    parts = []
    for value in values:
        for paragraph in string(value).splitlines():
            paragraph = paragraph.strip()
            if paragraph and paragraph not in parts and not has_export_watermark(paragraph):
                parts.append(paragraph)
    return "\n".join(parts)[:24000] or None


def clean_contact(kind, value):
    value = source_id(value)
    if kind == "phone":
        value = re.sub(r"\D", "", value)
        if len(value) == 13 and value.startswith("86"):
            value = value[2:]
    if kind == "email":
        value = value.casefold()
    return value if CONTACT[kind].fullmatch(value) else ""


def stable_url(value):
    parsed = urlsplit(string(value))
    path = PurePosixPath(unquote(parsed.path))
    if (parsed.netloc not in ("", "10.162.0.134", "10.162.0.134:80")
            or parsed.scheme not in ("", "http") or ".." in path.parts
            or not str(path).startswith("/profile/moka/")):
        raise ValueError("原件 URL 超出已核验的 134 路径")
    return "http://10.162.0.134" + quote(str(path), safe="/")


def nonnegative_int(value):
    try:
        number = Decimal(str(value).strip())
        if number.is_finite() and 0 <= number <= 999999999 and number == int(number):
            return int(number)
    except (ValueError,InvalidOperation):
        pass
    return None


def work_years(value):
    try:
        number = Decimal(str(value).strip())
        if number.is_finite() and 0 <= number <= 999:
            return number.quantize(Decimal("0.01"))
    except (ValueError,InvalidOperation):
        pass
    return None


def salary_values(raw, row):
    lower = nonnegative_int(row.get("expected_salary_min"))
    upper = nonnegative_int(row.get("expected_salary_max"))
    value = re.fullmatch(r"(\d+(?:\.\d+)?)(?:\s*[-–~至]\s*(\d+(?:\.\d+)?))?\s*([kK万])?\s*元?\s*/\s*(年|月|天|日|小时)",raw)
    if value:
        left,right,unit,period = value.groups()
        factor = {"k":1000,"万":10000}.get((unit or "").lower(),1)
        lower = nonnegative_int(Decimal(left)*factor)
        upper = nonnegative_int(Decimal(right or left)*factor)
        if lower is not None and upper is not None and lower <= upper:
            return lower,upper,{"年":"year","月":"month","天":"day","日":"day","小时":"hour"}[period]
    if lower is not None and upper is not None and lower > upper:
        return None,None,None
    return lower,upper,None


def birth(value):
    try:
        parsed = date.fromisoformat(source_id(value)[:10])
        return parsed if date(1900, 1, 1) < parsed <= date.today() else None
    except ValueError:
        return None


def period_values(row):
    left, right = period(row.get("startDate")), period(row.get("endDate"))
    if left and right and left > right:
        return {}
    current = bool(row.get("now") is True or norm(string(row.get("endDate"))) in {"至今", "present", "current"})
    answer = {}
    if left:
        answer.update(start_date=left, start_period_raw=left.strftime("%Y-%m"))
    if right and not current:
        answer.update(end_date=right, end_period_raw=right.strftime("%Y-%m"))
    if current:
        answer.update(is_current=True, end_period_raw="至今")
    return answer


def record_rows(basic, row):
    plans = (
        ("work", "experienceInfo", "work_experience", "company"),
        ("work", "practiceInfo", "", "company"),
        ("education", "educationInfo", "education_experience", "school"),
        ("project", "projectInfo", "", "projectName"),
    )
    for kind, primary, fallback, identity in plans:
        records = json_value(basic.get(primary), list)
        location = f"/basicInfo/{primary}"
        if not records and fallback:
            records = json_value(row.get(fallback), list)
            location = f"/res_resume/{fallback}"
        for offset, item in enumerate(records):
            if not isinstance(item, dict):
                continue
            name = usable(item.get(identity))
            if not name:
                continue
            data = period_values(item)
            if kind == "work":
                data.update(company=name, title=usable(item.get("title") or item.get("position")),
                            description=description(item.get("summary") or item.get("description")),
                            source_department=usable(item.get("department")),
                            reporting_to=usable(item.get("leader")),
                            direct_report_count=nonnegative_int(item.get("underlingNumber")),
                            reason_for_leaving=description(item.get("reasonForLeaving")))
                if primary == "practiceInfo":
                    data["employment_type"] = "internship"
            elif kind == "education":
                data.pop("is_current", None)
                data.update(school_raw=name, major=usable(item.get("speciality") or item.get("major")),
                            degree_level=degree_value(string(item.get("academicDegree") or item.get("degree"))))
            else:
                data.update(project_name=name, role=usable(item.get("title")),
                            description=description(item.get("projectDescription"),item.get("responsibilities")))
            yield kind, data, f"{location}/{offset}"


def snapshot(row):
    raw = json_value(row.get("raw_data"), dict)
    basic = json_value(raw.get("basicInfo"), dict)
    job = json_value(raw.get("jobInfo"), dict)
    education_work = list(record_rows(basic, row))
    if not any(kind == "education" for kind, _, _ in education_work) and (school := usable(row.get("school"))):
        education_work.append(("education", {"school_raw": school, "major": usable(row.get("major")),
                                             "degree_level": degree_value(string(row.get("education")))},
                               "/res_resume/school"))
    values = {}
    for key in ("phone", "email"):
        if value := clean_contact(key,basic.get(key)) or clean_contact(key,row.get(key)):
            values[key] = value
    salary_text = usable(basic.get("aimSalary"))
    salary_min,salary_max,salary_period = salary_values(salary_text or "",row)
    born = birth(basic.get("birthDate") or row.get("birth_date"))
    born_year = born.year if born else nonnegative_int(basic.get("birthYear"))
    if born_year and not 1900 < born_year <= date.today().year:
        born_year = None
    genders = {"male":"male","female":"female","男":"male","女":"female","0":"male","1":"female"}
    gender = next((genders[code] for value in (basic.get("gender"),basic.get("genderCode"),row.get("gender"))
                   if (code:=source_id(value).casefold()) in genders),None)
    return {
        "id": source_id(row.get("resume_id")), "moka_resume_id": source_id(row.get("moka_resume_id")),
        "moka_application_id": source_id(row.get("moka_application_id") or basic.get("applicationId")),
        "candidate_key": source_id(basic.get("candidateId")), "job_id": source_id(row.get("moka_job_id") or job.get("id")),
        "role": usable(job.get("title")), "department_id": source_id(row.get("moka_dept_id")),
        "department": usable(row.get("apply_department")), "job_code": source_id(job.get("mjCode")),
        "name": usable_name(basic.get("name")) or usable_name(row.get("name")), "contacts": values,
        "gender": gender, "birth_date": born, "birth_year": born_year,
        "location": usable(basic.get("aimWorkCity") or row.get("expected_location")),
        "work_years": work_years(row.get("work_years")),
        "summary": description(basic.get("personal") or row.get("self_evaluation")),
        "skills": description(basic.get("skill") or row.get("skills")),
        "records": education_work, "salary_min": salary_min, "salary_max": salary_max,
        "salary_text": salary_text, "salary_period": salary_period,
        "labels": json_value(basic.get("label") or row.get("labels"), list),
        "source_updated": row.get("update_time"), "ingested_at": row.get("create_time"),
        "applied_at": basic.get("appliedAt"), "batch_no": source_id(row.get("sync_batch_no")),
        "source_pending": source_id(row.get("sync_status")) != "1",
        "file_url": string(row.get("file_url")),
        "filename": string(row.get("file_name")),
    }


def payload_hash(profile, digest):
    content = {key:value for key,value in profile.items()
               if key not in {"source_updated","file_url","filename","batch_no","source_pending"}}
    frozen = json.dumps([content, digest],default=str,ensure_ascii=False,sort_keys=True,separators=(",",":"))
    return sha256(frozen.encode()).hexdigest()


def needs_original(profile):
    return not (profile["records"] or profile["skills"] or profile["summary"])
