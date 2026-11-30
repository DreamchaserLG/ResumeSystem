"""根据文件服务器的原始目录层级识别入职月份。"""
from datetime import date
import re
import unicodedata


MONTH_PATTERN = r"^[1-9][0-9]{3}-(0[1-9]|1[0-2])$"
YEAR_OR_DATE = re.compile(r"([1-9][0-9]{3})(?:\s*[-./年]\s*([0-9]{1,2})\s*月?|年)?")
MONTH = re.compile(r"([0-9]{1,2})\s*月?")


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
