"""Recover paragraph boundaries without changing the text used for evidence."""
import re
from collections import defaultdict
from itertools import pairwise
from statistics import median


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


def mark_page_paragraphs(document):
    groups = defaultdict(list)
    for span in document.spans:
        if span.extraction_method in {"ocr", "pdf_text"} and span.raw_text and "bbox" in span.locator:
            groups[span.locator.get("page"), span.extraction_method, span.locator.get("docx_image")].append(span)
    for spans in groups.values():
        heights = [box[3] - box[1] for s in spans if "\n" not in s.raw_text and (box := s.locator["bbox"]) and box[3] > box[1]]
        if not heights:
            continue
        height = median(heights)
        pairs = []
        for previous, current in pairwise(spans):
            if "\n" in previous.raw_text or "\n" in current.raw_text:
                continue
            left, top, right, bottom = previous.locator["bbox"]
            x, y, end, _ = current.locator["bbox"]
            if min(right, end) > max(left, x) and y > top and left - x <= height:
                pairs.append((current, y - top, y - bottom, x - left))
        ordinary = [step for _, step, _, indent in pairs if step <= height * 2.8 and abs(indent) <= height]
        line_step = median(ordinary) if ordinary else height * 1.5
        for span, step, gap, indent in pairs:
            if step > max(line_step * 1.48, height * 2) or (gap > 0 and height * .8 < indent <= height * 2):
                span.locator["paragraph_starts"] = sorted({0, *span.locator.get("paragraph_starts", ())})
