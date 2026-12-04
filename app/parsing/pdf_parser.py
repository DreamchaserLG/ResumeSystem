"""文本 PDF 解析（03 §2）：PyMuPDF 文本块 + 页码 + bbox，恢复阅读顺序。

混合 PDF 按页判定：文本字符过少且含图 → 标记 ocr_pages，由 pipeline 对该页走 OCR。
"""
import pymupdf

from app.parsing.ir import Page, ParsedDocument, Span
from app.parsing.paragraphs import layout_break
from app.parsing.reading_order import by_columns
from app.parsing.watermark import clean_numeric_pdf_page, is_platform_noise, is_watermark_text, strip_export_text

PARSER_VERSION = "pdf-text-v5"
BASELINE_REPARSE_MARKER = "ftp-reparse-baseline-v5"
MIN_CHARS_PER_PAGE = 40  # 低于此值且含图 → 疑似扫描页


def parse_pdf(path: str) -> ParsedDocument:
    doc = pymupdf.open(path)
    pd = ParsedDocument(
        meta={"mime_type": "application/pdf", "parser_version": PARSER_VERSION, "ocr_pages": []}
    )
    order = 0
    for page in doc:
        clean_numeric_pdf_page(page)
        pno = page.number + 1
        pd.pages.append(Page(pno, int(page.rect.width), int(page.rect.height)))

        text_dict = page.get_text("dict", flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES)
        # 注意：必须先剔除水印再算正文长度。扫描版 PDF 的文本层往往只剩水印，
        # 若按原始字符数判断，这些页会被误判为"有文本"，导致永远不走 OCR
        # （真实库实测 2374 / 5040 就是这么漏掉的）。
        body_chars = broken_chars = 0
        for block in text_dict.get("blocks", []):
            if block.get("type") != 0:
                continue
            for line in block.get("lines", []):
                prev = ""
                for sp in line.get("spans", []):
                    sp_text = sp.get("text", "")
                    if not is_watermark_text(sp_text) and not is_platform_noise(sp_text, prev):
                        body_chars += len(sp_text.strip())
                        broken_chars += sum(ch in "\0\ufffd" or "\ue000" <= ch <= "\uf8ff" for ch in sp_text)
                    prev = sp_text

        unusable_text_layer = broken_chars >= 8 and broken_chars > body_chars * .35
        if unusable_text_layer or (body_chars < MIN_CHARS_PER_PAGE and page.get_images()):
            # 疑似扫描页：记录坐标框架，正文走 OCR（pipeline 阶段填充）
            pd.meta["ocr_pages"].append(pno)
            continue

        text_blocks = [block for block in text_dict.get("blocks", []) if block.get("type") == 0]
        for block in by_columns(text_blocks, page.rect.width):
            x0, y0, x1, y1 = block["bbox"]
            # FTP 导出的简历 PDF 内嵌水印指纹 + 平台编号噪声（见 app/parsing/watermark.py）
            lines, wm_count, noise_count = _drop_noise_spans(block)
            if wm_count:
                pd.meta["watermark_spans"] = pd.meta.get("watermark_spans", 0) + wm_count
            if noise_count:
                pd.meta["platform_noise_spans"] = pd.meta.get("platform_noise_spans", 0) + noise_count
            lines = [(value, box) for value, box in lines if value]
            text = "\n".join(value for value, _ in lines)
            if not text:
                continue
            starts = []
            offset = 0
            previous = None
            for value, box in lines:
                if previous is not None and layout_break(previous, box, x1):
                    starts.append(offset)
                previous = box
                offset += len(value) + 1
            locator = {"page": pno, "bbox": [round(v, 1) for v in (x0, y0, x1, y1)]}
            if starts:
                locator["paragraph_starts"] = starts
            kind = "heading" if _looks_heading(block, text) else "text"
            order += 1
            pd.add_span(
                Span(
                    span_kind=kind,
                    raw_text=text,
                    locator=locator,
                    extraction_method="pdf_text",
                    reading_order=order,
                )
            )

    pd.spans.sort(key=lambda s: s.reading_order)
    pd.spans = [_compact_order(i, s) for i, s in enumerate(pd.spans, start=1)]
    pd.meta["has_photo"] = bool(pd.meta.get("ocr_pages")) or any(
        _page_has_image_objects(doc, p) for p in range(len(doc))
    )
    doc.close()
    return pd


def _compact_order(i: int, s: Span) -> Span:
    s.reading_order = i
    return s


def _line_span_texts(block: dict) -> list[list[str]]:
    """把文本块拆成「行 -> span 文本列表」，用于上下文判定。"""
    return [
        [sp.get("text", "") for sp in line.get("spans", [])]
        for line in block.get("lines", [])
    ]


def _drop_noise_spans(block: dict) -> tuple[list[tuple[str, list[float]]], int, int]:
    """剔除水印/平台噪声 span，返回 (行文本+bbox, 水印数, 噪声数)。"""
    out: list[tuple[str, list[float]]] = []
    wm = noise = 0
    for line in block.get("lines", []):
        kept: list[str] = []
        prev = ""
        for sp in line.get("spans", []):
            text = sp.get("text", "")
            if is_watermark_text(text):
                wm += 1
            elif is_platform_noise(text, prev):
                noise += 1
            else:
                kept.append(text)
            prev = text
        value = strip_export_text("".join(kept)).strip()
        if value:
            out.append((value, line["bbox"]))
    return out, wm, noise


def _looks_heading(block: dict, text: str) -> bool:
    """启发式：字号明显大 / 行短且无句末标点。"""
    sizes = [sp["size"] for l in block.get("lines", []) for sp in l["spans"]]
    if not sizes:
        return False
    avg = sum(sizes) / len(sizes)
    first_line = text.splitlines()[0]
    return avg >= 13 and len(first_line) <= 40 and not first_line.endswith(("。", ".", "；", ";", "，", ","))


def _page_has_image_objects(doc, page_idx: int) -> bool:
    try:
        return bool(doc[page_idx].get_images())
    except Exception:
        return False
