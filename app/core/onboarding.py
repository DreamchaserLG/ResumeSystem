"""根据文件服务器的原始目录层级识别入职月份。"""
from datetime import date, datetime
import re
import unicodedata
from zoneinfo import ZoneInfo


MONTH_PATTERN = r"^[1-9][0-9]{3}-(0[1-9]|1[0-2])$"
YEAR_OR_DATE = re.compile(r"([1-9][0-9]{3})(?:\s*[-./年]\s*([0-9]{1,2})\s*月?|年)?")
MONTH = re.compile(r"([0-9]{1,2})\s*月?")
ARCHIVE_YEAR = re.compile(r"([1-9][0-9]{3})年?入职(?:人员)?")
ARCHIVE_ROOT = "入职人员"
ARCHIVE_FIRST_YEAR = 2000
ARCHIVE_MONTH = re.compile(r"(0?[1-9]|1[0-2])月")

# 归档简历的月份以 FTP 文件路径为准，普通人才沿用确认的月份。
TALENT_ONBOARDED_MONTH_SQL = f"""CASE
    WHEN t.onboarding_source_path IS NULL THEN t.onboarded_month
    WHEN t.onboarding_source_path ~ '^{ARCHIVE_ROOT}/[1-9][0-9]{{3}}年/{ARCHIVE_MONTH.pattern}/[^/]+$'
    THEN make_date(left(split_part(t.onboarding_source_path,'/',2),4)::int,
                   rtrim(split_part(t.onboarding_source_path,'/',3),'月')::int,1)
END"""


def archive_year(name):
    match = ARCHIVE_YEAR.fullmatch(name)
    return int(match[1]) if match else None


def archive_month(name):
    match = ARCHIVE_MONTH.fullmatch(name)
    return int(match[1]) if match else None


def archive_level(path):
    parts = path.split("/")
    if parts[0] == ARCHIVE_ROOT:
        if len(parts) == 1:
            return "root"
        if re.fullmatch(r"[1-9][0-9]{3}年", parts[1]):
            if len(parts) == 2:
                return "year"
            if len(parts) == 3 and archive_month(parts[2]) is not None:
                return "month"
        return None
    year, separator, month = path.partition("/")
    if archive_year(year) is None:
        return None
    if not separator:
        return "year"
    if archive_month(month) is not None:
        return "month"


def current_archive_year():
    return datetime.now(ZoneInfo("Asia/Shanghai")).year


def archive_month_date(path):
    parts = path.split("/")
    if len(parts) != 3 or parts[0] != ARCHIVE_ROOT or archive_level(path) != "month":
        return None
    year = int(parts[1][:-1])
    if ARCHIVE_FIRST_YEAR <= year <= current_archive_year():
        return date(year, archive_month(parts[2]), 1)


def onboarding_month_from_folders(folders: list[str]) -> date:
    year = month = None
    inside_archive = False
    for original in folders:
        if not original.strip() or original.strip() in {".", ".."} or any(c in original for c in ("/", "\\", "\x00")):
            raise ValueError("入职目录需要提供原始的相对目录层级")
        name = unicodedata.normalize("NFKC", original).strip()
        if name.startswith("入职人员"):
            inside_archive = True
            name = name.removeprefix("入职人员").strip().removeprefix("(").removesuffix(")").strip()
        if not inside_archive:
            continue
        year_match = YEAR_OR_DATE.fullmatch(name)
        month_match = MONTH.fullmatch(name)
        if year_match:
            found_year = int(year_match[1])
            if year is not None and year != found_year:
                raise ValueError("入职目录中的年份不一致")
            year = found_year
            found_month = int(year_match[2]) if year_match[2] else None
        else:
            found_month = int(month_match[1]) if month_match else None
        if found_month is not None:
            if not 1 <= found_month <= 12 or month is not None and month != found_month:
                raise ValueError("入职目录中的月份无效或不一致")
            month = found_month
    if year is None:
        raise ValueError("入职人员目录缺少可识别的年份")
    return date(year, month or 1, 1)
