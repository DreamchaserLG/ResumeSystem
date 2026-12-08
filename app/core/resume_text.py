"""Restore text for reading while keeping evidence fragments and offsets intact."""
import re
import unicodedata

from app.parsing.paragraphs import SUBHEADING, paragraph_start

# Layout sometimes inserts spaces between adjacent CJK characters or punctuation.
_CJK = r"\u3400-\u9fff\uf900-\ufaff"
_LAYOUT_SPACE = re.compile(rf"(?<=[{_CJK}，。！？、；：]) (?=[{_CJK}，。！？、；：（）])")
_DURATION = r"(?:\d+\s*年(?:\s*\d+\s*个月)?|\d+\s*个月|个月)"
_DURATION_TITLE = re.compile(rf"[\[【(（]?\s*{_DURATION}\s*[\]】)）]?")
_DURATION_PREFIX = re.compile(rf"^[\[【(（]?\s*{_DURATION}\s*[\]】)）]\s*")
_COMPANY_METADATA = re.compile(r"^[^|｜\n]{1,85}[|｜][^\n]{1,120}?工作描述\s*[:：]\s*")
_WORK_HEADING = re.compile(r"^工作描述\s*[:：]\s*")
_COMPANY_HEADINGS = frozenset({
    "经历", "工作经历", "工作经验", "任职经历", "工作履历", "职业经历", "实习经历", "创业经历",
    "项目经历", "教育经历", "培训经历", "个人简介", "自我评价", "求职意向",
    "公司", "有限公司", "股份有限公司", "集团", "医院", "公司名称",
    "experience", "workexperience", "employmenthistory", "company",
})


def text_identity(value):
    return "".join(unicodedata.normalize("NFKC", value or "").casefold().split())


def valid_work_company(value):
    """识别被误作公司名的章节名、截断名称和列表正文。"""
    normalized = unicodedata.normalize("NFKC", value or "").strip()
    key = text_identity(normalized).strip(":")
    return bool(key and key not in _COMPANY_HEADINGS
                and not key.startswith(("教育经历", "培训经历"))
                and normalized.count("(") == normalized.count(")")
                and len(re.findall(r"\s[-–—]\s", normalized)) < 2)


def clean_resume_title(value):
    return None if value and _DURATION_TITLE.fullmatch(value.strip()) else value


def clean_resume_prose(parts, *, headers=(), work=False, preserve_breaks=False):
    """清除可确认的字段回声和模板碎片，保留段落起点。"""
    heading_values = {text_identity(value) for value in headers if value}
    seen = set()
    previous = None
    cleaned = []
    for part in parts:
        retained = []
        for line in part.split("\n"):
            if work and line.strip():
                line = _DURATION_PREFIX.sub("", line.lstrip())
                template = _COMPANY_METADATA.match(line)
                if template and re.search(r"\d[\d\s–—~～+\-]*人", template[0]):
                    line = line[template.end():]
                line = _WORK_HEADING.sub("", line)
                if _DURATION_TITLE.fullmatch(line):
                    continue
            identity = text_identity(line)
            if identity and (identity in heading_values or identity == previous or identity in seen):
                continue
            if len(identity) >= 6:
                seen.add(identity)
            if identity:
                previous = identity
            retained.append(line)
        if retained:
            cleaned.append(("\n\n" if preserve_breaks else "\n").join(retained))
    result = join_resume_text(cleaned)
    # 两份相同正文可能合在同一证据片段。
    mid = len(result) // 2
    first, second = result[:mid].strip(), result[mid:].strip()
    return first if len(first) >= 6 and text_identity(first) == text_identity(second) else result


def join_resume_text(parts):
    runs = []
    pending_break = False
    for part in parts:
        for line in part.splitlines():
            line = _LAYOUT_SPACE.sub("", re.sub(r"\s+", " ", line).strip())
            if not line:
                pending_break = bool(runs)
                continue
            if runs:
                previous = runs[-1]
                if pending_break or paragraph_start(line) or SUBHEADING.fullmatch(previous):
                    runs.append("\n")
                elif previous.endswith("\u00ad"):
                    runs[-1] = previous[:-1]
                elif (previous[-1:].isascii() and previous[-1:].isalnum()
                      and line[0].isascii() and line[0].isalnum()):
                    runs.append(" ")
                elif previous[-1:] in ".!?,;" and line[0].isascii() and line[0].isalpha():
                    runs.append(" ")
            runs.append(line)
            pending_break = False
    return "".join(runs)


def source_paragraph_text(value, paragraph_start):
    return "\n" + value if paragraph_start else value
