"""Render authorized, layout-preserving previews without exporting the original file."""
import io
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from app.core.extraction import PRIVATE_LABELS, SENSITIVE, masked, norm, sensitive_regions

from app.parsing.watermark import clean_numeric_pdf_page, open_resume_pdf

MAX_PAGES = 40
MAX_SIDE = 1800
PRIVATE_MASK = "#edf1f5"


def sensitive_ranges(raw):
    """Spans of private values on one line; labels stay readable.

    The whole line used to be covered as soon as a label such as 电话 appeared,
    which turned the header into an unexplained grey band.
    """
    yield from sensitive_regions(raw)


def _private(text):
    return bool(SENSITIVE.search(text)) or norm(text.rstrip("：: ")) in PRIVATE_LABELS | {
        "phone": "", "mobile": "", "联系电话": "", "手机": "", "电话": "", "email": "", "邮箱": "",
        "婚姻状况": "", "婚育情况": "", "身份证号": "",
    }


def _encoded(image):
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def _page_art(image, photos, boxes, avatar_allowed):
    from PIL import ImageDraw, ImageOps

    def clipped(box):
        x0, y0, x1, y1 = box
        return max(0, int(x0)-1), max(0, int(y0)-1), min(image.width-1, int(x1)+2), min(image.height-1, int(y1)+2)

    private_boxes = [clipped(box) for box in boxes]
    draw = ImageDraw.Draw(image)
    for rect in private_boxes:
        # Paint an opaque, neutral patch. Never blur recoverable contact information.
        draw.rectangle(rect, fill="#edf1f5")
    avatar = None
    visible_photos = None
    if photos:
        if avatar_allowed:
            visible_photos = image.copy()
        for box in photos:
            rect = clipped(box)
            x0,y0,x1,y1 = rect
            safe = (x1-x0 >= 30 and y1-y0 >= 30 and (x1-x0)*(y1-y0) <= image.width*image.height*.25
                    and not any(min(x1,b[2]) > max(x0,b[0]) and min(y1,b[3]) > max(y0,b[1]) for b in private_boxes))
            if avatar_allowed and safe and avatar is None:
                avatar = _encoded(ImageOps.fit(image.crop(rect), (320, 320)))
            if visible_photos is not None and not safe:
                ImageDraw.Draw(visible_photos).rectangle(rect, fill="#edf1f5")
            draw.rectangle(rect, fill="#edf1f5")
    image.thumbnail((MAX_SIDE, MAX_SIDE))
    if visible_photos is not None and avatar is not None:
        visible_photos.thumbnail((MAX_SIDE, MAX_SIDE))
    return _encoded(image), avatar, _encoded(visible_photos) if visible_photos is not None and avatar is not None else None


def embedded_avatar(candidates, avatar_allowed):
    """DOCX 无 LibreOffice 时的头像兜底：从检出人脸的嵌入图直接裁剪。

    candidates 为 (blob, bbox, (width, height))，bbox 是 YuNet 在嵌入图上的像素框。
    安全约束与 _page_art 对齐：框过小不可信；独立嵌入图不是版式页面，
    面积占比放宽到 60%（整图头像特写是合法场景），多个候选取框最大的。
    """
    if not avatar_allowed or not candidates:
        return None
    from PIL import Image, ImageOps

    blob, box, (width, height) = max(
        candidates, key=lambda item: (item[1][2] - item[1][0]) * (item[1][3] - item[1][1]))
    x0, y0, x1, y1 = box
    if x1 - x0 < 40 or y1 - y0 < 40 or (x1 - x0) * (y1 - y0) > width * height * .6:
        return None
    with Image.open(io.BytesIO(blob)) as image:
        rect = (max(0, int(x0)), max(0, int(y0)), min(image.width, int(x1)), min(image.height, int(y1)))
        if rect[2] - rect[0] < 30 or rect[3] - rect[1] < 30:
            return None
        return _encoded(ImageOps.fit(image.convert("RGB").crop(rect), (320, 320)))


def _span_boxes(spans, scale):
    photos, boxes = [], []
    for span in spans:
        if "bbox" not in span.locator:
            continue
        rect = [value*scale(span) for value in span.locator["bbox"]]
        if span.span_kind == "photo":
            photos.append(rect)
        elif span.is_sensitive or "█" in (span.raw_text or "") or _private(span.raw_text or ""):
            # OCR returns line geometry. Avoid guessing character coordinates on a scan.
            boxes.append(rect)
    return photos, boxes


def _pdf_text_boxes(page, scale):
    import pymupdf

    boxes = []
    for block in page.get_text("rawdict", flags=pymupdf.TEXTFLAGS_TEXT).get("blocks", []):
        for line in block.get("lines", []):
            chars = [char for part in line["spans"] for char in part["chars"]]
            # Match across differently styled spans without masking unrelated parts of the line.
            raw = "".join(char["c"] for char in chars)
            ranges = list(sensitive_ranges(raw))
            if not ranges and _private(raw):
                ranges = [(0,len(raw))]
            if any(len(char["c"]) != 1 for char in chars):
                if ranges:
                    boxes.append(scale(line["bbox"]))
                continue
            for start,end in ranges:
                rect = pymupdf.Rect()
                for char in chars[start:end]:
                    box = pymupdf.Rect(char["bbox"])
                    if (not rect.is_empty and abs(line["dir"][0]) >= .9
                            and (box.x0 > rect.x1 + 1.6 * max(box.height, rect.height)
                                 or box.x1 < rect.x0 - 1.6 * max(box.height, rect.height))):
                        boxes.append(scale(rect))
                        rect = pymupdf.Rect()
                    rect |= box
                if not rect.is_empty:
                    boxes.append(scale(rect))
    return boxes


def _pdf_image(page, *, annotations=False):
    import pymupdf
    from PIL import Image

    zoom = min(2.0, MAX_SIDE / max(page.rect.width, page.rect.height))
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False, annots=annotations)
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples), zoom


def render_clean_masked_pdf_page(path, page_no, spans, avatar_allowed):
    """历史预览如果含有水印，按原有照片和敏感字段规则重新生成。"""
    with open_resume_pdf(path) as (pdf, layers_hidden):
        if not 1 <= page_no <= len(pdf):
            return None
        page = pdf[page_no - 1]
        if not clean_numeric_pdf_page(page) and not layers_hidden:
            return None
        image, zoom = _pdf_image(page)
        content, _, visible_photo = _masked_pdf_page(page, image, zoom, spans, avatar_allowed)
        return visible_photo or content


def render_full_page(path, mime, page_no):
    """Render one page from the stored original for the authorized HR viewer."""
    from PIL import Image, ImageOps

    if mime == "application/pdf":
        with open_resume_pdf(path) as (pdf, _):
            if page_no > len(pdf):
                return None
            page = pdf[page_no - 1]
            clean_numeric_pdf_page(page)
            return _encoded(_pdf_image(page, annotations=True)[0])
    if mime.startswith("image/") and page_no == 1:
        with Image.open(path) as original:
            image = ImageOps.exif_transpose(original).convert("RGB")
            image.thumbnail((MAX_SIDE, MAX_SIDE))
            return _encoded(image)
    return None


def _pdf(path, doc, avatar_allowed, full_pages=None):
    pages = []
    avatar = None
    clean = doc.meta.get("parse_path") != "fast"
    with open_resume_pdf(path, hide_watermark_layers=clean) as (pdf, _):
        for index, page in enumerate(pdf, 1):
            if index > MAX_PAGES:
                break
            if not page.rect.width or not page.rect.height:
                continue
            if clean:
                clean_numeric_pdf_page(page)
            image, zoom = _pdf_image(page)
            if full_pages is not None:
                full_pages[index] = _encoded(image)
            spans = [span for span in doc.spans if span.locator.get("page") == index
                     and (span.extraction_method == "ocr" or span.span_kind == "photo")]
            content, photo, photo_page = _masked_pdf_page(page, image, zoom, spans, avatar_allowed)
            pages.append((index, content, photo_page))
            if avatar_allowed and avatar is None and photo is None:
                photo = _isolated_pdf_portrait(page, spans)
            avatar = avatar or photo
    return pages, avatar


def _isolated_pdf_portrait(page, spans):
    """页面照片框碰到隐私框时，检查原件是否含独立的单人人像图片。"""
    import pymupdf
    from PIL import Image, ImageOps

    from app.parsing.photo_detect import _face_boxes

    portraits, _ = _span_boxes(spans, lambda s: 72/s.locator["ocr_dpi"] if s.locator.get("ocr_dpi") else .5)
    if not portraits:
        return None
    portrait_rects = [pymupdf.Rect(box) for box in portraits]
    for item in page.get_image_info(xrefs=True):
        rect = pymupdf.Rect(item["bbox"]) * page.rotation_matrix
        area = rect.get_area()
        if not item["xref"] or not area or area > page.rect.get_area() * .25:
            continue
        if not any((rect & box).get_area() >= max(.6 * area, .65 * box.get_area()) for box in portrait_rects):
            continue
        try:
            embedded = page.parent.extract_image(item["xref"])
            if not embedded:
                continue
            with Image.open(io.BytesIO(embedded["image"])) as original:
                image = original.convert("RGB")
        except (OSError, ValueError, RuntimeError):
            continue
        image.thumbnail((600, 600))
        faces = _face_boxes(image, (0, 0, image.width, image.height))
        if len(faces) != 1:
            continue
        left, top, right, bottom = faces[0]
        side = max(right-left, bottom-top)
        crop = (max(0, int(left-.33*side)), max(0, int(top-.45*side)),
                min(image.width, int(right+.33*side)), min(image.height, int(bottom+.39*side)))
        if min(crop[2]-crop[0], crop[3]-crop[1]) < 30:
            continue
        thumb = ImageOps.fit(image.crop(crop), (320, 320))
        if len(_face_boxes(thumb, (0, 0, 320, 320))) == 1:
            return _encoded(thumb)
    return None


def _masked_pdf_page(page, image, zoom, spans, avatar_allowed):
    import pymupdf

    photos, boxes = _span_boxes(spans, lambda s: 72*zoom/s.locator["ocr_dpi"] if s.locator.get("ocr_dpi") else zoom/2)
    def scale(rect):
        return [x*zoom for x in (pymupdf.Rect(rect) * page.rotation_matrix)]
    boxes.extend(_pdf_text_boxes(page, scale))
    return _page_art(image, photos, boxes, avatar_allowed)


def _wrapped_lines(text, max_width, font_name, font_size):
    """Wrap mixed Chinese/Latin text without depending on whitespace."""
    import pymupdf

    lines = []
    for source_line in (text or "").splitlines() or [""]:
        source_line = source_line.strip()
        if not source_line:
            lines.append("")
            continue
        current = ""
        for char in source_line:
            candidate = current + char
            if current and pymupdf.get_text_length(candidate, fontname=font_name, fontsize=font_size) > max_width:
                lines.append(current.rstrip())
                current = char.lstrip()
            else:
                current = candidate
        if current:
            lines.append(current.rstrip())
    return lines


def _text_preview(document):
    """Build a readable, paginated preview when Office conversion is absent.

    The fallback intentionally uses the already parsed IR instead of returning
    zero pages.  PyMuPDF's built-in CJK font keeps it portable across Windows
    development machines and the Linux worker image.
    """
    import pymupdf
    from PIL import Image

    spans = [span for span in document.spans if span.raw_text and span.raw_text.strip()]
    if not spans:
        return []

    width, height = 595, 842
    margin_x, top, bottom = 54, 64, 48
    font_name = "china-s"
    pdf = pymupdf.open()
    page = None
    y = top

    def new_page():
        nonlocal page, y
        page = pdf.new_page(width=width, height=height)
        page.draw_rect(pymupdf.Rect(0, 0, width, 36), color=None, fill=(.95, .97, .97))
        page.insert_text((margin_x, 23), "简历原文 · 安全文本预览", fontname=font_name, fontsize=9.5, color=(.19, .38, .38))
        y = top

    new_page()
    for span in spans:
        raw = masked(span.raw_text or "")
        if span.is_sensitive or not raw.strip("█ \n\t"):
            raw = "隐私字段已隐藏"
        is_heading = span.span_kind == "heading"
        font_size = 13 if is_heading else 10.5
        line_height = 19 if is_heading else 16
        before = 8 if is_heading else 3
        after = 5 if is_heading else 4
        lines = _wrapped_lines(raw, width - margin_x * 2, font_name, font_size)
        needed = before + max(1, len(lines)) * line_height + after
        if y + needed > height - bottom:
            new_page()
        y += before
        color = (.10, .22, .27) if is_heading else (.20, .27, .31)
        for line in lines:
            if y + line_height > height - bottom:
                new_page()
            if line:
                page.insert_text((margin_x, y), line, fontname=font_name, fontsize=font_size, color=color)
            y += line_height
        y += after

    pages = []
    for page_no, source_page in enumerate(pdf, 1):
        pix = source_page.get_pixmap(matrix=pymupdf.Matrix(2.4, 2.4), alpha=False, annots=False)
        image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        pages.append((page_no, _encoded(image), None))
    pdf.close()
    return pages


def render_preview(path, mime, document, avatar_allowed, *, full_word_pages=None):
    if mime.startswith("image/"):
        from PIL import Image

        with Image.open(path) as image:
            page = image.convert("RGB")
        photos, boxes = _span_boxes(document.spans, lambda _: 1)
        content, avatar, photo_page = _page_art(page, photos, boxes, avatar_allowed)
        return [(1, content, photo_page)], avatar
    if mime == "application/pdf":
        return _pdf(path, document, avatar_allowed)
    office = shutil.which("libreoffice") or shutil.which("soffice")
    if not office:
        return _text_preview(document), None
    from app.parsing import pipeline

    with TemporaryDirectory(prefix="resume-word-preview-") as directory:
        try:
            subprocess.run([sys.executable, "-m", "app.parsing.doc_convert", path, directory, "pdf"],
                           timeout=90, check=True, capture_output=True)
            converted = str(Path(directory) / (Path(path).stem + ".pdf"))
            mapped = pipeline.parse_pdf(converted)
            clean = document.meta.get("parse_path") != "fast"
            if not clean and mapped.meta["parse_path"] != "fast":
                return _text_preview(document), None
            if clean:
                mapped = pipeline.enrich_pdf_with_ocr(mapped, converted)
            for page in mapped.pages[:MAX_PAGES]:
                if page.page_no not in mapped.meta.get("ocr_pages", []):
                    mapped.spans.extend(pipeline.detect_photo_on_pdf_page(converted, page.page_no, clean=clean))
            return _pdf(converted, mapped, avatar_allowed, full_word_pages)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            return _text_preview(document), None
