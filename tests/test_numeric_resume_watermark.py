"""数字水印、正文和原件一致性验收。"""
from hashlib import sha256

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
            key, digest = cn.execute(text("""
                SELECT d.object_key,d.sha256 FROM resume_version v JOIN resume_document d ON d.id=v.document_id
                WHERE v.id=:v
            """), {"v": ids["version_id"]}).one()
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
        data = pdf.tobytes()
    with TestClient(app) as client:
        hr = login(client, "hr.tech@company.internal", "hr123456")
        uploaded = client.post("/api/v1/applications?job_id=1", headers=hr,
                               files={"file": ("legacy-work.pdf", data, "application/pdf")})
        assert uploaded.status_code == 202, uploaded.text
        ids = uploaded.json()
        with owner_engine.begin() as cn:
            cn.execute(text("UPDATE resume_version SET parser_version='pdf-text-v4' WHERE id=:v"),
                       {"v": ids["version_id"]})
            assert cn.execute(text("""
                SELECT count(*) FROM resume_source_span WHERE version_id=:v AND raw_text LIKE :stamp
            """), {"v": ids["version_id"], "stamp": "%" + stamp + "%"}).scalar_one()
        detail = client.get(f"/api/v1/hr/applications/{ids['application_id']}?include_card=true", headers=hr)
        assert detail.status_code == 200, detail.text
        assert stamp not in detail.text
        assert any(field["field_key"] == "work.company" and field["text"] == "示例科技有限公司"
                   for field in detail.json()["evidence"])
