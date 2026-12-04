"""Names with visual spacing retain a pointer to the exact PDF heading."""
import pytest

from app.core.extraction import extract_document
from app.parsing.ir import ParsedDocument, Span


@pytest.mark.parametrize("text,source_text", [
    ("周\n宁", "周\n宁"),
    ("周 宁", "周 宁"),
    ("姓名：周 宁", "周 宁"),
])
def test_pdf_heading_name_spacing(text, source_text):
    doc = ParsedDocument(spans=[Span("heading", text, {"page": 1}, "pdf_text", reading_order=1)]).finalize()
    profile = extract_document(doc, {}, {}, {})[0]
    evidence, = profile.sources["profile.name"]
    assert profile.fields["profile.name"] == "周宁"
    assert doc.spans[0].raw_text[evidence.start:evidence.end] == source_text


def test_does_not_join_independent_headings():
    doc = ParsedDocument(spans=[Span("heading", "技能\n教育", {"page": 1}, "pdf_text", reading_order=1)]).finalize()
    assert all("profile.name" not in record.fields for record in extract_document(doc, {}, {}, {}))


def test_explicit_name_after_document_title_and_unlabeled_heading():
    doc = ParsedDocument(spans=[
        Span("heading", "演示简历", {"page":1}, "pdf_text", reading_order=1),
        Span("heading", "个人档案", {"page":1}, "pdf_text", reading_order=2),
        Span("text", "姓名：沈嘉禾", {"page":1}, "pdf_text", reading_order=3),
    ]).finalize()
    profile = extract_document(doc, {}, {}, {})[0]
    assert profile.fields["profile.name"] == "沈嘉禾"
    assert "profile.name" not in profile.issues
    assert [source.value for source in profile.sources["profile.name"]] == ["沈嘉禾"]


def test_compressed_spacing_labels_are_recognized():
    # 中文模板常用字间距排版（"姓    名：潘洁"），norm 只压成单空格，靠无空格索引命中
    doc = ParsedDocument(spans=[
        Span("text", "姓    名：潘洁", {"page": 1}, "pdf_text", reading_order=1),
    ]).finalize()
    profile, = extract_document(doc, {}, {}, {})
    assert profile.fields["profile.name"] == "潘洁"
    assert "profile.name" not in profile.issues


def test_UT_S04_11_unlabelled_ocr_heading_needs_name_corroboration():
    for text, filename, expected in (
        ("信息员", "周宁_123.pdf", None),
        ("周宁", "upload.pdf", None),
        ("周宁", "周宁_123.pdf", "周宁"),
        ("姓名：周宁", "upload.pdf", "周宁"),
    ):
        document = ParsedDocument(
            spans=[Span("heading", text, {"page": 1}, "ocr", ocr_confidence=.99)],
            meta={"original_filename": filename},
        ).finalize()
        profile = extract_document(document, {}, {}, {})[0]
        assert profile.fields.get("profile.name") == expected
        if expected:
            evidence, = profile.sources["profile.name"]
            assert text[evidence.start:evidence.end] == expected


def test_compressed_spacing_section_heading_switches_section():
    doc = ParsedDocument(spans=[
        Span("heading", "工 作 经 历", {"page": 1}, "pdf_text", reading_order=1),
        Span("text", "2020.01–2024.12 示例科技有限公司", {"page": 1}, "pdf_text", reading_order=2),
    ]).finalize()
    records = extract_document(doc, {}, {}, {})
    assert any(record.kind == "work" for record in records)


def test_tight_indexes_mirror_the_spaced_tables():
    from app.core.extraction import SECTION_TIGHT, TIGHT_LABELS
    assert TIGHT_LABELS["姓名"] == "profile.name"
    assert TIGHT_LABELS["desiredposition"] == "profile.target_role"
    assert SECTION_TIGHT["工作经历"] == "work"


def test_resume_narrative_keeps_bullets_dates_unknown_labels_and_skill_text():
    lines = [
        "工作经历", "2020.01–2024.12 示例科技有限公司",
        "工作内容：负责 2022.01–2023.12 的系统升级；",
        "• 带领团队支持示例集团", "交付完整流程。",
        "响应预案：完成首段和末段。", "项目经历", "项目名称：示例平台",
        "项目职责：完成接口设计；负责投产交接。",
        "专业技能", "掌握未收录的专有工具与端到端操作。",
        "自我评价：前半句", "接到最后一行。",
    ]
    doc = ParsedDocument(spans=[
        Span("text", line, {"page":1}, "pdf_text", reading_order=i)
        for i,line in enumerate(lines,1)
    ]).finalize()
    records = extract_document(doc, {}, {}, {})
    work, = [record for record in records if record.kind=="work"]
    assert work.fields["work.company"]=="示例科技有限公司"
    assert [src.value for src in work.sources["work.description"]]==lines[2:6]
    project, = [record for record in records if record.kind=="project"]
    assert [src.value for src in project.sources["project.description"]]==[lines[8]]
    skills, = [record for record in records if record.kind=="skill"]
    assert skills.sources["skill.description"][0].value==lines[10]
    summary, = [record for record in records if record.kind=="summary"]
    assert [src.value for src in summary.sources["profile.summary"]]==lines[11:]
