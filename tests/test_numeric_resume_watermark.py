"""数字水印、正文和原件一致性验收。"""
from hashlib import sha256
import json

import pymupdf
from docx import Document
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.api import uploads
from app.core.db import owner_engine
from app.core.extraction import extract_document
from app.core.storage import read_file, save_preview
from app.main import app
from app.parsing.docx_parser import parse_docx
from app.parsing.ir import ParsedDocument, Span
from app.parsing.pdf_parser import parse_pdf
from app.parsing.preview import render_full_page
from app.parsing.watermark import NUMERIC_ID, export_lines_at, legacy_pdf_export_lines, numeric_pdf_display, strip_export_text
from conftest import sign_in
from worker.tasks.parse import process_resume


def synthetic_pdf(*, include_name=True):
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        lines = ["工作经历", "公司：示例科技有限公司", "岗位：应用工程师",
                 "时间：2020.01–2024.12", "负责平台开发和维护，确保原文成段。"]
        if include_name:
            lines.insert(0, "姓名：合成测试")
        for y, line in enumerate(lines, 1):
            page.insert_text((45, 32*y), line, fontname="china-s", fontsize=12)
        page.insert_text((45, 250), "ID", fontsize=12)
        page.insert_text((57, 250), ":", fontname="cour", fontsize=12)
        page.insert_text((65, 250), "246810", fontsize=12)
        page.insert_text((45, 271), "GRID: 2048, ID: ABC", fontsize=12)
        for y, banner in enumerate(["应聘公司：导出抬头企业", "应聘时间：2026.06.16 - 活跃时间：2026.06.22",
                                    "仅供招聘专用，企业应尽保密义务，禁止外传"], 1):
            page.insert_text((350, 22*y), banner, fontname="china-s", fontsize=9)
        return pdf.tobytes()


def test_UT_S04_01_pdf_render_and_extraction(tmp_path):
    source = tmp_path / "synthetic.pdf"
    source.write_bytes(synthetic_pdf())
    digest = sha256(source.read_bytes()).digest()
    clean = numeric_pdf_display(str(source))
    assert clean is not None
    with pymupdf.open(stream=clean, filetype="pdf") as pdf:
        assert not NUMERIC_ID.search(pdf[0].get_text())
        assert "GRID: 2048, ID: ABC" in pdf[0].get_text()
        assert "负责平台开发和维护，确保原文成段。" in pdf[0].get_text()
        assert "公司：示例科技有限公司" in pdf[0].get_text()
        assert "导出抬头企业" not in pdf[0].get_text()
        assert "应聘时间" not in pdf[0].get_text()
        assert "禁止外传" not in pdf[0].get_text()
    derived = tmp_path / "clean.pdf"
    derived.write_bytes(clean)
    assert render_full_page(str(source), "application/pdf", 1) == render_full_page(str(derived), "application/pdf", 1)
    parsed = parse_pdf(str(source))
    assert all(not NUMERIC_ID.search(span.raw_text) for span in parsed.spans if span.raw_text)
    assert sha256(source.read_bytes()).digest() == digest


def test_UT_S04_02_word_runs_and_legacy_offsets(tmp_path):
    doc = Document()
    paragraph = doc.add_paragraph()
    for part in ["负责库存核对 ", "ID", "：", "246810 ", "并登记报表。"]:
        paragraph.add_run(part)
    source = tmp_path / "synthetic.docx"
    doc.save(source)
    assert parse_docx(str(source)).spans[0].raw_text == "负责库存核对  并登记报表。"
    original = "项目经历\nID： 246810 2026-12-04\n维护核心服务"
    clean = strip_export_text(original, preserve_offsets=True)
    assert len(clean) == len(original)
    assert clean[original.index("维护"):] == "维护核心服务"
    assert "2026-12-04" not in clean


def test_UT_S04_03_name_evidence_requires_original_text():
    doc = ParsedDocument(meta={"original_filename": "许知远_1245.pdf"}, spans=[
        Span("heading", "个人简历", {"page": 1}, "pdf_text"),
        Span("text", "许 知 远  ·  技术顾问", {"page": 1}, "pdf_text", reading_order=1),
    ]).finalize()
    profile = extract_document(doc, {}, {}, {})[0]
    assert profile.fields["profile.name"] == "许知远"
    evidence, = profile.sources["profile.name"]
    assert doc.spans[evidence.span - 1].raw_text[evidence.start:evidence.end] == "许 知 远"

    doc.meta["original_filename"] = "虚构名_1245.pdf"
    profile = extract_document(doc, {}, {}, {})[0]
    assert "profile.name" not in profile.fields

    unnamed = ParsedDocument(spans=[
        Span("heading", "个\n人\n简\n历", {"page": 1}, "pdf_text"),
        Span("heading", "候选人", {"page": 1}, "pdf_text"),
        Span("text", "姓名：未 命 名", {"page": 1}, "pdf_text"),
    ]).finalize()
    assert "profile.name" not in extract_document(unnamed, {}, {}, {})[0].fields


def test_UT_S04_05_same_company_in_body_is_preserved(tmp_path):
    source = tmp_path / "same-company.pdf"
    company = "示例百货商店股份有限公司"
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((52, 64), company, fontname="china-s", fontsize=12)
        point = pymupdf.Point(55, 190)
        page.insert_text(point, company, fontname="china-s", fontsize=12, fill_opacity=.0392,
                         morph=(point, pymupdf.Matrix(20)))
        pdf.save(source)
    marks = legacy_pdf_export_lines(str(source))
    with pymupdf.open(source) as pdf:
        blocks = pdf[0].get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]
    body, tiled = ({"page": 1, "bbox": [round(v, 1) for v in block["bbox"]]} for block in blocks)
    assert strip_export_text(company, marked_lines=export_lines_at(marks, body)) == company
    assert strip_export_text(company, marked_lines=export_lines_at(marks, tiled), preserve_offsets=True) == " " * len(company)
    parsed = parse_pdf(str(source))
    assert parsed.meta["parse_path"] == "watermark"
    assert [span.raw_text for span in parsed.spans] == [company]


def login(client, email, password):
    reply = sign_in(client, {"email": email, "password": password})
    assert reply.status_code == 200, reply.text
    return {"X-Session-Token": reply.json()["token"]}


def test_ST_S04_01_pdf_api_grants_preservation_and_legacy_preview(monkeypatch):
    monkeypatch.setattr(uploads, "schedule_parse", lambda version: process_resume.run(version))
    data = synthetic_pdf()
    with TestClient(app) as client:
        hr = login(client, "hr.tech@company.internal", "hr123456")
        other = login(client, "hr.market@company.internal", "dev123456")
        uploaded = client.post("/api/v1/applications?job_id=1", headers=hr,
                               files={"file": ("synthetic.pdf", data, "application/pdf")})
        assert uploaded.status_code == 202, uploaded.text
        ids = uploaded.json()
        base = f"/api/v1/hr/applications/{ids['application_id']}"
        detail = client.get(base, headers=hr)
        assert detail.status_code == 200, detail.text
        assert "负责平台开发和维护" in detail.text
        assert "246810" not in detail.text
        assert "导出抬头企业" not in detail.text
        preview = client.get(base + "/preview?layout=original", headers=hr)
        assert preview.status_code == 200
        test_avatar = save_preview(preview.content, f"test-avatar-{ids['version_id']}")
        with owner_engine.begin() as cn:
            cn.execute(text("UPDATE resume_version SET avatar_key=:key WHERE id=:v"),
                       {"key": test_avatar, "v": ids["version_id"]})
        assert client.get(base + "/avatar", headers=hr).content == preview.content
        assert client.get(base + "/avatar", headers=other).status_code == 404
        masked = client.get(base + "/preview?layout=masked", headers=hr)
        assert masked.status_code == 200
        assert client.get(base + "/preview?layout=original", headers=other).status_code == 404
        assert client.get(base + "/original", headers=hr).status_code == 404
        inline = client.get(base + "/original?inline=true", headers=hr)
        assert inline.status_code == 200, inline.text[:120]
        with pymupdf.open(stream=inline.content, filetype="pdf") as clean:
            assert not NUMERIC_ID.search(clean[0].get_text())
        with owner_engine.connect() as cn:
            key, digest, parse_path, elapsed = cn.execute(text("""
                SELECT d.object_key,d.sha256,v.parse_path,v.parse_duration_ms
                FROM resume_version v JOIN resume_document d ON d.id=v.document_id
                WHERE v.id=:v
            """), {"v": ids["version_id"]}).one()
            assert parse_path == "watermark" and elapsed >= 0
            assert sha256(data).hexdigest() == digest
            assert read_file(key) == data
            assert not any(NUMERIC_ID.search(s) for s in cn.execute(text("""
                SELECT raw_text FROM resume_source_span WHERE version_id=:v AND raw_text IS NOT NULL
            """), {"v": ids["version_id"]}).scalars())


def test_ST_S04_02_missing_name_filter_admin_correction_and_reparse(monkeypatch):
    monkeypatch.setattr(uploads, "schedule_parse", lambda version: process_resume.run(version))
    monkeypatch.setattr("app.api.hr.schedule_parse", lambda version: process_resume.run(version))
    with TestClient(app) as client:
        hr = login(client, "hr.tech@company.internal", "hr123456")
        admin = login(client, "admin@company.internal", "admin123")
        uploaded = client.post("/api/v1/applications?job_id=1", headers=hr,
                               files={"file": ("unnamed.pdf", synthetic_pdf(include_name=False), "application/pdf")})
        assert uploaded.status_code == 202, uploaded.text
        ids = uploaded.json()
        base = f"/api/v1/hr/applications/{ids['application_id']}"
        detail = client.get(base + "?include_card=true", headers=admin).json()
        assert detail["name"] is None
        assert detail["name_record_no"] is not None
        query = {"application_id": ids["application_id"], "missing_name": True}
        search = "/api/v1/hr/resume-cards/search?workspace_view=true"
        result = client.post(search, headers=admin, json=query)
        assert result.status_code == 200, result.text
        assert [item["id"] for item in result.json()["items"]] == [ids["application_id"]]
        correction = {"version_id": ids["version_id"], "record_no": detail["name_record_no"],
                      "field_key": "profile.name", "action": "correct", "reason": "管理员核对后补录", "value": "合成姓名"}
        assert client.post(base + "/corrections", headers=hr, json=correction).status_code == 403
        named = client.post(base + "/corrections", headers=admin, json=correction)
        assert named.status_code == 200, named.text
        assert client.post(search, headers=admin, json=query).json()["total"] == 0
        assert client.post(base + "/reparse", headers=admin).status_code == 202
        detail = client.get(base, headers=admin).json()
        assert detail["name"] == "合成姓名"
        assert any(item["field_key"] == "profile.name" and item["extraction_method"] == "manual"
                   for item in detail["evidence"])


def test_ST_S04_03_legacy_work_heading_uses_original_block_location(monkeypatch):
    monkeypatch.setattr(uploads, "schedule_parse", lambda version: process_resume.run(version))
    stamp = "示例平台导出公司有限公司"
    with pymupdf.open(stream=synthetic_pdf(), filetype="pdf") as pdf:
        point = pymupdf.Point(65, 630)
        pdf[0].insert_text(point, stamp, fontname="china-s", fontsize=12, fill_opacity=.0392,
                           morph=(point, pymupdf.Matrix(20)))
        block = next(block for block in pdf[0].get_text("blocks") if block[4].strip() == stamp)
        locator = json.dumps({"page": 1, "bbox": [round(value, 1) for value in block[:4]]})
        data = pdf.tobytes()
    with TestClient(app) as client:
        hr = login(client, "hr.tech@company.internal", "hr123456")
        uploaded = client.post("/api/v1/applications?job_id=1", headers=hr,
                               files={"file": ("legacy-work.pdf", data, "application/pdf")})
        assert uploaded.status_code == 202, uploaded.text
        ids = uploaded.json()
        with owner_engine.begin() as cn:
            params = {"v": ids["version_id"], "stamp": stamp, "locator": locator}
            cn.execute(text("""
                UPDATE resume_version SET parser_version='pdf-text-v4',parse_path=NULL,parse_duration_ms=NULL WHERE id=:v
            """), params)
            # 构造旧规则曾落库的叠印证据，使用原件的真实块坐标。
            span_no = cn.execute(text("""
                INSERT INTO resume_source_span(version_id,span_no,span_kind,raw_text,locator,extraction_method,reading_order)
                SELECT :v,max(span_no)+1,'heading',:stamp,CAST(:locator AS jsonb),'pdf_text',max(reading_order)+1
                FROM resume_source_span WHERE version_id=:v RETURNING span_no
            """), params).scalar_one()
            inserted = cn.execute(text("""
                INSERT INTO resume_evidence_link(version_id,record_no,field_key,span_no,start_offset,end_offset)
                SELECT version_id,record_no,'work.company',:span,0,:length
                FROM resume_work WHERE version_id=:v AND company='示例科技有限公司'
            """), {"v": ids["version_id"], "span": span_no, "length": len(stamp)})
            assert inserted.rowcount == 1
        detail = client.get(f"/api/v1/hr/applications/{ids['application_id']}?include_card=true", headers=hr)
        assert detail.status_code == 200, detail.text
        assert stamp not in detail.text
        assert any(field["field_key"] == "work.company" and field["text"] == "示例科技有限公司"
                   for field in detail.json()["evidence"])


def test_UT_S04_07_pdf_routes_without_changing_evidence(tmp_path, monkeypatch):
    from PIL import Image
    from app.parsing import pipeline

    plain = tmp_path / "plain.pdf"
    marked = tmp_path / "marked.pdf"
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        for y, value in enumerate(("姓名：周宁", "教育经历", "南山大学 本科", "工作经历",
                                   "示例科技有限公司 2022.01–至今 平台工程师"), 1):
            page.insert_text((35, 30 * y), value, fontname="china-s")
        pdf.save(plain)
        hidden = pdf.add_ocg("zp_watermark")
        page.insert_text((360, 30), "应聘公司：导出企业", fontname="china-s", oc=hidden)
        page.insert_text((360, 60), "ID: 928641")
        pdf.save(marked)
    original_cleanup = pipeline.clean_numeric_pdf_page
    calls = []

    def record_cleanup(page):
        calls.append(page.number)
        return original_cleanup(page)

    monkeypatch.setattr("app.parsing.pipeline.clean_numeric_pdf_page", record_cleanup)
    fields = []
    from worker.tasks.parse import parse_resume_source

    for path, expected in ((plain, "fast"), (marked, "watermark")):
        parsed, _ = parse_resume_source(str(path), "application/pdf")
        assert parsed.meta["parse_path"] == expected
        if expected == "fast":
            assert not calls
        assert not any("928641" in (s.raw_text or "") or "导出企业" in (s.raw_text or "") for s in parsed.spans)
        records = extract_document(parsed, {}, {}, {})
        fields.append([(record.kind, record.fields, record.sources) for record in records])
    assert fields[0] == fields[1]
    assert fields[0][0][1]["profile.name"] == "周宁"
    assert any(record.get("work.company") == "示例科技有限公司" for _, record, _ in fields[0])

    scan = tmp_path / "scan.png"
    Image.new("RGB", (500, 600), "white").save(scan)
    scanned = tmp_path / "scanned.pdf"
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=500, height=600)
        page.insert_image(page.rect, filename=str(scan))
        pdf.save(scanned)
    assert parse_pdf(str(scanned)).meta["ocr_pages"] == [1]


def test_UT_S04_08_docx_detects_split_ids_and_export_notices(tmp_path):
    path = tmp_path / "routes.docx"
    doc = Document()
    doc.add_paragraph("姓名：周宁")
    doc.add_paragraph("工作经历")
    doc.add_paragraph("公司：示例科技有限公司")
    doc.save(path)
    plain = parse_docx(str(path))
    assert plain.meta["parse_path"] == "fast"

    doc.sections[0].footer.paragraphs[0].text = "仅供招聘专用"
    doc.add_paragraph("ID：")
    doc.add_paragraph("246810")
    table = doc.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "应聘公司：导出企业"
    table.rows[0].cells[1].text = "负责平台维护。"
    split = table.add_row()
    split.cells[0].text = "ID："
    split.cells[1].text = "864209"
    doc.add_paragraph("应聘公司：导出企业 | 公司：示例科技有限公司")
    doc.save(path)
    marked = parse_docx(str(path))
    assert marked.meta["parse_path"] == "watermark"
    assert not any(any(needle in s.raw_text for needle in ("招聘专用", "ID", "246810", "864209", "导出企业"))
                   for s in marked.spans)
    assert any("负责平台维护" in s.raw_text for s in marked.spans)
    assert any("公司：示例科技有限公司" in s.raw_text for s in marked.spans)
