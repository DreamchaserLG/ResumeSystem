"""覆盖原文段落、Word 标签和值的坐标，以及 PDF 区域补读。"""
import pymupdf
from docx import Document
from PIL import Image

from app.core.extraction import extract_document
from app.core.resume_text import clean_resume_prose, clean_resume_title, join_resume_text, source_paragraph_text, valid_work_company
from app.parsing.docx_parser import parse_docx
from app.parsing.ir import ParsedDocument, Span
from app.parsing.paragraphs import mark_page_paragraphs
from app.parsing.pdf_parser import parse_pdf
from app.parsing.pdf_regions import enrich_pdf_regions
from app.parsing.pipeline import enrich_pdf_with_ocr


def test_word_form_and_title_use_original_evidence(tmp_path):
    path = tmp_path / "resume.docx"
    doc = Document()
    doc.sections[0].footer.paragraphs[0].text = "测试页脚"
    doc.add_paragraph("教育经历")
    for key, value in (("学校", "南山大学"), ("学历", "本科"), ("专业", "统计学")):
        row = doc.add_table(rows=1, cols=2).rows[0]
        row.cells[0].text, row.cells[1].text = key, value
    for line in ("工作经历", "公司：示例科技有限公司", "岗位：报表分析助理 [2年6个月]", "公司：示例数据有限公司", "岗位：[3年]"):
        doc.add_paragraph(line)
    doc.save(path)
    parsed = parse_docx(str(path))
    records = extract_document(parsed, {}, {}, {})
    education, = [r for r in records if r.kind == "education"]
    assert education.fields["education.major"] == "统计学"
    source, = education.sources["education.major"]
    assert parsed.spans[source.span-1].raw_text == "专业 | 统计学"
    assert parsed.spans[source.span-1].raw_text[source.start:source.end] == "统计学"
    first, second = [r for r in records if r.kind == "work"]
    title, = first.sources["work.title"]
    assert parsed.spans[title.span-1].raw_text[title.start:title.end] == "报表分析助理"
    assert first.fields["work.title"] == "报表分析助理"
    assert "work.title" not in second.fields
    assert second.issues["work.title"][0] == "pending_review"


def test_ocr_paragraphs_keep_soft_wrap_and_real_break():
    lines = ["工作经历", "公司：示例科技有限公司", "负责库存核", "对。月底交接。", "逐项登记本期报表。"]
    doc = ParsedDocument(spans=[Span("text", value, {"page": 1, "bbox": [10, y, 150, y + 20]}, "ocr",
                                     ocr_confidence=0.99, reading_order=i)
                                for i, (value, y) in enumerate(zip(lines, [10, 42, 74, 106, 170]), 1)]).finalize()
    mark_page_paragraphs(doc)
    work, = [r for r in extract_document(doc, {}, {}, {}) if r.kind == "work"]
    assert join_resume_text(source_paragraph_text(s.value, s.paragraph_start)
                            for s in work.sources["work.description"]) == "负责库存核对。月底交接。\n逐项登记本期报表。"


def test_UT_S04_06_repeated_work_heading_and_duplicate_description():
    first = ["工作经历", "公司：示例科技有限公司", "时间：2022.01–2024.12", "负责库存核"]
    second = ["工作经历", "对，保障流程正常运行。", "每月独立核对采购与工单。", "每月独立核对采购与工单。",
              "公司：另一家公司", "时间：2020.01–2021.12", "负责设备维护。"]
    doc = ParsedDocument(spans=[
        Span("text", line, {"page": page}, "pdf_text", reading_order=order)
        for page, lines in enumerate((first, second), 1) for order, line in enumerate(lines, 1)
    ]).finalize()
    work = [record for record in extract_document(doc, {}, {}, {}) if record.kind == "work"]
    assert [record.fields["work.company"] for record in work] == ["示例科技有限公司", "另一家公司"]
    assert join_resume_text(src.value for src in work[0].sources["work.description"]) == (
        "负责库存核对，保障流程正常运行。每月独立核对采购与工单。"
    )


def test_UT_S04_17_work_description_excludes_repeated_title_and_export_metadata():
    assert clean_resume_title("[7年5个月") is None
    assert clean_resume_title("总账会计") == "总账会计"
    parts = ["会计\n会计", "个月]食品/饮料 | 50-150人 | 外资工作描述：负责经销商",
             "应收核算。", "\n每月向业务部门汇报。", "每月向业务部门汇报。"]
    expected = "负责经销商应收核算。\n每月向业务部门汇报。"
    assert clean_resume_prose(parts,headers=("会计",),work=True) == expected
    assert clean_resume_prose([expected],headers=("会计",),work=True,preserve_breaks=True) == expected


def test_UT_S04_18_company_heading_fragment_and_duties_are_not_organization_names():
    assert valid_work_company("香港中文大学（深圳）医院")
    assert valid_work_company("华特力科(北京)商贸有限公司")
    assert not valid_work_company("创业经历")
    assert not valid_work_company("教育经历南京审计大学")
    assert not valid_work_company("深圳)医院")
    assert not valid_work_company("项目管理与成果转化 - 建立科研体系 - 促进了医院")


def test_pdf_region_keeps_page_coordinates_and_native_layer(tmp_path, monkeypatch):
    image = tmp_path / "scan.png"
    scan = Image.new("RGB", (300, 220), "white")
    scan.putpixel((20, 20), (0, 0, 0))
    scan.save(image)
    path = tmp_path / "combined.pdf"
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=500, height=600)
        page.insert_text((30, 50), "This text is long enough to keep the native PDF layer.")
        page.insert_image(pymupdf.Rect(120, 150, 420, 370), filename=str(image))
        pdf.save(path)
    parsed = parse_pdf(str(path))
    monkeypatch.setattr("app.parsing.pdf_regions.ocr_page", lambda _: {
        "lines": [{"text": "工作经历", "score": .99, "bbox": [10, 12, 90, 30]}],
    })
    enrich_pdf_regions(parsed, str(path), pages=set())
    assert [s.extraction_method for s in parsed.spans] == ["pdf_text"]
    enrich_pdf_regions(parsed, str(path), pages={1})
    assert [s.extraction_method for s in parsed.spans] == ["pdf_text", "ocr"]
    assert parsed.spans[1].locator == {"page": 1, "bbox": [343, 428, 423, 446], "ocr_dpi": 200}


def test_null_glyphs_are_removed_before_fields_keep_their_offsets():
    raw = "\0姓名：周宁\n工作经历"
    document = ParsedDocument(spans=[Span("text", raw, {"page": 1, "paragraph_starts": [7]}, "pdf_text")]).finalize()
    profile = extract_document(document, {}, {}, {})[0]
    span = document.spans[0]
    source, = profile.sources["profile.name"]
    assert span.raw_text == " 姓名：周宁\n工作经历"
    assert len(span.raw_text) == len(raw)
    assert span.raw_text[source.start:source.end] == raw[source.start:source.end] == "周宁"
    assert span.locator["paragraph_starts"] == [7]


def test_ocr_memory_retry_keeps_the_actual_render_scale(tmp_path, monkeypatch):
    path = tmp_path / "long-scan.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page(width=600, height=1500)
        pdf.save(path)
    doc = ParsedDocument(meta={"ocr_pages": [1]})
    attempts = []

    def parse_image(image, _mime):
        attempts.append(image)
        if len(attempts) == 1:
            raise MemoryError
        return ParsedDocument(spans=[Span("text", "工作经历", {"page": 1, "bbox": [4, 8, 80, 22]}, "ocr",
                                          ocr_confidence=.99)])

    monkeypatch.setattr("app.parsing.pipeline._parse_image", parse_image)
    enrich_pdf_with_ocr(doc, str(path))
    assert len(attempts) == 2
    span, = doc.spans
    assert span.locator == {"page": 1, "bbox": [4, 8, 80, 22], "ocr_dpi": 144}


def test_UT_S04_09_repeat_appointment_keeps_roles_and_cross_page_evidence():
    from app.core.resume_pipeline import _detail

    pages = (
        ("工作经历", "示例科技有限公司 2022.01–至今 后端工程师", "负责库存核"),
        ("工作经历", "导出企业有限公司 2020.01–2021.12 开发工程师", "开发报表。",
         "示例科技有限公司 2022.01–至今 后端工程师", "对，保障流程。",
         "示例科技有限公司 2020.01–2021.12 项目助理", "交接历史项目。"),
    )
    document = ParsedDocument(spans=[
        Span("text", line, {"page": number}, "ocr", reading_order=index, ocr_confidence=.99)
        for number, lines in enumerate(pages, 1) for index, line in enumerate(lines, 1)
    ]).finalize()
    works = [record for record in extract_document(document, {}, {}, {}) if record.kind == "work"]
    assert [record.fields.get("work.title") for record in works] == ["后端工程师", "开发工程师", "项目助理"]
    assert _detail(works[0], {})["description"] == "负责库存核对，保障流程。"
    for record in works:
        for sources in record.sources.values():
            for source in sources:
                span = document.spans[source.span - 1]
                assert span.raw_text[source.start:source.end] == source.value


def test_UT_S04_10_dated_work_block_captures_company_without_org_suffix():
    for method, confidence in (("pdf_text", None), ("ocr", .99)):
        for block, expected in (
            ("示例云计算事业部\n信息技术\n系统工程师\n2022.01–2024.12（3年）", "示例云计算事业部"),
            ("采购管理数据组\n负责每日核查\n2022.01–2024.12（3年）", None),
        ):
            previous = "旧工作单位有限公司 2019.03–2021.12 工程师"
            document = ParsedDocument(spans=[
                Span("text", "工作经历", {"page": 1}, method, ocr_confidence=confidence, reading_order=1),
                Span("text", previous, {"page": 1}, method, ocr_confidence=confidence, reading_order=2),
                Span("text", block, {"page": 1}, method, ocr_confidence=confidence, reading_order=3),
            ]).finalize()
            work = [record for record in extract_document(document, {}, {}, {}) if record.kind == "work"]
            assert [record.fields.get("work.company") for record in work] == ["旧工作单位有限公司", expected]
            if expected:
                company, = work[1].sources["work.company"]
                period, = work[1].sources["work.period"]
                assert block[company.start:company.end] == expected
                assert block[period.start:period.end] == "2022.01–2024.12"
            else:
                assert "负责每日核查" in work[0].fields["work.description"]
