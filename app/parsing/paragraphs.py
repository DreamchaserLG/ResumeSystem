"""Recover paragraph boundaries without changing the text used for evidence."""
import re


LIST_ITEM = re.compile(
    r"^(?:[•●▪◦■◆·]|[-–—*]\s+|[（(][0-9一二三四五六七八九十]+[）)]|"
    r"[一二三四五六七八九十]+[、）)]|\d+\s*[、）),，]|\d+[.．](?!\d))"
)
SUBHEADING = re.compile(
    r"^(?:职责概述|详细描述|工作内容|主要职责|工作职责|岗位职责|工作业绩|主要成果|"
    r"项目简介|项目背景|项目描述|项目职责|项目成果|项目业绩|"
    r"responsibilities|achievements|role overview)(?:\s*[:：]|$)", re.I
)


def paragraph_start(value):
    return bool(LIST_ITEM.match(value) or SUBHEADING.match(value))


def layout_break(previous, current, right_edge):
    """Use line geometry only within a column of prose."""
    px, py, pr, pb = previous
    x, y, right, bottom = current
    height = min(pb - py, bottom - y)
    if height <= 0:
        return False
    if max(px, x) >= min(pr, right) or y <= py:
        return True
    # Slightly different baselines are common for Latin and CJK glyphs.
    if y - pb > .75 * height or x - px > .8 * height:
        return True
    return (abs(x - px) <= .5 * height and right_edge - pr > 1.5 * height
            and right - pr > .6 * height)
