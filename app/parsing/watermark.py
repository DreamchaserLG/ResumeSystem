"""水印指纹清洗（FTP 导出 PDF 专用）。

## 背景

Moka 导出的 PDF 在**文本层**内嵌水印指纹，形如：

    3817e33b8a9eb6171HF72Nm1FlJVxIy8WfyeWOOhmfHTNBhh2Q~~

真实库（10.162.0.134/resume_ai，随机 25 份）实测分布：

| 形态 | 数量 | 说明 |
|---|---|---|
| 包在 `/OC /Xi0 BDC ... EMC`（图层名 `zp_watermark`） | 13/25 | 可用内容流块删除 |
| 无水印 | 12/25 | 原样通过 |
| 纯图片简历（png/jpg） | 336 条 | 位图，文本层无水印，无需处理 |

## 关键约束（每一条都是实测踩出来的，勿改）

1. **不能用 `set_layer(off=...)`**：PyMuPDF 的 `get_text()` 不受 OCG 可见性
   影响，关掉图层后文本照样被抽出来。

2. **不能用 bbox redaction**：水印常是旋转的长文本，bbox 会斜跨整个页面并与
   正文重叠（实测某样本一条水印压住 8 段正文），`apply_redactions` 按矩形删
   字符，会把「工信部中小企业经营管理领军人才」「所在地：南京」等正文一并抹掉。

3. **只能用内容流块删除**：水印统一被 `/OC /Xi0 BDC ... EMC` 包裹，且 xi
   资源的 OCG 名就是 `zp_watermark`。整块删除即可做到「删水印、不改正文」。

4. **指纹正则不能要求全大写**：真实指纹含小写（`Hx429y0`、`HN739m`），
   也不能放宽到「任意长英文串」，否则会误杀
   `Nanyang Technological University`、`Attention-Interest-Desire-Action`。
"""
from __future__ import annotations

import re
from contextlib import contextmanager
from collections import Counter

import pymupdf

# 指纹形态（真实样本归纳，25 份随机库实测）：
#   总长约 52 字符 = 约 20 位 hex 前缀（偶见 I/l/O 等 OCR 混淆字符）
#   + 约 30 位字母/数字/-/_ 混合段 + 可选 ~ 结尾。
# 字段边界：长度下限定 40，避免误杀邮箱（~20 字符）与英文短语；
# 上限定 96，防止吞掉拼接的正文。
WATERMARK_PATTERN = re.compile(
    r"^[0-9a-fA-FOIl]{16,}[A-Za-z0-9\-_]{10,}~*$"
)
WM_MIN_LEN = 40
WM_MAX_LEN = 96
# 被切碎的指纹碎片：短、无分隔、无元音规律，形如 `982cdb2e98deI5abd01bd5408`
# （12 位 hex + 单字符 I + 12 位混合）。要求「起始 8 位以上 hex + 换手一次 +
# 后续仍是紧凑字母数字」，且无空格/中文/@ 等正文特征。
WM_SHARD_PATTERN = re.compile(r"^[0-9a-fA-F]{8,}[A-Za-z][0-9a-fA-F]{6,}$")
WM_SHARD_MIN = 20
# 猎聘模板的「简历编号：XXXX」——不是水印，但属于平台噪声，不该进字段抽取。
# 形态：hex 起头 + 单字母换手 + hex，长约 27。只在紧随「简历编号：」时判定。
LIEJOB_RESUME_ID = re.compile(r"^[0-9a-fA-F]{12}[A-Za-z][0-9a-fA-F]{11,}$")
TILDE_ONLY = frozenset({"~", "~~", "~~~"})

# 内容流里的图层标记：/OC /Xi0 BDC ... EMC
_OC_BLOCK = re.compile(rb"/OC\s*/([A-Za-z0-9]+)\s*BDC\b")
_EMC = re.compile(rb"\bEMC\b")
# 资源名 -> 对象 xref，例如 /Xi0 1 0 R
_PROP_REF = re.compile(rb"/([A-Za-z0-9]+)\s+(\d+)\s+0\s+R")
_OCG_NAME = re.compile(rb"/Name\s*\(([^)]*)\)")


def is_watermark_text(text: str) -> bool:
    """判断一段 span 文本是否为水印指纹（完整指纹或切碎后的碎片）。"""
    core = re.sub(r"\s+", "", text.strip())
    if not core:
        return False
    if core in TILDE_ONLY:
        return True
    if WM_MIN_LEN <= len(core) <= WM_MAX_LEN and WATERMARK_PATTERN.match(core):
        return True
    if WM_SHARD_MIN <= len(core) < WM_MIN_LEN and WM_SHARD_PATTERN.match(core):
        return True
    return False


def is_platform_noise(text: str, prev_text: str = "") -> bool:
    """平台的干扰文字（不是水印，但对字段抽取无价值）。

    目前覆盖猎聘模板的 `简历编号：912bdf2198d8H56bf02bb5e02`。
    只在紧跟在「简历编号」之后时判定，避免误伤正常的编号字段。
    """
    core = re.sub(r"\s+", "", text.strip())
    if not core or not LIEJOB_RESUME_ID.match(core):
        return False
    return "简历编号" in (prev_text or "")


def _watermark_prop_names(doc: pymupdf.Document) -> set[bytes]:
    """找出指向 OCG `zp_watermark` 的页面资源名集合（如 {b'Xi0'}）。"""
    try:
        _, ocp = doc.xref_get_key(doc.pdf_catalog(), "OCProperties")
        m = re.search(r"/OCGs\[([^\]]*)\]", ocp)
        if not m:
            return set()
        wm_ocgs: set[int] = set()
        for ref in re.finditer(r"(\d+)\s+0\s+R", m.group(1)):
            xref = int(ref.group(1))
            obj = doc.xref_object(xref, compressed=False)
            name = _OCG_NAME.search(obj.encode("latin-1", "replace"))
            if name and b"watermark" in name.group(1).lower():
                wm_ocgs.add(xref)
        if not wm_ocgs:
            return set()

        names: set[bytes] = set()
        for page in doc:
            props = doc.xref_get_key(page.xref, "Resources/Properties")
            if not props or props[0] != "dict":
                continue
            for ref in _PROP_REF.finditer(props[1].encode("latin-1", "replace")):
                if int(ref.group(2)) in wm_ocgs:
                    names.add(ref.group(1))
        return names
    except Exception:
        return set()


def _strip_oc_blocks(stream: bytes, names: set[bytes]) -> tuple[bytes, int]:
    """从内容流里删掉由 `names` 指定的图层块，返回 (新流, 删除块数)。"""
    if not names:
        return stream, 0
    out = bytearray()
    pos = 0
    removed = 0
    for m in _OC_BLOCK.finditer(stream):
        name = m.group(1)
        if name not in names:
            continue
        if m.start() < pos:  # 已在前一个块内部
            continue
        end = _EMC.search(stream, m.end())
        if not end:
            continue
        out += stream[pos:m.start()]
        pos = end.end()
        removed += 1
    out += stream[pos:]
    return bytes(out), removed


def detect_pdf_watermark(path: str) -> int:
    """统计水印 span 数量（用于入库质量报告，不修改文件）。"""
    count = 0
    with pymupdf.open(path) as doc:
        for page in doc:
            for block in page.get_text("rawdict")["blocks"]:
                if block.get("type") != 0:
                    continue
                for line in block.get("lines", []):
                    for span in line.get("spans", []):
                        text = "".join(ch["c"] for ch in span["chars"])
                        if is_watermark_text(text):
                            count += 1
    return count


def strip_pdf_watermark(
    src_path: str, dst_path: str | None = None
) -> tuple[int, int, str | None]:
    """移除 PDF 文本层里**有图层**的水印块，尽量保留正文与视觉。

    返回 (移除的水印 span 数, 移除的图层块数, 输出路径)。
    无水印图层时返回 (0, 0, None)，不写文件。

    注意：部分文件（实测约 1/25）水印以编码字形散落在内容流、无 OCG 标记，
    无法在此层安全删除——那类由 `is_watermark_text` 在解析层过滤，
    见 `read_pdf_text_without_watermark` / 解析流水线调用点。

    FTP 原件应保持只读，调用方需传新的 dst_path。
    """
    doc = pymupdf.open(src_path)
    names = _watermark_prop_names(doc)
    if not names:
        doc.close()
        return 0, 0, None

    total_blocks = 0
    for page in doc:
        if page.get_contents() is None:
            continue
        for xref in page.get_contents():
            raw = doc.xref_stream(xref)
            new, removed = _strip_oc_blocks(raw, names)
            if removed:
                doc.update_stream(xref, new)
                total_blocks += removed
        if total_blocks:
            page.clean_contents()

    if not total_blocks:
        doc.close()
        return 0, 0, None

    total_spans = detect_pdf_watermark(src_path)
    out = dst_path or src_path
    doc.save(out, garbage=4, deflate=True)
    doc.close()
    return total_spans, total_blocks, out


def read_pdf_text_without_watermark(path: str) -> tuple[str, int]:
    """不写文件，返回（滤掉水印后的正文, 水印 span 数），用于校验。"""
    parts: list[str] = []
    wm = 0
    with pymupdf.open(path) as doc:
        for page in doc:
            for block in page.get_text("rawdict")["blocks"]:
                if block.get("type") != 0:
                    continue
                for line in block.get("lines", []):
                    for span in line.get("spans", []):
                        text = "".join(ch["c"] for ch in span["chars"])
                        if is_watermark_text(text):
                            wm += 1
                        else:
                            parts.append(text)
    return "".join(parts), wm


NUMERIC_ID = re.compile(r"(?<![A-Za-z0-9_])(?ai:ID)[^\S\r\n]*[:：]\s*[0-9]+(?![A-Za-z0-9_])")
_EXPORT_MARKER = re.compile(r"仅供招聘专用|禁止外传|应聘公司[^\S\r\n]*[:：]")
# 旧解析结果可能将打印日期和斜排编号写成同一行。
_PRINT_STAMP = re.compile(
    rf"^[^\S\r\n]*{NUMERIC_ID.pattern}[^\S\r\n]+[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}[^\S\r\n]*$",
    re.M | re.I,
)
_EXPORT_NOTICE = re.compile(r"仅供招聘专用(?:[，, \t]*企业应尽保密义务)?(?:[，, \t]*禁止外传)?[。！!]?|禁止外传[。！!]?")
_EXPORT_FIELDS = re.compile(
    r"(?:应聘公司[ \t]*[:：][^|；;\r\n]*|^[^\S\r\n]*"
    r"(?:应聘时间|活跃时间)[ \t]*[:：][ \t]*[0-9]{4}[.\-/][0-9]{1,2}[.\-/][0-9]{1,2}"
    r"(?:[ \t]*[-－][ \t]*活跃时间[ \t]*[:：][ \t]*[0-9]{0,4}(?:[.\-/][0-9]{0,2}){0,2})?)[^\S\r\n]*(?=$|[|；;])",
    re.M,
)
_NUMBER = rb"[-+]?(?:\d+(?:\.\d*)?|\.\d+)"
_TILED_BLOCK = re.compile(
    rb"^q[ \t]*\r?\n(?P<matrix>" + rb"[ \t]+".join([_NUMBER] * 6)
    + rb")[ \t]+cm[ \t]*\r?\n[^\r\n]*\brg[ \t]*\r?\n"
    rb"/(?P<state>[\w.-]+)[ \t]+gs[ \t]*\r?\n(?P<body>BT\b.*?)^Q[ \t]*(?:\r?\n|$)",
    re.M | re.S,
)


def has_export_watermark(value: str) -> bool:
    """探测导出声明、编号和旧平台指纹。"""
    return bool(NUMERIC_ID.search(value) or _EXPORT_MARKER.search(value) or is_watermark_text(value))


def strip_export_text(value: str, *, preserve_offsets: bool = False, marked_lines=()) -> str:
    def replacement(match):
        return re.sub(r"[^\r\n]", " ", match.group()) if preserve_offsets else ""
    if marked_lines:
        value = "\n".join(
            (" " * len(line) if preserve_offsets else "") if line.strip() in marked_lines else line
            for line in value.split("\n")
        )
    for pattern in (_EXPORT_NOTICE, _EXPORT_FIELDS, _PRINT_STAMP, NUMERIC_ID):
        value = pattern.sub(replacement, value)
    return value


def strip_export_lines(lines):
    """清洗 OCR 或 PDF 的连续行，保留每行与坐标的对应关系。"""
    lines = list(lines)
    value = strip_export_text("\n".join(lines), preserve_offsets=True)
    offset = 0
    for line in lines:
        cleaned = value[offset:offset + len(line)]
        offset += len(line) + 1
        yield "" if is_watermark_text(cleaned) else cleaned


@contextmanager
def open_resume_pdf(path, *, hide_watermark_layers=True):
    """使用内存副本关闭已识别的水印图层，保留其余可选内容层。"""
    with pymupdf.open(path) as document:
        hidden = [xref for xref, group in document.get_ocgs().items()
                  if re.search(r"water[\s_-]*mark|水印", group["name"], re.I)] if hide_watermark_layers else []
        if not hidden:
            yield document, False
            return
        layer = document.get_layer()
        document.set_layer(-1, basestate=layer.get("basestate"),
                           on=[xref for xref in layer.get("on", ()) if xref not in hidden],
                           off=sorted(set(layer.get("off", ())) | set(hidden)), rbgroups=layer.get("rbgroups"))
        with pymupdf.open(stream=document.tobytes(), filetype="pdf") as cleaned:
            yield cleaned, True


def _pdf_lines(page):
    for block in page.get_text("rawdict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]:
        for line in block.get("lines", []):
            chars = [char for span in line["spans"] for char in span["chars"]]
            yield line, chars, "".join(char["c"] for char in chars)


def _tile_shape(matrix: bytes) -> bool:
    a, b, c, d, *_ = map(float, matrix.split())
    return a > 0 and abs(b / a + .36397) < .001 and abs(b + c) < .001 and abs(a - d) < .001


def _tile_trace(span) -> bool:
    return abs(span["dir"][0] - .93969) < .001 and abs(span["dir"][1] + .34202) < .001 and abs(span["opacity"] - .0392) < .0001


def is_export_overlay(direction, span) -> bool:
    """识别导出平台的斜排低不透明度叠印，即使裁切页不包含编号。"""
    return abs(direction[1] + .34202) < .001 and 8 <= span.get("alpha", 255) <= 11


def legacy_pdf_export_lines(path):
    """用旧版落库的页码和块坐标定位叠印内容，保留同名的正文公司。"""
    found = {}
    with pymupdf.open(path) as pdf:
        flags = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
        for page in pdf:
            for block in page.get_text("dict", flags=flags)["blocks"]:
                stamps, body = set(), set()
                for line in block.get("lines", ()):
                    spans = line["spans"]
                    raw = "".join(part["text"] for part in spans).strip()
                    tiled = spans and all(is_export_overlay(line["dir"], part) for part in spans)
                    banner = bool(_EXPORT_NOTICE.fullmatch(raw)) or (
                        line["bbox"][0] >= page.rect.width * .52 and line["bbox"][1] <= page.rect.height * .17
                        and bool(_EXPORT_FIELDS.fullmatch(raw))
                    )
                    (stamps if tiled or banner else body).add(raw)
                if stamps - body:
                    found[(page.number+1, tuple(round(v, 1) for v in block["bbox"]))] = stamps - body
    return found


def export_lines_at(blocks, locator):
    if not blocks or not locator:
        return ()
    return blocks.get((locator.get("page"), tuple(locator.get("bbox", ()))), ())


def _body_trace(page):
    return [(
        span["font"], span["type"], span["opacity"], span["dir"], span["chars"],
    ) for span in page.get_texttrace() if not _tile_trace(span)]


def _remove_tiles(page) -> bool:
    doc = page.parent
    kind, value = doc.xref_get_key(page.xref, "Resources/ExtGState")
    if kind == "xref":
        value = doc.xref_object(int(value.split()[0]))
    states = {
        name for name, xref in _PROP_REF.findall(value.encode())
        if doc.xref_get_key(int(xref), "ca")[0] in {"int", "float"}
        and abs(float(doc.xref_get_key(int(xref), "ca")[1]) - .0392) < .0001
    }
    if not states:
        return False
    edits = {}
    for xref in page.get_contents():
        original = doc.xref_stream(xref)

        def remove(match):
            body = match.group("body")
            if (match.group("state") in states and _tile_shape(match.group("matrix"))
                    and re.search(rb"\bTj\b", body)
                    and not re.search(rb"(?:^|\s)(?:q|gs|Do|BI|re|sh|f\*?|S)(?:\s|$)", body)):
                return b"\n"
            return match.group()

        cleaned = _TILED_BLOCK.sub(remove, original)
        if cleaned != original:
            edits[xref] = (original, cleaned)
    if not edits:
        return False
    before = _body_trace(page)
    for xref, (_, cleaned) in edits.items():
        doc.update_stream(xref, cleaned)
    if _body_trace(page) == before and not any(_tile_trace(span) for span in page.get_texttrace()):
        return True
    for xref, (original, _) in edits.items():
        doc.update_stream(xref, original)
    return False


def _glyph_key(char):
    return char["c"], tuple(round(value, 1) for value in char["origin"])


def _export_ranges(page, line, raw):
    ranges = list(NUMERIC_ID.finditer(raw))
    x, y, *_ = line["bbox"]
    right_header = x >= page.rect.width * .52 and y <= page.rect.height * .17
    if _EXPORT_NOTICE.fullmatch(raw) or right_header and _EXPORT_FIELDS.fullmatch(raw):
        return [(0, len(raw))]
    if _PRINT_STAMP.fullmatch(raw):
        return [(0, len(raw))]
    return [(match.start(), match.end()) for match in ranges]


def clean_numeric_pdf_page(page) -> bool:
    """原位清洗内存中的显示页，核对正文后才允许调用方导出。"""
    # 某些裁切页只露出水印边角，仍能用模板的绘制状态识别。
    changed = _remove_tiles(page)
    matches = [(line, chars, _export_ranges(page, line, raw)) for line, chars, raw in _pdf_lines(page)]
    if not any(found for _, _, found in matches):
        return changed

    glyphs = []
    expected = []
    for line, chars, found in matches:
        if not found:
            expected.extend(_glyph_key(char) for char in chars if not char["c"].isspace())
            continue
        if found == [(0, len(chars))] and abs(line["dir"][1]) < .001:
            glyphs.append(pymupdf.Rect(line["bbox"]))
            continue
        targets = {index for start, end in found for index in range(start, end)}
        for index, char in enumerate(chars):
            if char["c"].isspace():
                continue
            if index not in targets:
                expected.append(_glyph_key(char))
                continue
            rect = pymupdf.Rect(char["bbox"])
            if rect.is_empty:
                continue
            x, y = (rect.x0 + rect.x1) / 2, (rect.y0 + rect.y1) / 2
            glyphs.append(pymupdf.Rect(x - .15, y - .15, x + .15, y + .15))
    if not glyphs:
        return changed

    # 对普通编排使用单字符定位。透明擦除保留图形与图像，核对正文通过后才返回。
    for rect in glyphs:
        page.add_redact_annot(rect, fill=False, cross_out=False)
    page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE)
    after = Counter(_glyph_key(char) for _, chars, _ in _pdf_lines(page)
                    for char in chars if not char["c"].isspace())
    if after != Counter(expected):
        raise ValueError("数字水印与正文位置重叠，无法安全生成 PDF 显示稿")
    return True


def numeric_pdf_display(path: str) -> bytes | None:
    """返回系统展示或下载的副本，原件文件始终只读。"""
    with open_resume_pdf(path) as (pdf, changed):
        for page in pdf:
            changed = clean_numeric_pdf_page(page) or changed
        return pdf.tobytes(garbage=4, deflate=True) if changed else None
