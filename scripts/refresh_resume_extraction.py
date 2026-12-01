"""用本地 PDF 原件为历史简历发布新版解析，保留原文件、预览和人工复核。"""
import argparse
from collections import Counter

from sqlalchemy import text

from app.core.db import owner_engine
from app.core.extraction import RULE_VERSION, private_card_fields
from app.core.resume_pipeline import prepare_extraction, publish, write_extraction
from app.core.storage import open_file
from app.core.workflow import ReviewReplayError, new_version, replay_reviews
from app.parsing.ir import Span
from app.parsing.pdf_parser import parse_pdf
from app.parsing.pipeline import emit_spans


def refresh(row):
    document = parse_pdf(open_file(row.object_key))
    old = {"old": row.id, "key": row.object_key, "sha": row.sha256}
    with owner_engine.begin() as conn:
        applications = conn.execute(text("""
            SELECT a.id,a.pending_version_id FROM application a
            WHERE a.deleted_at IS NULL AND a.active_version_id=:old
            ORDER BY a.id FOR UPDATE
        """), old).all()
        if not applications or any(item.pending_version_id is not None for item in applications):
            return "已更新或正在解析"
        if not conn.execute(text("""
            SELECT 1 FROM resume_document d JOIN resume_version v ON v.document_id=d.id
            WHERE v.id=:old AND d.object_key=:key AND d.sha256=:sha FOR SHARE OF d
        """), old).first():
            return "文件已变更"

        # 只复用此文件已有的 OCR 和照片坐标。扫描页没有可用旧结果时保留当前版本。
        scanned = set(document.needs_ocr_pages())
        recovered = set()
        spans = conn.execute(text("""
            SELECT span_kind,raw_text,locator,extraction_method,is_sensitive,ocr_confidence,reading_order
            FROM resume_source_span
            WHERE version_id=:old AND (span_kind='photo' OR extraction_method='ocr')
            ORDER BY reading_order,span_no
        """), old).mappings()
        for item in spans:
            page = item["locator"].get("page")
            if item["span_kind"] == "photo" or page in scanned:
                document.spans.append(Span(**item))
                if item["span_kind"] != "photo" and item["raw_text"] and not item["is_sensitive"]:
                    recovered.add(page)
        if scanned - recovered:
            return "需重新 OCR"
        document.finalize()
        private = private_card_fields(document, {"gender", "address"})
        records = prepare_extraction(conn, document)
        if not any(span.raw_text and not span.is_sensitive and span.raw_text.strip("█ \n\t")
                   for span in document.spans):
            return "无可读文字"

        version = new_version(conn, row.id, "parsed")
        params = {**old, "new": version, "gender": private.get("gender"), "address": private.get("address")}
        emit_spans(document, version, conn)
        write_extraction(conn, version, records)
        conn.execute(text("""
            INSERT INTO resume_card_private(version_id,gender,address)
            SELECT :new,coalesce(old.gender,:gender),coalesce(old.address,:address)
            FROM (SELECT 1) seed LEFT JOIN resume_card_private old ON old.version_id=:old
            WHERE coalesce(old.gender,:gender) IS NOT NULL OR coalesce(old.address,:address) IS NOT NULL
        """), params)
        conn.execute(text("""
            INSERT INTO resume_preview_page(version_id,page_no,object_key,photo_object_key,full_object_key)
            SELECT :new,page_no,object_key,photo_object_key,full_object_key FROM resume_preview_page WHERE version_id=:old
        """), params)
        conn.execute(text("UPDATE resume_version SET parser_version=:parser WHERE id=:new"),
                     {**params, "parser":document.meta["parser_version"]})
        conn.execute(text("""
            UPDATE application SET pending_version_id=:new
            WHERE active_version_id=:old AND deleted_at IS NULL
        """), params)
        replay_reviews(conn,version)
        publish(conn,version)
    return "已发布"


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--limit", type=int)
    cli.add_argument("--application-id", type=int)
    cli.add_argument("--apply", action="store_true")
    args = cli.parse_args()
    if args.limit is not None and args.limit < 1:
        cli.error("--limit 必须为正整数")
    with owner_engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT DISTINCT v.id,d.object_key,d.sha256
            FROM application a JOIN resume_version v ON v.id=a.active_version_id
            JOIN resume_document d ON d.id=v.document_id
            WHERE a.deleted_at IS NULL AND v.status='published' AND d.mime_type='application/pdf'
              AND v.extractor_version IS DISTINCT FROM :rules AND a.pending_version_id IS NULL
              AND (CAST(:application AS bigint) IS NULL OR a.id=:application)
            ORDER BY v.id LIMIT :limit
        """), {"rules":RULE_VERSION,"application":args.application_id,"limit":args.limit}).all()
    print("待更新 PDF",len(rows),flush=True)
    if not args.apply:
        return
    stats=Counter()
    for completed,row in enumerate(rows,1):
        try:
            stats[refresh(row)] += 1
        except ReviewReplayError:
            stats["人工复核需保留原版本"] += 1
        except Exception as error:
            stats["失败"] += 1
            print("版本",row.id,"失败类型",type(error).__name__,flush=True)
        if completed % 50 == 0:
            print(f"{completed}/{len(rows)}",dict(stats),flush=True)
    print(dict(stats),flush=True)
    if stats["失败"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
