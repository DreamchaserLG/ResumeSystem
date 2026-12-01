"""从岗位当前字段生成 FTP 内的 Markdown 说明。"""
from sqlalchemy import text


DESCRIPTION = "岗位说明.md"
GENERATED_HEADER = "<!-- resume-system:job-description -->"
JOB_FIELDS = """j.id,j.title,j.jd,j.requirements,j.required_skills,j.experience_tags,
                j.planned_headcount,j.target_date,j.recruitment_type,j.source_category,
                j.department_id,d.name AS department"""
RECRUITMENT_TYPES = {"social": "社会招聘", "campus": "校园招聘", "internship": "实习招聘", "internal": "内部招聘"}


def load_jobs(connection, job_id=None):
    return connection.execute(text(f"""
        SELECT {JOB_FIELDS}
        FROM job j JOIN department d ON d.id=j.department_id AND d.status='active'
        WHERE NOT j.hidden AND (CAST(:job AS bigint) IS NULL OR j.id=:job)
        ORDER BY d.name,j.title,j.id
    """), {"job": job_id}).mappings().all()


def render(job):
    details = [
        ("所属部门", job["department"]),
        ("招聘类型", RECRUITMENT_TYPES.get(job["recruitment_type"])),
        ("岗位分类", job["source_category"]),
        ("计划招聘", job["planned_headcount"]),
        ("目标日期", job["target_date"]),
    ]
    lines = [GENERATED_HEADER, "", f"# {job['title']}", ""]
    lines.extend(f"- {label}：{value}" for label, value in details if value is not None and value != "")
    for heading, key in (("岗位职责（JD）", "jd"), ("任职要求", "requirements")):
        lines.extend(["", f"## {heading}", "", (job[key] or "").strip() or "未填写"])
    for heading, key in (("必备技能", "required_skills"), ("工作经验", "experience_tags")):
        lines.extend(["", f"## {heading}", ""])
        lines.extend(f"- {entry}" for entry in job[key] or ["未填写"])
    return ("\n".join(lines) + "\n").encode("utf-8")
