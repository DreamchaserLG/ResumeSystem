"""水印清洗回归测试。

固定用例来自真实库（10.162.0.134 / resume_ai）随机抽取的 PDF，实测分布：
  - 13/25 水印包在 `zp_watermark` 图层块内 → 内容流块删除，正文 100% 不变
  - 12/25 无水印 → 原样通过
  - 个别文件水印以编码字形散落（无 OCG）→ 只能解析层过滤，不强删文件

本地跑：.venv/bin/python -m pytest tests/test_watermark.py -v
无网络时自动跳过联网用例，只跑规则单测。
"""
import urllib.parse
import urllib.request

import pymupdf
import pytest

from app.parsing.watermark import (
    detect_pdf_watermark,
    is_watermark_text,
    read_pdf_text_without_watermark,
    strip_pdf_watermark,
)

# (resume_id, file_url) —— 均为含图层水印的真实样本
LAYERED_SAMPLES = [
    (3583, "/profile/moka/2026/10/15/牛女士_20261015090024_369.pdf"),
    (1762, "/profile/moka/2026/08/14/unknown_20260814090019_480.pdf"),
    (2374, "/profile/moka/2026/09/04/张君杰_20260904090037_685.pdf"),
    (2238, "/profile/moka/2026/08/28/杨先生_20260828090041_313.pdf"),
]
HOST = "http://10.162.0.134"


@pytest.mark.parametrize(
    "text,expected",
    [
        ("3817e33b8a9eb6171HF72Nm1FlJVxIy8WfyeWOOhmfHTNBhh2Q~~", True),
        ("df7960c785cac13b1HN739m-E1FZwIi-VvyYWOCrlv_XPxVh", True),
        ("1db5f9d76c32fae21Hx429y0FlVWw46-Uv2dWOOhmfHTNBhh2Q", True),
        ("017ec3a7a07b695e03V42d60FldTx4S8UPqXWOOhmfHTNBhh2Q", True),
        ("~", True),
        ("~~", True),
        # 以下均为正文，不能误杀
        ("Nanyang Technological University · Media and Communication", False),
        ("Attention-Interest-Desire-Action", False),
        ("Session / ContextPolicy / ModelClient / Tool", False),
        ("Dissertation: HR Localization and Compliance", False),
        ("杨凌曼", False),
    ],
)
def test_is_watermark_text(text, expected):
    assert is_watermark_text(text) is expected


def _fetch(path: str) -> bytes:
    try:
        return urllib.request.urlopen(HOST + urllib.parse.quote(path), timeout=20).read()
    except Exception as exc:  # 无网络 / 服务器不可达
        pytest.skip(f"取不到原件：{exc}")


@pytest.mark.parametrize("rid,path", LAYERED_SAMPLES)
def test_strip_layered_sample_keeps_body_byte_exact(rid, path, tmp_path):
    src = tmp_path / f"{rid}.pdf"
    src.write_bytes(_fetch(path))

    before, wm_before = read_pdf_text_without_watermark(str(src))
    assert wm_before > 0, "该样本应含水印"

    removed, blocks, out = strip_pdf_watermark(str(src), str(tmp_path / f"{rid}_clean.pdf"))
    assert blocks > 0 and out is not None
    assert removed > 0

    after, wm_after = read_pdf_text_without_watermark(out)
    assert wm_after == 0, "清理后不应残留水印"
    assert after == before, "正文必须逐字符不变（不能误删重叠正文）"
    assert detect_pdf_watermark(out) == 0


def test_no_watermark_file_is_untouched(tmp_path):
    """无水印文件应返回 (0, 0, None) 且不生成输出文件。"""
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Hello resume without watermark")
    src = tmp_path / "plain.pdf"
    doc.save(str(src))
    doc.close()

    assert detect_pdf_watermark(str(src)) == 0
    dst = tmp_path / "plain_out.pdf"
    removed, blocks, out = strip_pdf_watermark(str(src), str(dst))
    assert (removed, blocks, out) == (0, 0, None)
    assert not dst.exists()
