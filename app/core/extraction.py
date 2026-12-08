"""Deterministic field extraction from M3 spans with version-local evidence."""
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import PurePath
import re
import unicodedata

from app.parsing.paragraphs import LIST_ITEM, SUBHEADING
from app.core.resume_text import valid_work_company

RULE_VERSION = "rules-v10"
PRIVATE_LABEL = (
    r"身份证(?:号|号码)?|证件号码|婚姻状况|婚育(?:情况|状况)?|生育情况|性别|民族|户籍|出生日期|"
    r"联系电话|联系地址|详细地址|家庭住址|通讯地址|住址|地址|电话|手机|邮箱|"
    r"marital status|passport(?: no\.?)?|gender|date of birth|home address|address|phone|email|sex"
)
SENSITIVE = re.compile(
    r"[\w.+-]+@[\w.-]+\.[a-z]{2,}|(?<!\d)1[3-9]\d{9}(?!\d)|(?<!\d)\d{17}[\dXx](?!\d)|"
    rf"(?:{PRIVATE_LABEL})\s*[:：][^|；;\n]*",
    re.I,
)
# A line can hold several labelled fields ("电话：… 邮箱：… 工作年限：…").  A private
# value ends where the next labelled field starts, not at the end of the line.
NEXT_FIELD_LABEL = (
    PRIVATE_LABEL
    + r"|求职意向|应聘岗位|期望职位|期望地点|期望薪资|工作年限|现居地|政治面貌|籍贯|学历|年龄|联系方式"
)
FIELD_BREAK = re.compile(rf"(?:{NEXT_FIELD_LABEL})\s*[:：]", re.I)
PRIVATE_HEAD = re.compile(rf"(?:{PRIVATE_LABEL})\s*[:：]", re.I)
BARE_CONTACT = re.compile(
    r"[\w.+-]+@[\w.-]+\.[a-z]{2,}|(?<!\d)1[3-9]\d{9}(?!\d)|(?<!\d)\d{17}[\dXx](?!\d)",
    re.I,
)
LINE_STOP = re.compile(r"[|；;\n]")
FIELD_SEPARATORS = " \t\u3000,，、;；|/"
CONTACT = {
    "email": re.compile(r"[\w.+-]+@[\w.-]+\.[a-z]{2,}", re.I),
    "phone": re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
}
SECTION = {
    **dict.fromkeys(("基本信息", "个人信息", "profile", "personal information", "contact"), "profile"),
    **dict.fromkeys(("教育经历", "教育背景", "教育", "education", "academic background"), "education"),
    **dict.fromkeys(("工作经历", "工作经验", "职业经历", "work experience", "experience", "employment", "professional experience"), "work"),
    **dict.fromkeys(("实习经历", "实习经验", "internships", "internship"), "internship"),
    **dict.fromkeys(("项目经历", "项目经验", "项目实践", "项目", "projects", "project experience"), "project"),
    **dict.fromkeys(("技能", "专业技能", "技术栈", "skills", "technical skills"), "skill"),
    **dict.fromkeys(("求职意向", "个人总结", "个人简介", "个人优势", "自我评价", "summary", "objective"), "summary"),
    **dict.fromkeys(("补充信息", "其他", "证书", "证书与资质", "语言能力", "获奖经历", "论文与出版物", "专利", "志愿服务", "additional information", "certifications"), "other"),
}
# 中文模板常用字间距排版（"姓    名：潘洁"、"工 作 经 历"），norm 只把空白压成单空格；
# 无空格索引让这类压缩空格标签/节标题仍能命中（英文键带空格的先命中原表，不冲突）。
SECTION_TIGHT = {key.replace(" ", ""): value for key, value in SECTION.items()}
LABELS = {
    "求职岗位": "profile.target_role", "应聘岗位": "profile.target_role", "期望职位": "profile.target_role", "应聘职位": "profile.target_role",
    "目标岗位": "profile.target_role", "desired position": "profile.target_role",
    "target role": "profile.target_role", "姓名": "profile.name", "name": "profile.name", "现居地": "profile.city", "城市": "profile.city",
    "location": "profile.city", "city": "profile.city", "学校": "education.school_raw",
    "院校": "education.school_raw", "school": "education.school_raw", "institution": "education.school_raw",
    "学历": "education.degree_level", "学位": "education.degree_level", "degree": "education.degree_level",
    "专业": "education.major", "major": "education.major", "公司": "work.company", "company": "work.company",
    "雇主": "work.company", "岗位": "work.title", "职位": "work.title", "position": "work.title", "title": "work.title",
    "工作性质": "work.employment_type", "项目名称": "project.project_name", "项目": "project.project_name",
    "project": "project.project_name", "角色": "project.role", "担任角色": "project.role", "role": "project.role",
    "个人总结": "profile.summary", "职责": "work.description", "描述": "work.description", "成果": "work.description",
    "description": "work.description", "时间": "period", "起止时间": "period", "dates": "period",
    "技能": "skill.name", "skills": "skill.name", "技术栈": "skill.name",
}
TIGHT_LABELS = {key.replace(" ", ""): value for key, value in LABELS.items()}
# Headings indicate where to look for skills; they do not assign capabilities by themselves.
SKILL_HEADERS = set(map(str.casefold, (
    "技能", "技术栈", "专业技能", "核心能力", "职业技能", "后端技能", "后端框架", "前端技能", "前端框架",
    "中间件", "数据库", "工具", "工程工具", "工程部署", "部署运维", "工具栈", "开发工具",
    "实验技术", "仪器平台", "人力资源技能", "skills", "technologies", "technical skills", "stack",
)))
LANGUAGE_HEADERS = {
    "编程语言", "主要编程语言", "主编程语言", "主开发语言", "主语言", "开发语言", "常用语言",
    "programming languages", "programming language", "primary language", "primary programming language",
}
PRIMARY_LANGUAGE = re.compile(r"主(?:要)?(?:编程|开发)?语言|主力|\b(?:primary|main)\b", re.I)

DEGREES = {
    "phd": r"博士|\bph\.?d\.?\b|doctorate", "master": r"硕士|\bmaster(?:['’]s)?\b|\b(?:mba|msc|meng|mphil|m\.s|m\.sc)\b",
    "bachelor": r"本科|学士|\bbachelor(?:['’]s)?\b|\b(?:bsc|beng)\b", "associate": r"大专|专科|\bassociate\b",
    "high_school": r"高中|high school", "other": r"^其他$|^other$",
}
DATE = r"(?:19|20)\d{2}(?:(?:[./年-](?:0?[1-9]|1[0-2]))(?:[./月-](?:0?[1-9]|[12]\d|3[01])日?|月)?)?(?!\d)"
PERIOD = re.compile(rf"({DATE})\s*(?:[-–—~～]|\bto\b|至|到)\s*({DATE}|至今|今|现在|present|current)", re.I)
PAIR = re.compile(r"^\s*([^:：|]{1,25})[:：]\s*(.+?)\s*$")
TABLE_PAIR = re.compile(r"^\s*([^:：|\n]{1,25}) \| ([^|\n]+?)\s*$")
EDUCATION_FORM_LABELS = {"学校", "院校", "学历", "学位", "专业"}
TENURE = r"\d+\s*(?:年(?:\s*\d+\s*个月)?|个月)"
TITLE_TENURE = re.compile(rf"\s*[\[（(]\s*{TENURE}\s*[\]）)]$")
ONLY_TENURE = re.compile(TENURE)
PART = re.compile(r"[^|；;\n]+")
PROJECT_LINE = re.compile(r"[^\n]+")
NARRATIVE_FIELDS = {
    "work": "work.description", "project": "project.description", "summary": "profile.summary",
    "skill": "skill.description", "other": "source.unassigned",
}
ALLOWED_LABEL = re.compile(r"^[\w\u3400-\u9fff ._-]{1,25}$")
ORG = re.compile(r"有限公司|集团|研究院|\b(?:inc\.?|corp\.?|ltd\.?)\b", re.I)
ORG_END = re.compile(r"(?:公司|集团(?:总部)?|研究院|研究所|事务所|银行|医院|中心|"
                     r"\b(?:inc\.?|corp\.?|ltd\.?|llc|limited|group|gmbh|plc))$", re.I)
ROLE_SPLIT = re.compile(r"\s+[·•|–—]\s+|\s{2,}|\t+")
WORK_HEADER_LINE = re.compile(r"[\u3400-\u9fffA-Za-z0-9（）()·&＆ .-]{2,40}")
PROSE_START = re.compile(
    r"^(?:全面|主要|独立|长期|先后|曾在|参与|负责|协助|主导|带领|担任|对接|推动|"
    r"规划|通过|根据|作为|管理|推进|组织|执行|跟进|以及|及其|并|与)"
    r"|\b(?:responsible|led|managed|developed|worked|supported|partnered)\b", re.I
)
SCHOOL = re.compile(r"大学|学院|\b(?:university|college|institute)\b", re.I)
HAN_NAME = re.compile(r"[\u3400-\u9fff](?:[^\S\n]*[\u3400-\u9fff]){1,3}")
STACKED_NAME = re.compile(r"[\u3400-\u9fff](?:[^\S\n]*\n[^\S\n]*[\u3400-\u9fff]){1,3}")
LATIN_NAME = re.compile(r"[A-Z][a-z]+(?: [A-Z][a-z]+){1,3}")
RESUME_TITLES = {"简历", "个人简历", "求职简历", "演示简历", "resume", "curriculum vitae", "cv"}
UNKNOWN_NAMES = {*RESUME_TITLES, "候选人", "未命名", "未知", "某某", "匿名", "应聘者", "待识别"}


def norm(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def sensitive_regions(value: str) -> list[tuple[int, int]]:
    """Return (start, end) of the private *values* inside one line, left to right.

    The label itself is not private, so "电话：13800000000　工作年限：20 年" yields the
    eleven digits only.  Without this trim one label swallowed the rest of the line,
    which hid "工作年限" and painted a full-width grey band over the resume header.
    """
    spans: list[tuple[int, int]] = []
    for head in PRIVATE_HEAD.finditer(value):
        start = head.end()
        stop = len(value)
        if (nxt := FIELD_BREAK.search(value, start)) and nxt.start() < stop:
            stop = nxt.start()
        if (sep := LINE_STOP.search(value, start)) and sep.start() < stop:
            stop = sep.start()
        end = stop
        while end > start and value[end - 1] in FIELD_SEPARATORS:
            end -= 1
        if end > start:
            spans.append((start, end))
    spans.extend((token.start(), token.end()) for token in BARE_CONTACT.finditer(value))
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def masked(value: str) -> str:
    # Preserve original Unicode offsets used by evidence links.
    out = []
    cursor = 0
    for start, end in sensitive_regions(value):
        out.append(value[cursor:start])
        out.append("█" * (end - start))
        cursor = end
    out.append(value[cursor:])
    return "".join(out)


PRIVATE_LABELS = {
    **dict.fromkeys(("性别", "gender", "sex"), "gender"),
    **dict.fromkeys(("地址", "详细地址", "联系地址", "家庭住址", "通讯地址", "住址", "home address", "address"), "address"),
}
PRIVATE_TIGHT = {key.replace(" ", ""): value for key, value in PRIVATE_LABELS.items()}
GENDERS = {"男": "male", "男性": "male", "女": "female", "女性": "female",
           "male": "male", "female": "female", "nonbinary": "other", "non-binary": "other", "非二元": "other"}
GENDER_LABEL = re.compile(r"(?<![\w])(?:gender|sex)\s*[:：]?\s*(male|female|non[ -]?binary)(?![a-z])|"
                          r"性别\s*[:：]?\s*(男性|女性|男|女|非二元)(?![\u3400-\u9fff])", re.I)


def private_card_fields(document, allowed):
    values = {}
    for span in document.spans:
        if span.ocr_confidence is not None and span.ocr_confidence < .90:
            continue
        if "gender" in allowed:
            for match in GENDER_LABEL.finditer(span.raw_text or ""):
                gender = GENDERS.get(norm(match[1] or match[2]).replace("non binary","nonbinary"))
                if gender:
                    values.setdefault("gender", set()).add(gender)
        if span.is_sensitive:
            continue
        for fragment in PART.findall(span.raw_text or ""):
            match = PAIR.fullmatch(fragment)
            if not match:
                continue
            kind = PRIVATE_LABELS.get(label := norm(match[1])) or PRIVATE_TIGHT.get(label.replace(" ", ""))
            if kind not in allowed:
                continue
            raw = match[2].strip()
            value = GENDERS.get(norm(raw)) if kind == "gender" else raw if len(raw) <= 250 and masked(raw) == raw else None
            if value:
                values.setdefault(kind, set()).add(value)
    return {kind: next(iter(matches)) for kind, matches in values.items() if len(matches) == 1}


def parse_period(value: str):
    hit = PERIOD.search(norm(value))
    if not hit:
        return None
    start, end = hit.groups()
    current = end in {"至今", "今", "现在", "present", "current"}

    def calendar(raw):
        parts = [int(item) for item in re.findall(r"\d+", raw)]
        if len(parts) < 2:
            return None
        return date(parts[0], parts[1], parts[2] if len(parts) == 3 else 1)

    try:
        first, last = calendar(start), None if current else calendar(end)
    except ValueError:
        return None
    if first and last and first > last or not current and int(start[:4]) > int(end[:4]):
        return None
    return {"start_period_raw": start, "end_period_raw": end, "start_date": first, "end_date": last, "is_current": current}


def degree_value(value: str) -> str | None:
    value = norm(value)
    return next((key for key, pattern in DEGREES.items() if key == value or re.search(pattern, value)), None)


@dataclass(frozen=True)
class Source:
    span: int
    start: int
    end: int
    value: str
    confidence: float | None
    paragraph_start: bool = False


@dataclass
class Record:
    kind: str
    fields: dict = field(default_factory=dict)
    sources: dict[str, list[Source]] = field(default_factory=lambda: defaultdict(list))
    issues: dict[str, tuple[str, int | None]] = field(default_factory=dict)
    parent: "Record | None" = None
    heuristic: set[str] = field(default_factory=set)

    def add(self, key, value, source):
        if source.confidence is not None and source.confidence < .90:
            self.issues[key] = ("low_confidence", source.span)
            if source.confidence < .75 and key not in NARRATIVE_FIELDS.values():
                return
        if key in self.fields and self.fields[key] != value and key not in NARRATIVE_FIELDS.values():
            self.issues[key] = ("conflict", source.span)
            self.sources[key].append(source)
            return
        self.fields[key] = value
        self.sources[key].append(source)


def _source(span, start, end):
    return Source(span.span_no, start, end, span.raw_text[start:end], span.ocr_confidence,
                  start in span.locator.get("paragraph_starts", ())
                  or start == 0 and "docx_para" in span.locator)


def _name_evidence(document):
    # 文件名仅用于定位原文。缺少正文证据时不把文件名写成姓名。
    stem = PurePath(document.meta.get("original_filename") or "").stem
    prefix = re.fullmatch(r"(.+?)_(?:[0-9]{8,14}(?:_[0-9]+)?|[0-9]{1,7})", stem)
    name = prefix[1].strip() if prefix else ""
    han = bool(re.fullmatch(r"[㐀-鿿][㐀-鿿· \t]{0,6}[㐀-鿿]", name))
    latin = re.fullmatch(r"[A-Za-z][A-Za-z.\x27-]+(?:[ \t]+[A-Za-z][A-Za-z.\x27-]+){1,3}", name)
    if norm(name) in UNKNOWN_NAMES or not (han or latin):
        return None

    normalized = "".join(name.split()) if han else " ".join(name.split())
    parts = list(normalized) if han else normalized.split()
    candidate = re.compile(r"[^\S\n]*".join(map(re.escape, parts)) if han
                           else r"(?<![a-z])" + r"[^\S\n]+".join(map(re.escape, parts)) + r"(?![a-z])",
                           re.I)
    header = [span for span in document.spans if span.span_kind != "photo" and span.locator.get("page", 1) == 1]
    for span in header[:16]:
        if span.is_sensitive or not span.raw_text or span.ocr_confidence is not None and span.ocr_confidence < .75:
            continue
        if match := candidate.search(span.raw_text):
            value = "".join(match[0].split()) if han else " ".join(match[0].split())
            return value, _source(span, match.start(), match.end())
    return None


def _education_form_pair(span, value):
    if "docx_table" not in span.locator:
        return None
    pair = TABLE_PAIR.fullmatch(value)
    if pair and norm(pair[1]) in EDUCATION_FORM_LABELS and norm(pair[2]) not in LABELS:
        return pair
    return None


def _line_parts(span, aliases):
    for line in PROJECT_LINE.finditer(span.raw_text or ""):
        value = line[0]
        pair = PAIR.fullmatch(value)
        head = norm(pair[1]) if pair else ""
        packed = re.search(r"[|；;]\s*([^:：|；;\n]{1,25})[:：]", value)
        tail = norm(packed[1]) if packed else ""
        labelled = (head in LABELS or head.replace(" ", "") in TIGHT_LABELS or head in aliases) and packed and (
            tail in LABELS or tail.replace(" ", "") in TIGHT_LABELS or tail in aliases
        )
        split = (span.span_kind == "table" or labelled) and not _education_form_pair(span, value)
        parts = PART.finditer(value) if split else (line,)
        base = line.start() if split else 0
        for part in parts:
            raw = part[0].strip()
            if raw and raw.strip("█ "):
                start = base + part.start() + len(part[0]) - len(part[0].lstrip())
                yield _source(span, start, start + len(raw))


def _work_header(value, *, dated=False):
    """Return the company and optional role ranges of a header-shaped line."""
    if not value or len(value) > 100 or LIST_ITEM.match(value) or PROSE_START.search(value):
        return None
    separator = ROLE_SPLIT.search(value)
    company = value[:separator.start()].strip() if separator else value
    if (len(company) > 55 or re.search(r"[:：。；;!?！？]", company)
            or re.search(r"[,，、]", re.sub(r", (?=(?:inc|corp|ltd|llc)\b)", " ", company, flags=re.I))
            or not (ORG_END.search(company) or dated and ORG.search(company))):
        return None
    role = value[separator.end():].strip() if separator else ""
    if role and (len(role) > 45 or re.search(r"[:：。；;!?！？]", role) or PROSE_START.search(role)):
        return None
    return (0, len(company)), (value.rfind(role), len(value)) if role else None


def _stacked_work_period(lines):
    if not 2 <= len(lines) <= 4:
        return None
    company = lines[0].value
    if len(company) < 5 or not re.search(r"[\u3400-\u9fff]", company):
        return None
    date_line = TITLE_TENURE.sub("", norm(lines[-1].value))
    if PERIOD.fullmatch(date_line) and all(
        WORK_HEADER_LINE.fullmatch(line.value) and not PROSE_START.match(line.value)
        and not LIST_ITEM.match(line.value) and not SUBHEADING.match(line.value)
        for line in lines[:-1]
    ):
        return parse_period(date_line)
    return None


def _add_work_header(record, span, start, header):
    for key, part in zip(("work.company", "work.title"), header):
        if part is not None:
            source = _source(span, start + part[0], start + part[1])
            record.add(key, source.value, source)


def _segment_line(span, line, match, group):
    return _source(span, line.start + match.start(group), line.start + match.end(group))


def _education_header(value, schools):
    """Split school and degree when both are printed on one heading line."""
    if norm(value) in schools:
        return (0, len(value)), None
    for separator in re.finditer(r"[\s|·,，/—–]+|(?=[（(])", value):
        head = value[:separator.start()]
        tail_start = separator.end()
        tail = value[tail_start:]
        if not head or not tail:
            continue
        if norm(head) in schools or (SCHOOL.search(head) and re.search(r"(?:大学|学院)$", head)):
            if degree_value(tail) and len(tail) <= 50:
                return (0, len(head)), (tail_start, len(value))
    return None


def _merge_repeated_work(records):
    """归并同一任职的重复页，保留真实换岗及原始证据范围。"""
    result = []
    work_by_identity = {}
    replaced = {}
    skills = {}
    for record in records:
        if record.kind == "work":
            company = record.fields.get("work.company")
            period = record.fields.get("work.period")
            if company and not valid_work_company(company):
                sources = record.sources["work.company"]
                record.issues["work.company"] = ("pending_review",sources[0].span if sources else None)
                record.fields.pop("work.company")
            elif company and period:
                identity = (norm(company), period["start_date"] or period["start_period_raw"],
                            period["end_date"] or period["end_period_raw"], period["is_current"],
                            norm(record.fields.get("work.title", "")), record.fields.get("work.employment_type"))
                if previous := work_by_identity.get(identity):
                    replaced[id(record)] = previous
                    for key, sources in record.sources.items():
                        previous.sources[key].extend(sources)
                    for key, value in record.fields.items():
                        previous.fields.setdefault(key, value)
                    for key, issue in record.issues.items():
                        previous.issues.setdefault(key, issue)
                    continue
                work_by_identity[identity] = record
        elif record.kind == "skill" and id(record.parent) in replaced:
            record.parent = replaced[id(record.parent)]
            skill_key = id(record.parent), record.fields.get("skill.name")
            if skill_key[1] is not None and (previous := skills.get(skill_key)):
                previous.sources["skill.name"].extend(record.sources["skill.name"])
                if record.fields.get("language_priority", 4) < previous.fields.get("language_priority", 4):
                    previous.fields["language_priority"] = record.fields["language_priority"]
                continue
            skills[skill_key] = record
        elif record.kind == "skill" and record.parent is not None:
            skills[id(record.parent), record.fields.get("skill.name")] = record
        result.append(record)
    return result


def extract_document(document, aliases, skills, schools, programming_languages=frozenset()):
    """Return ordered records. Span numbering is inherited from the parser."""
    profile = Record("profile")
    records = [profile]
    current = profile
    section = "profile"
    seen_skills = {}
    contacts = {}
    # Prefer longer overlapping aliases (e.g. qPCR over PCR, C++ over C).
    skill_patterns = [
        (alias, skill_id, re.compile(r"(?<![a-z0-9_])" + re.escape(alias) + r"(?![a-z0-9_])", re.I))
        for alias, skill_id in sorted(skills.items(), key=lambda entry: -len(entry[0])) if alias
    ]
    for span in document.spans:
        if span.span_kind == "photo":
            profile.add("profile.photo_present", True, Source(span.span_no, 0, 0, "", None))
            continue
        raw = span.raw_text or ""
        for key, pattern in CONTACT.items():
            if span.is_sensitive:
                continue
            for hit in pattern.finditer(raw):
                source = _source(span, hit.start(), hit.end())
                identity = key, hit[0]
                field_key = f"contact.{key}"
                if identity in contacts:
                    previous = contacts[identity]
                    previous.sources[field_key].append(source)
                    if source.confidence is None or source.confidence >= .90:
                        previous.issues.pop(field_key, None)
                    continue
                contact = Record("contact")
                contact.add(field_key, hit[0], source)
                if field_key in contact.fields:
                    contacts[identity] = contact
                records.append(contact)
        safe = masked(raw)
        span.raw_text = safe if span.raw_text is not None else None
        if span.is_sensitive or not safe.strip("█ \n\t"):
            span.is_sensitive = True
            continue
        # Some PDF templates place one glyph per visual line in a single name heading.
        # Keep the whole source range as evidence and normalize only the stored name.
        heading_text = safe.strip()
        if (span.span_kind == "heading" and span.extraction_method != "ocr"
                and current is profile and "profile.name" not in profile.fields
                and "\n" in heading_text and span.locator.get("page", 1) == 1
                and "".join(heading_text.split()) not in UNKNOWN_NAMES
                and STACKED_NAME.fullmatch(heading_text)):
            start = len(safe) - len(safe.lstrip())
            profile.add("profile.name", "".join(heading_text.split()), _source(span, start, start + len(heading_text)))
            profile.heuristic.add("profile.name")
            continue
        block_lines = list(_line_parts(span, aliases))
        # PDF text blocks can group columns of one row as separate short lines:
        # date range, project name and role. Recognize that shape before free text.
        if section == "project" and 2 <= len(block_lines) <= 3:
            date_line, name_line, *role_lines = block_lines
            date_value = parse_period(date_line.value)
            if (date_value and PERIOD.fullmatch(norm(date_line.value)) and len(name_line.value) <= 80
                    and not re.search(r"[:：。；█]", name_line.value)
                    and all(len(role.value) <= 30 and not re.search(r"[:：。；█]", role.value) for role in role_lines)):
                if current.kind != "project" or current.fields or current.sources:
                    current = Record("project")
                    records.append(current)
                current.add("project.period", date_value, date_line)
                current.add("project.project_name", name_line.value, name_line)
                if role_lines:
                    current.add("project.role", role_lines[0].value, role_lines[0])
                continue
        for line_index, line in enumerate(block_lines):
            text = line.value
            normalized_heading = norm(text.rstrip("：:"))
            if normalized_heading in RESUME_TITLES or normalized_heading.replace(" ", "") in RESUME_TITLES:
                continue
            heading = SECTION.get(normalized_heading) or SECTION_TIGHT.get(normalized_heading.replace(" ", ""))
            if section == "project" and normalized_heading == "技术栈":
                current.add("project.description", text, line)
                continue
            if heading:
                if heading == section and heading in {"work", "internship"} and current.kind == "work":
                    # 跨页重复的工作经历标题继续同一段，新公司或新起止时间仍触发分段。
                    continue
                section = heading
                current = profile if section == "profile" else Record("work" if section == "internship" else section)
                if current is not profile:
                    records.append(current)
                continue
            pair = PAIR.fullmatch(text) or _education_form_pair(span, text)
            heading_key = norm(pair[1]) if pair else ""
            tight_key = heading_key.replace(" ", "")
            key = aliases.get(heading_key) or LABELS.get(heading_key) or TIGHT_LABELS.get(tight_key)
            section_hint = SECTION.get(heading_key) or SECTION_TIGHT.get(tight_key)
            if heading_key != "求职意向" and section_hint == "summary":
                key = "profile.summary"
                if current.kind != "summary":
                    current = Record("summary")
                    records.append(current)
                section = "summary"
            narrative = NARRATIVE_FIELDS.get(current.kind)
            if "█" in text:
                if narrative and key in (None, "work.description", "project.description", "profile.summary", "skill.name"):
                    current.add(narrative, text, line)
                continue
            if current.kind in {"work", "project"} and SUBHEADING.match(text):
                key = narrative
            if section == "project" and key == "work.description":
                key = "project.description"
            language_line = heading_key in LANGUAGE_HEADERS
            if language_line or heading_key in SKILL_HEADERS or section == "skill" and key is None and pair:
                key = "skill.name"
            source = _segment_line(span, line, pair, 2) if pair else line
            value = source.value
            if pair and norm(pair[1]) in {"求职意向", "期望职业", "期望岗位"} and len(value) <= 50 and not re.search(r"[。!?！？]", value):
                key = "profile.target_role"
            work_header = None
            work_hit = PERIOD.search(value) if current.kind == "work" and not pair else None
            if work_hit:
                before = value[:work_hit.start()].strip(" –—-|·")
                after = TITLE_TENURE.sub("", value[work_hit.end():]).strip(" –—-|·")
                header_text = before or after
                work_header = _work_header(header_text, dated=True) if not (before and after) else None
                if before and after and (company := _work_header(before, dated=True)) and company[1] is None:
                    # 日期可以印在公司和岗位之间。岗位仍从独立的原文范围取证。
                    if len(after) <= 45 and not re.search(r"[:：。；;!?！？]", after) and not PROSE_START.search(after):
                        role_at = value.rfind(after) - value.find(before)
                        work_header = company[0], (role_at, role_at + len(after))
                if not header_text or work_header:
                    period = parse_period(value)
                else:
                    period = None
                    work_hit = None
            else:
                period = parse_period(value) if (
                    section == "education" or key == "period"
                    or section == "project" and not pair and PERIOD.fullmatch(norm(value))
                ) else None
            if section == "education" and not period and (key == "education.school_raw" or not pair):
                header = _education_header(value, schools)
                if header:
                    school_range, degree_range = header
                    school_src = _source(span, source.start + school_range[0], source.start + school_range[1])
                    if "education.school_raw" in current.fields and current.fields["education.school_raw"] != school_src.value:
                        current = Record("education")
                        records.append(current)
                    current.add("education.school_raw", school_src.value, school_src)
                    if degree_range:
                        degree_src = _source(span, source.start + degree_range[0], source.start + degree_range[1])
                        current.add("education.degree_level", degree_value(degree_src.value), degree_src)
                    continue
            if key is None and not pair and section == "education" and not period:
                if SCHOOL.search(value):
                    key = "education.school_raw"
                elif degree_value(value):
                    key = "education.degree_level"
            if key is None and not pair and current.kind == "work" and not period:
                header = _work_header(value)
                if header:
                    if "work.company" in current.fields and current.fields["work.company"] != value[:header[0][1]]:
                        current = Record("work")
                        records.append(current)
                    _add_work_header(current, span, line.start, header)
                    continue
                previous_period = current.fields.get("work.period")
                previous_company = current.fields.get("work.company")
                if (not current.sources or line_index == 0 and (previous_period or previous_company)) and (
                    header_period := _stacked_work_period(block_lines[line_index:])
                ):
                    if ((previous_period and previous_period != header_period)
                            or (previous_company and previous_company != value)):
                        current = Record("work")
                        records.append(current)
                    current.add("work.company", value, source)
                    continue
            if key is None and not pair and section == "project" and not current.fields and not period:
                key = "project.project_name"
            if key and key.startswith(("work.", "education.", "project.")):
                expected = key.split(".")[0]
                if current.kind != expected:
                    current = Record(expected)
                    records.append(current)
                    section = expected
                if key in {"work.company", "education.school_raw", "project.project_name"} and key in current.fields and current.fields[key] != value:
                    current = Record(expected)
                    records.append(current)
            if period and current.kind in {"work", "project", "education"}:
                period_key = f"{current.kind}.period"
                if work_header:
                    header_at = text.find(header_text)
                    start, end = work_header[0]
                    company = text[header_at + start:header_at + end]
                if ((period_key in current.fields and current.fields[period_key] != period)
                        or (work_header and "work.company" in current.fields and current.fields["work.company"] != company)):
                    current = Record(current.kind)
                    records.append(current)
                hit = work_hit or PERIOD.search(text)
                evidence = _segment_line(span, line, hit, 0) if hit else source
                current.add(period_key, period, evidence)
                if section == "internship":
                    current.add("work.employment_type", "internship", evidence)
                if work_header:
                    _add_work_header(current, span, line.start + header_at, work_header)
                if key in (None, "period"):
                    tail = text[hit.end():].strip(" –—-|") if hit else ""
                    if tail and current.kind == "education":
                        header = _education_header(tail, schools)
                        if header:
                            at = text.rfind(tail)
                            school_range, degree_range = header
                            school_src = _source(span, line.start + at + school_range[0], line.start + at + school_range[1])
                            current.add("education.school_raw", school_src.value, school_src)
                            if degree_range:
                                degree_src = _source(span, line.start + at + degree_range[0], line.start + at + degree_range[1])
                                current.add("education.degree_level", degree_value(degree_src.value), degree_src)
                        else:
                            head = re.split(r"\s{2,}|\s+[·|]\s+", tail, maxsplit=1)[0]
                            at = text.rfind(head)
                            if SCHOOL.search(head):
                                current.add("education.school_raw", head, _source(span, line.start + at, line.start + at + len(head)))
                    continue
            if key == "period":
                current.issues[f"{current.kind}.period"] = ("pending_review", source.span)
                continue
            if key == "education.degree_level":
                value = degree_value(value)
                if value is None:
                    current.issues[key] = ("pending_review", source.span)
                    continue
            if key == "work.employment_type":
                value = next((target for raw_type, target in {
                    "实习": "internship", "全职": "full_time", "兼职": "part_time", "合同": "contract",
                    "intern": "internship", "full-time": "full_time", "part-time": "part_time",
                }.items() if raw_type in norm(value)), None)
                if value is None:
                    current.issues[key] = ("pending_review", source.span)
                    continue
            if (pair and key not in LABELS.values() and ALLOWED_LABEL.fullmatch(pair[1].strip())
                    and current.kind not in {"project", "skill", "other"}
                    and not (PROSE_START.search(text) or LIST_ITEM.match(text))):
                extra = Record("extension")
                label = pair[1].strip()
                inferred = "quantity" if re.fullmatch(r"\d+(?:\.\d+)?\s*[\w¥￥]+", value) else "unknown"
                extra.fields["extension"] = (key, label, {"raw": value, "type": inferred, "confidence": source.confidence, "extractor": RULE_VERSION})
                extra.sources["extension"].append(source)
                records.append(extra)
                if not narrative:
                    continue
            if current.kind in {"skill", "other"} and key in {None, "skill.name"}:
                current.add(narrative, text, line)
            elif key == "profile.summary":
                current.add(key, text if current.kind == "summary" else value, line if current.kind == "summary" else source)
            elif key and key.startswith("profile."):
                if key == "profile.name" and (norm(value) in UNKNOWN_NAMES or "".join(value.split()) in UNKNOWN_NAMES):
                    continue
                if key == "profile.name" and profile.fields.get(key) and key in profile.heuristic:
                    profile.fields.pop(key)
                    profile.sources.pop(key, None)
                    profile.issues.pop(key, None)
                    profile.heuristic.discard(key)
                profile.add(key, "".join(value.split()) if key == "profile.name" and HAN_NAME.fullmatch(value) else value, source)
            elif current.kind in {"work", "project", "summary"} and (
                key in {None, "profile.summary", "work.description", "project.description", "skill.name"}
                or SUBHEADING.match(text)
            ):
                # 保留叙述标签和整行正文，技能证据仍使用精确词语范围。
                current.add(NARRATIVE_FIELDS[current.kind], text, line)
            elif key and key in LABELS.values() and key not in {"skill.name", "period"}:
                current.add(key, value, source)
            elif (not pair and span.span_kind == "heading" and span.extraction_method != "ocr"
                  and current is profile and not profile.fields.get("profile.name")
                  and norm(value) not in UNKNOWN_NAMES and "".join(value.split()) not in UNKNOWN_NAMES
                  and (HAN_NAME.fullmatch(value) or LATIN_NAME.fullmatch(value))):
                profile.add("profile.name", "".join(value.split()) if HAN_NAME.fullmatch(value) else value, source)
                profile.heuristic.add("profile.name")
            if current.kind in {"work", "project", "skill"} or key == "skill.name":
                parent = current if current.kind in {"work", "project"} else None
                claimed = []
                matches = []
                for alias, skill_id, pattern in skill_patterns:
                    is_language = skill_id in programming_languages
                    if alias in {"c", "r"} and not (language_line or current.kind == "skill" or key == "skill.name"):
                        continue
                    if language_line and not is_language:
                        continue
                    for match in pattern.finditer(value):
                        if alias in {"c", "r"} and not match[0].isupper():
                            continue
                        if alias == "go" and match[0] != "Go" and key != "skill.name" and current.kind != "skill":
                            continue
                        if any(match.start() < end and start < match.end() for start, end in claimed):
                            continue
                        claimed.append(match.span())
                        priority = None
                        if is_language:
                            suffix = value[match.end():]
                            annotation = re.match(r"\s*[（(]([^）)]{1,45})[）)]", suffix)
                            primary = ((annotation and PRIMARY_LANGUAGE.search(annotation[1]))
                                       or heading_key in {"主语言", "主开发语言", "主编程语言", "primary language", "primary programming language"})
                            priority = 1 if primary else 2 if language_line else 3
                        matches.append((match.start(), match.end(), skill_id, priority))
                for start, end, skill_id, priority in sorted(matches):
                    identity = id(parent), skill_id
                    record = seen_skills.get(identity)
                    skill_source = _source(span, source.start + start, source.start + end)
                    if record is None:
                        record = Record("skill", parent=parent)
                        records.append(record)
                    old_priority = record.fields.get("language_priority", 4)
                    if not record.fields or (priority is not None and priority < old_priority):
                        if priority is not None and (skill_source.confidence is None or skill_source.confidence >= .90):
                            record.fields["language_priority"] = priority
                        if not record.fields or skill_source.confidence is None or skill_source.confidence >= .90:
                            record.add("skill.name", skill_id, skill_source)
                    if "skill.name" in record.fields:
                        seen_skills[identity] = record
    records = _merge_repeated_work(records)
    for record in records:
        if record.kind == "work":
            seen = set()
            retained = []
            for evidence in record.sources.get("work.description", ()):
                key = "".join(norm(evidence.value).split())
                if len(key) >= 6 and key in seen:
                    continue
                seen.add(key)
                retained.append(evidence)
            if retained:
                record.sources["work.description"] = retained
            _validate_work_title(record)
        if "education.school_raw" in record.fields:
            matches = schools.get(norm(record.fields["education.school_raw"]), ())
            if len(matches) == 1:
                record.fields["school_id"] = next(iter(matches))
            elif len(matches) > 1:
                record.issues["education.school_raw"] = ("ambiguous_school", record.sources["education.school_raw"][0].span)
        if record.kind in {"work", "project", "education"}:
            required = {"work": ("work.company", "work.period"), "project": ("project.project_name",),
                        "education": ("education.school_raw", "education.degree_level")}[record.kind]
            if record.fields or record.issues:
                for key in required:
                    if key not in record.fields and key not in record.issues:
                        record.issues[key] = ("not_found", None)
    key = "profile.name"
    if key not in profile.fields or key in profile.heuristic:
        evidence = _name_evidence(document)
        if evidence is not None:
            profile.fields.pop(key, None)
            profile.sources.pop(key, None)
            profile.issues.pop(key, None)
            profile.add(key, *evidence)
    if key not in profile.fields:
        profile.issues.setdefault(key, ("not_found", None))
    return [record for record in records if record.fields or record.issues]


def _validate_work_title(record):
    key = "work.title"
    title = record.fields.get(key)
    if not title or key in record.issues:
        return
    sources = record.sources[key]
    suffix = TITLE_TENURE.search(title)
    if ONLY_TENURE.fullmatch(title) or suffix and suffix.start() == 0:
        record.issues[key] = ("pending_review", sources[0].span)
        del record.fields[key]
    elif suffix and all(source.value == title for source in sources):
        value = title[:suffix.start()]
        record.fields[key] = value
        record.sources[key] = [replace(source, value=value, end=source.start + len(value)) for source in sources]
