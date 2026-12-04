"""在已有 PDF 文字层的页面补读内嵌图片，证据坐标沿用整页 OCR 约定。"""
import logging
from pathlib import Path
from tempfile import TemporaryDirectory

import pymupdf
from PIL import Image, ImageDraw

from app.parsing.ir import Span
from app.parsing.ocr import ocr_page
from app.parsing.watermark import clean_numeric_pdf_page, open_resume_pdf, strip_export_lines
from app.parsing.reading_order import by_columns

logger = logging.getLogger(__name__)
REGION_DPI = 200
SCALE = REGION_DPI / 72


def _image_regions(page):
    regions = set()
    for image in page.get_image_info():
        rect = pymupdf.Rect(image["bbox"]) & page.rect
        if rect.width >= page.rect.width * .24 and rect.height >= 22:
            regions.add(tuple(rect))
    return [pymupdf.Rect(box) for box in sorted(regions, key=lambda b: (b[1], b[0]))]


def _mask(image, rendered, rect):
    offsets = (rendered.x, rendered.y, rendered.x, rendered.y)
    box = tuple(round(v * SCALE - offset) for v, offset in zip(rect, offsets))
    ImageDraw.Draw(image).rectangle(box, fill="white")


def _read_region(page, rect, masks, crop):
    rendered = page.get_pixmap(clip=rect, dpi=REGION_DPI, colorspace=pymupdf.csRGB, annots=False)
    with Image.frombytes("RGB", (rendered.width, rendered.height), rendered.samples) as image:
        for mask in masks:
            if mask.intersects(rect):
                _mask(image, rendered, mask)
        if all(lo == hi for lo, hi in image.getextrema()):
            return
        image.save(crop)
    offset = (rendered.x, rendered.y, rendered.x, rendered.y)
    result = ocr_page(str(crop))
    values = strip_export_lines(line["text"] for line in result["lines"])
    for line, value in zip(result["lines"], values):
        value = value.strip()
        if not value:
            continue
        pixels = [v + origin for v, origin in zip(line["bbox"], offset)]
        points = pymupdf.Rect([v / SCALE for v in pixels])
        if points.is_empty or any((points & mask).get_area() > .5 * points.get_area() for mask in masks):
            continue
        locator = {"page": page.number + 1, "bbox": pixels, "ocr_dpi": REGION_DPI}
        if result.get("engine"):
            locator["ocr_engine"] = result["engine"]
        yield points, Span("text", value, locator, "ocr", ocr_confidence=round(line["score"], 4))


def enrich_pdf_regions(document, path, *, pages=None):
    if document.meta.get("parse_path") == "fast":
        return document
    native_pages = {s.locator.get("page") for s in document.spans if s.extraction_method == "pdf_text"}
    if pages is not None:
        native_pages.intersection_update(pages)
    if not native_pages:
        return document
    with open_resume_pdf(path) as (pdf, _), TemporaryDirectory(prefix="resume-region-ocr-") as temp:
        crop = Path(temp) / "region.png"
        for page in pdf:
            number = page.number + 1
            if number not in native_pages or page.rotation:
                continue
            regions = _image_regions(page)
            if not regions:
                continue
            clean_numeric_pdf_page(page)
            spans = [span for span in document.spans if span.locator.get("page") == number]
            native = [pymupdf.Rect(line["bbox"]) for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]
                      for line in block.get("lines", [])]
            photo_boxes = [pymupdf.Rect([v / 2 for v in span.locator["bbox"]]) for span in spans
                           if span.span_kind == "photo" and span.locator.get("bbox")]
            seen = [*native, *photo_boxes]
            additions = []
            for rect in regions:
                if any((rect & photo).get_area() > .85 * rect.get_area() for photo in photo_boxes):
                    continue
                try:
                    for points, span in _read_region(page, rect, seen, crop):
                        seen.append(points)
                        additions.append({"bbox": list(points), "span": span})
                except (OSError, RuntimeError, ValueError):
                    logger.warning("PDF 第 %s 页局部 OCR 失败，保留已有解析证据", number)
            if additions:
                ordered = [{"bbox": span.locator["bbox"], "span": span} for span in spans
                           if span.extraction_method == "pdf_text" and "bbox" in span.locator]
                for order, item in enumerate(by_columns([*ordered, *additions], page.rect.width), 1):
                    item["span"].reading_order = order
                document.spans.extend(item["span"] for item in additions)
    return document.finalize()
