"""DOCX 解析（03 §2）：按 body 元素顺序提取段落与表格，保留表头-行关系。

内嵌图片由 pipeline 提取后交给照片检测；旧版 DOC 由 LibreOffice 转换后进入同一流程。
"""
import re

import docx
from docx.document import Document as DocxDocument
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph

from app.core.extraction import LABELS, norm
from app.parsing.ir import Page, ParsedDocument, Span
from app.parsing.watermark import has_export_watermark, is_watermark_text, strip_export_lines, strip_export_text

PARSER_VERSION = "docx-v4"
DOCX_OCR_TEXT_THRESHOLD = 120


def _xml_text(element) -> str:
    """Read visible Word text, including DrawingML/text-box descendants.

    ``python-docx``'s ``Paragraph.text`` deliberately ignores text nested in
    shapes.  Resume templates frequently place the name, contact summary and
    section labels in those shapes, so relying on it alone silently drops a
    sizeable part of the document.
    """
    def visible(node):
        if node.tag in {qn("w:t"), qn("a:t")}:
            return node.text or ""
        if node.tag in {qn("w:br"), qn("w:cr"), qn("a:br")}:
            return "\n"
        if node.tag == qn("w:tab"):
            return "\t"
        if node.tag.rsplit("}", 1)[-1] == "AlternateContent":
            # Word commonly includes the same shape as DrawingML and VML.
            node = next(iter(node), node)
        content = "".join(visible(child) for child in node)
        if node.tag in {qn("w:p"), qn("a:p")} and content.strip():
            return "\n" + content + "\n"
        return content

    return visible(element).strip()


def _paragraph_text(paragraph: Paragraph) -> str:
    return _xml_text(paragraph._element)


def parse_docx(path: str) -> ParsedDocument:
    d: DocxDocument = docx.Document(path)
    related = [rel for rel in d.part.rels.values() if not rel.is_external]
    body = _xml_text(d.element.body)
    stories = [body, *(_xml_text(rel.target_part.element) for rel in related
                       if rel.reltype.rsplit("/", 1)[-1] in {"header", "footer"})]
    watermark = any(has_export_watermark(story) or any(is_watermark_text(line) for line in story.splitlines())
                    for story in stories)
    if not watermark and len(body.strip()) < DOCX_OCR_TEXT_THRESHOLD:
        from io import BytesIO
        from PIL import Image

        for rel in related:
            if not rel.reltype.endswith("/image"):
                continue
            try:
                with Image.open(BytesIO(rel.target_part.blob)) as image:
                    width, height = image.size
            except (OSError, ValueError):
                continue
            if min(width, height) >= 400:
                watermark = True
                break

    def extracted(value):
        if not watermark:
            return value
        cleaned = strip_export_text(value)
        return "\n".join(line for line in cleaned.split("\n") if not is_watermark_text(line)).strip()

    pd = ParsedDocument(
        pages=[Page(1, 0, 0)],
        meta={"mime_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
              "parser_version": PARSER_VERSION, "embedded_images": [],
              "parse_path": "watermark" if watermark else "fast"},
    )
    order = 0
    para_idx = 0
    table_idx = 0

    # Header text is often where a resume template keeps the candidate name
    # and contact block.  De-duplicate linked headers across Word sections.
    seen_header_footer: set[tuple[str, str]] = set()
    for section_idx, section in enumerate(d.sections):
        for area_name, area in (("header", section.header), ("footer", section.footer)):
            for area_para_idx, para in enumerate(area.paragraphs):
                text = extracted(_paragraph_text(para))
                marker = (area_name, text)
                if not text or marker in seen_header_footer:
                    continue
                seen_header_footer.add(marker)
                order += 1
                pd.add_span(
                    Span(
                        span_kind="text",
                        raw_text=text,
                        locator={f"docx_{area_name}": [section_idx, area_para_idx]},
                        extraction_method=f"docx_{area_name}",
                        reading_order=order,
                    )
                )

    for element in d.element.body:
        tag = element.tag.split("}")[-1]
        if tag == "p":
            para = Paragraph(element, d)
            text = extracted(_paragraph_text(para))
            if not text:
                para_idx += 1
                continue
            order += 1
            style = (para.style.name or "").lower() if para.style is not None else ""
            kind = "heading" if ("heading" in style or "title" in style) else "text"
            locator = {"docx_para": para_idx}
            starts = [match.end() for match in re.finditer(r"\n{2,}[^\S\n]*", text)]
            if starts:
                locator["paragraph_starts"] = starts
            pd.add_span(
                Span(
                    span_kind=kind,
                    raw_text=text,
                    locator=locator,
                    extraction_method="docx_paragraph",
                    reading_order=order,
                )
            )
            para_idx += 1
        elif tag == "tbl":
            table = Table(element, d)
            table_idx += 1
            headers = []
            for r, row in enumerate(table.rows):
                cells = [_xml_text(cell._tc) for cell in row.cells]
                if watermark:
                    cells = [extracted(value) for value in strip_export_lines(cells)]
                if not any(cells):
                    continue
                order += 1
                # 表头行保留 + 行内容成 span（locator 带行列，可回跳到 Word 表格位置）
                if r == 0 and len(cells) >= 2 and sum(norm(cell) in LABELS for cell in cells) >= 2:
                    headers = cells
                if headers and r:
                    prefix = " | ".join(f"{header}: {value}" for header, value in zip(headers, cells) if value)
                else:
                    prefix = " | ".join(cells)
                pd.add_span(
                    Span(
                        span_kind="table",
                        raw_text=prefix,
                        locator={"docx_table": [r, len(cells)], "table_index": table_idx},
                        extraction_method="docx_table",
                        reading_order=order,
                    )
                )

    # 内嵌图片：记录 part 名，pipeline 提取二进制后走照片检测
    for rel in d.part.rels.values():
        if "image" in rel.reltype and not rel.is_external:
            pd.meta["embedded_images"].append(str(rel.target_part.partname).lstrip("/"))

    if watermark:
        # 编号的标签和值可以分布在相邻 Word 段落中。
        values = strip_export_lines(span.raw_text for span in pd.spans)
        kept = []
        for span, value in zip(pd.spans, values):
            if value.strip():
                span.raw_text = value
                kept.append(span)
        pd.spans = kept

    pd.finalize()
    return pd


def extract_embedded_images(path: str) -> list[tuple[str, bytes]]:
    """返回 [(partname, bytes)]，供照片检测使用。"""
    import io

    d = docx.Document(path)
    out = []
    for rel in d.part.rels.values():
        if "image" in rel.reltype and not rel.is_external:
            blob = rel.target_part.blob
            try:
                from PIL import Image

                Image.open(io.BytesIO(blob)).verify()  # 仅验证可读
            except Exception:
                continue
            out.append((str(rel.target_part.partname).lstrip("/"), blob))
    return out
