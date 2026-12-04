"""文本 PDF 解析（03 §2）：PyMuPDF 文本块 + 页码 + bbox，恢复阅读顺序。

混合 PDF 按页判定：文本字符过少且含图 → 标记 ocr_pages，由 pipeline 对该页走 OCR。
"""
import pymupdf

from app.parsing.ir import Page, ParsedDocument, Span
from app.parsing.paragraphs import layout_break
from app.parsing.reading_order import by_columns
from app.parsing.watermark import (
    clean_numeric_pdf_page, has_export_watermark, is_export_overlay, is_platform_noise, is_watermark_text,
    open_resume_pdf, strip_export_lines,
)

PARSER_VERSION = "pdf-text-v6"
BASELINE_REPARSE_MARKER = "ftp-reparse-baseline-v6"
TEXT_FLAGS = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
MIN_CHARS_PER_PAGE = 40  # 低于此值且含图 → 疑似扫描页


def parse_pdf(path: str) -> ParsedDocument:
    with open_resume_pdf(path) as (doc, _):
        pages = [page.get_text("dict", flags=TEXT_FLAGS)["blocks"] for page in doc]
        detected = bool(doc.get_ocgs()) or any(_has_watermark(blocks) for blocks in pages)
        image_bodies = [page.number + 1 for page in doc if _has_image_body(page)]
        watermark = detected or bool(image_bodies) or any(
            _needs_ocr(page, _native_lines(blocks)) for page, blocks in zip(doc, pages)
        )
        pd = ParsedDocument(meta={
            "mime_type": "application/pdf", "parser_version": PARSER_VERSION,
            "parse_path": "watermark" if watermark else "fast", "ocr_pages": [],
            "image_body_pages": image_bodies,
        })
        for page, blocks in zip(doc, pages):
            number = page.number + 1
            pd.pages.append(Page(number, int(page.rect.width), int(page.rect.height)))
            if watermark and clean_numeric_pdf_page(page):
                blocks = page.get_text("dict", flags=TEXT_FLAGS)["blocks"]
            ordered = by_columns([b for b in blocks if b.get("type") == 0], page.rect.width)
            lines = (value for block in ordered for value in _native_lines([block]))
            if watermark:
                lines = strip_export_lines(_without_legacy_noise(line) for block in ordered for line in block["lines"])
            extracted = [(block, _block_lines(block, lines)) for block in ordered]
            if watermark and _needs_ocr(page, (line for _, lines in extracted for line, _ in lines)):
                pd.meta["ocr_pages"].append(number)
                continue
            for block, lines in extracted:
                if not lines:
                    continue
                value = "\n".join(line for line, _ in lines)
                locator = {"page": number, "bbox": [round(v, 1) for v in block["bbox"]]}
                starts = []
                offset = 0
                previous = None
                for line, box in lines:
                    if previous is not None and layout_break(previous, box, block["bbox"][2]):
                        starts.append(offset)
                    previous = box
                    offset += len(line) + 1
                if starts:
                    locator["paragraph_starts"] = starts
                pd.add_span(Span("heading" if _looks_heading(block, value) else "text", value, locator,
                                 "pdf_text", reading_order=len(pd.spans) + 1))
        pd.meta["has_photo"] = bool(pd.meta["ocr_pages"]) or any(page.get_images() for page in doc)
    return pd.finalize()


def _native_lines(blocks):
    for block in blocks:
        for line in block.get("lines", ()):
            yield "".join(span["text"] for span in line["spans"])


def _has_watermark(blocks):
    if any(is_export_overlay(line["dir"], span) or is_watermark_text(span["text"]) for block in blocks
           for line in block.get("lines", ()) for span in line["spans"]):
        return True
    return has_export_watermark("\n".join(_native_lines(blocks)))


def _needs_ocr(page, lines):
    body_chars = broken_chars = 0
    for line in lines:
        body_chars += len(line.strip())
        broken_chars += sum(ch in "\0\ufffd" or "\ue000" <= ch <= "\uf8ff" for ch in line)
    return (broken_chars >= 8 and broken_chars > body_chars * .35
            or body_chars < MIN_CHARS_PER_PAGE and bool(page.get_image_info()))


def _has_image_body(page):
    # 有整块栅格正文的混合页不能仅凭其余文字排除水印或缺字。
    for image in page.get_image_info():
        rect = pymupdf.Rect(image["bbox"]) & page.rect
        if rect.width >= page.rect.width * .45 and rect.height >= page.rect.height * .24:
            return True
    return False


def _block_lines(block, values):
    return [(value.strip(), line["bbox"]) for line in block.get("lines", ())
            if (value := next(values)).strip()]


def _without_legacy_noise(line):
    kept = []
    previous = ""
    for span in line["spans"]:
        value = span["text"]
        if not (is_export_overlay(line["dir"], span) or is_watermark_text(value)
                or is_platform_noise(value, previous)):
            kept.append(value)
        previous = value
    return "".join(kept)


def _looks_heading(block: dict, text: str) -> bool:
    """启发式：字号明显大 / 行短且无句末标点。"""
    sizes = [sp["size"] for l in block.get("lines", []) for sp in l["spans"]]
    if not sizes:
        return False
    avg = sum(sizes) / len(sizes)
    first_line = text.splitlines()[0]
    return avg >= 13 and len(first_line) <= 40 and not first_line.endswith(("。", ".", "；", ";", "，", ","))
