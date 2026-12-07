"""解析任务（03 §4/§5）：parse → photo → preview → emit_spans → 原子发布。

失败路径：version.status=failed + fail_reason，申请保留在 HR 待处理列表（01 设计）。
"""
import logging
import re
import subprocess
from time import perf_counter

from billiard.einfo import ExceptionWithTraceback
from billiard.exceptions import SoftTimeLimitExceeded, TimeLimitExceeded, WorkerLostError
from celery import shared_task
from celery.worker.request import Request
from sqlalchemy import text

from app.core.db import owner_engine
from app.core.extraction import private_card_fields
from app.core.moka_name import apply_verified_fields
from app.core.resume_pipeline import insert, prepare_extraction, publish, write_extraction
from app.core.storage import save_preview
from app.core.workflow import ReviewReplayError, replay_reviews

logger = logging.getLogger("worker.parse")

# 重建件正文尾部的数据准备标记（本地源库重建时追加，非简历内容）
REBUILD_NOTE = re.compile(r"^源库记录\s*R\d+\b.*根据源库内容重建\s*$")


class NoUsableResumeText(ValueError):
    pass


def scrub_rebuild_notes(pd):
    """剔除重建件正文尾部的重建说明行：保留简历本体入库，只去检索/经历描述里的污染。"""
    for span in pd.spans:
        if not span.raw_text or "根据源库内容重建" not in span.raw_text:
            continue
        lines = span.raw_text.splitlines()
        kept = [line for line in lines if not REBUILD_NOTE.fullmatch(line.strip())]
        if len(kept) != len(lines):
            span.raw_text = "\n".join(kept)


class ParseRequest(Request):
    def on_failure(self, exc_info, send_failed_event=True, return_ok=False):
        error = exc_info.exception
        if isinstance(error, ExceptionWithTraceback):
            error = error.exc
        if isinstance(error, (TimeLimitExceeded, WorkerLostError)):
            try:
                with owner_engine.begin() as connection:
                    connection.execute(text("""
                        UPDATE resume_version SET status='failed',fail_reason='解析进程中断，可重新解析'
                        WHERE id=:v AND status='parsing'
                    """), {"v": self.args[0]})
            except Exception:
                logger.warning("解析进程中断后暂未能更新失败状态")
        return super().on_failure(exc_info, send_failed_event, return_ok)


@shared_task(name="worker.process_resume", max_retries=1, acks_late=True, Request=ParseRequest)
def process_resume(version_id: int):
    lock_key = f"resume-parse:{version_id}"
    with owner_engine.connect() as lock:
        args = {"key": lock_key}
        acquired = lock.execute(text("SELECT pg_try_advisory_lock(hashtextextended(:key,0))"), args).scalar_one()
        lock.commit()
        if not acquired:
            return {"ok": True, "already_running": True}
        try:
            return _process_resume(version_id)
        finally:
            lock.execute(text("SELECT pg_advisory_unlock(hashtextextended(:key,0))"), args)
            lock.commit()


def parse_resume_source(path, mime_type, *, region_pages=None):
    """为正式发布及只读试跑构建同一份字段证据。"""
    from app.parsing import photo_detect, pipeline

    # ① 解析（格式分派）
    pd = pipeline.parse_document(path, mime_type)
    full = pd.meta["parse_path"] == "watermark"
    # ② 混合 PDF 扫描页 OCR
    if full:
        pd = pipeline.enrich_pdf_with_ocr(pd, path)
    # ③ PDF 各页照片检测（扫描页已在 enrich 中处理）
    if mime_type == "application/pdf":
        if full or pd.meta["has_photo"]:
            for page in pd.pages:
                if page.page_no not in pd.meta["ocr_pages"]:
                    pd.spans.extend(pipeline.detect_photo_on_pdf_page(path, page.page_no, clean=full))
        pd.finalize()
        if full:
            from app.parsing.pdf_regions import enrich_pdf_regions

            if region_pages is not None:
                region_pages = set(region_pages).union(pd.meta["image_body_pages"])
            pd = enrich_pdf_regions(pd, path, pages=region_pages)
    # ④ DOCX 内嵌图片照片检测
    avatar_candidates = []
    if mime_type.endswith("wordprocessingml.document") and pd.meta["embedded_images"]:
        from PIL import Image
        import io
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from app.parsing.docx_parser import DOCX_OCR_TEXT_THRESHOLD, extract_embedded_images

        embedded_images = extract_embedded_images(path)
        for _, blob in embedded_images:
            try:
                img = Image.open(io.BytesIO(blob)).convert("RGB")
            except Exception:
                continue
            try:
                for detected in photo_detect.detect_photo_regions(img, page_no=1):
                    pd.spans.append(detected)
                    box = detected.locator.get("bbox")
                    if box:
                        avatar_candidates.append((blob, box, img.size))
            finally:
                img.close()
        # Image-only DOCX templates contain a full-page resume picture and only
        # a name/contact block as Word text. That block becomes sensitive during
        # extraction, so the "usable text" test must not be the trigger here:
        # a tiny Word text body means the content lives in the picture.
        word_text_length = sum(len(s.raw_text or "") for s in pd.spans if s.span_kind != "photo")
        if full and word_text_length < DOCX_OCR_TEXT_THRESHOLD:
            with TemporaryDirectory(prefix="resume-docx-ocr-") as temp:
                for index, (_, blob) in enumerate(embedded_images, 1):
                    try:
                        image = Image.open(io.BytesIO(blob))
                    except Exception:
                        continue
                    with image:
                        if min(image.size) < 400:
                            continue
                        image_path = Path(temp) / f"embedded-{index}.png"
                        image.convert("RGB").save(image_path)
                    image_doc = pipeline.parse_document(str(image_path), "image/png")
                    for span in image_doc.spans:
                        if span.raw_text:
                            span.locator["docx_image"] = index
                            pd.spans.append(span)
                    if any(s.raw_text for s in image_doc.spans):
                        break
        pd.meta["has_photo"] = any(s.span_kind == "photo" for s in pd.spans)
        pd.finalize()

    # 按正文位置标记段落，供字段证据和经历拼接共用。
    scrub_rebuild_notes(pd)
    pd.finalize()
    from app.parsing.paragraphs import mark_page_paragraphs

    mark_page_paragraphs(pd)
    return pd, avatar_candidates


def _process_resume(version_id: int):
    rendered_keys = []
    try:
        from app.parsing import pipeline
        from app.parsing.pdf_parser import BASELINE_REPARSE_MARKER

        region_pages = None
        with owner_engine.connect() as cn:
            doc = cn.execute(
                text(
                    "SELECT d.object_key, d.original_filename, d.mime_type, v.status, v.parser_version"
                    " FROM resume_version v JOIN resume_document d ON d.id = v.document_id"
                    " WHERE v.id = :i"
                ),
                {"i": version_id},
            ).mappings().one()
            if doc["parser_version"] == BASELINE_REPARSE_MARKER:
                # 本次使用同一原件，只对已经有局部 OCR 证据的页重复补读。
                # 整页扫描由解析流水线独立判断，不受此列表限制。
                prior_pages = cn.execute(text("""
                    SELECT DISTINCT s.locator->>'page' AS page
                    FROM application a JOIN resume_source_span s ON s.version_id=a.active_version_id
                    WHERE a.pending_version_id=:v AND a.deleted_at IS NULL AND s.extraction_method='ocr'
                """), {"v": version_id}).scalars().all()
                if prior_pages and all(value is not None and value.isdigit() for value in prior_pages):
                    region_pages = {int(value) for value in prior_pages}
        if doc["status"] == "published":
            return {"ok": True, "already_published": True}
        object_key, mime_type = doc["object_key"], doc["mime_type"]
        path = pipeline_open_file(object_key)

        parse_started = perf_counter()
        pd, avatar_candidates = parse_resume_source(path, mime_type, region_pages=region_pages)
        pd.meta["original_filename"] = doc["original_filename"]
        with owner_engine.connect() as cn:
            allowed = set(cn.execute(text("""
                SELECT split_part(f.field_key,'.',2) FROM field_usage_policy f JOIN search_state st USING(policy_version)
                WHERE f.allowed AND (
                    (f.purpose='preview' AND f.field_key IN ('profile.gender','profile.address','profile.avatar'))
                    OR (f.purpose='filter' AND f.field_key='profile.gender')
                )
            """)).scalars())
            card = private_card_fields(pd, allowed)
            records = prepare_extraction(cn, pd)
        parse_duration_ms = round((perf_counter() - parse_started) * 1000)
        if not any(s.raw_text and not s.is_sensitive and s.raw_text.strip("█ \r\n\t") for s in pd.spans):
            raise NoUsableResumeText("未取得可用文本")
        from app.parsing.preview import render_preview
        full_word_pages = {}
        try:
            # Generated files stay private; current preview policy is checked when served.
            pages, avatar = render_preview(path, mime_type, pd, True, full_word_pages=full_word_pages)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            logger.warning("Page preview could not be rendered for version %s", version_id)
            pages, avatar = [], None
        # DOCX 走文本预览兜底（无 LibreOffice）时没有页图可裁，
        # 用检出人脸的嵌入图直接生成头像，避免 docx 简历永远无头像。
        if avatar is None and avatar_candidates:
            from app.parsing.preview import embedded_avatar

            avatar = embedded_avatar(avatar_candidates, True)

        # ⑥ 原子发布：spans + has_photo + version.published + application.active_version
        with owner_engine.begin() as cn:
            cn.execute(text("""
                SELECT id FROM application WHERE pending_version_id=:v OR submitted_version_id=:v FOR UPDATE
            """), {"v": version_id}).all()
            status = cn.execute(text("SELECT status FROM resume_version WHERE id=:v FOR UPDATE"), {"v": version_id}).scalar_one_or_none()
            if status is None or status == "published":
                return {"ok": True, "already_processed": True}
            pipeline.emit_spans(pd, version_id, cn)
            write_extraction(cn, version_id, records)
            apply_verified_fields(cn, version_id)
            replay_reviews(cn, version_id)
            page_rows = []
            for index, content, photo in pages:
                key = save_preview(content, f"resume-version-{version_id}-{index}")
                rendered_keys.append(key)
                photo_key = save_preview(photo, f"resume-photo-version-{version_id}-{index}") if photo else None
                if photo_key:
                    rendered_keys.append(photo_key)
                full_key = None
                if full_page := full_word_pages.pop(index, None):
                    full_key = save_preview(full_page, f"resume-full-version-{version_id}-{index}")
                    rendered_keys.append(full_key)
                page_rows.append({"version_id": version_id, "page_no": index, "object_key": key,
                                  "photo_object_key": photo_key, "full_object_key": full_key})
            avatar_key = save_preview(avatar, f"resume-avatar-{version_id}") if avatar else None
            if avatar_key:
                rendered_keys.append(avatar_key)
            if card:
                insert(cn, "resume_card_private", [{"version_id": version_id, "gender": card.get("gender"), "address": card.get("address")}])
            insert(cn, "resume_preview_page", page_rows)
            preview_key = page_rows[0]["object_key"] if page_rows else None
            cn.execute(text("""
                UPDATE resume_document SET has_photo = :photo
                WHERE id=(SELECT document_id FROM resume_version WHERE id=:v)
            """), {"photo": any(s.span_kind == "photo" for s in pd.spans), "v": version_id})
            cn.execute(text("""
                UPDATE resume_version
                SET parser_version=:parser,parse_path=:path,parse_duration_ms=:duration,preview_key=:preview,avatar_key=:avatar
                WHERE id=:v
            """), {"parser": pd.meta["parser_version"], "path": pd.meta["parse_path"], "duration": parse_duration_ms,
                   "preview": preview_key, "avatar": avatar_key, "v": version_id})
            publish(cn, version_id)
        return {"ok": True, "spans": pd.meta.get("span_count"), "has_photo": pd.meta.get("has_photo"),
                "parse_path": pd.meta["parse_path"], "parse_duration_ms": parse_duration_ms}

    except Exception as exc:  # noqa: BLE001
        if rendered_keys:
            from pathlib import Path
            from app.core.storage import storage_root
            for key in rendered_keys:
                (Path(storage_root()) / key).unlink(missing_ok=True)
        diagnostic = getattr(getattr(getattr(exc, "orig", None), "diag", None), "constraint_name", None)
        logger.error("process_resume failed for version %s (%s, constraint=%s)", version_id, type(exc).__name__, diagnostic)
        if isinstance(exc, ReviewReplayError):
            reason = "新解析未能匹配已复核字段，已保留当前版本。"
        elif isinstance(exc, FileNotFoundError):
            reason = "解析所需文件缺失，请核对本地原件和解析环境后重试"
        elif isinstance(exc, NoUsableResumeText):
            reason = "原件未提取到可用文字，请核对页面或扫描清晰度"
        elif isinstance(exc, MemoryError):
            reason = "解析内存不足，请核对扫描页尺寸或降低分辨率后重试"
        elif isinstance(exc, SoftTimeLimitExceeded):
            reason = "解析超时，可核对扫描页数量或重新解析"
        else:
            reason = "解析或字段抽取失败，请核对文件格式后重试"
        with owner_engine.begin() as cn:
            cn.execute(
                text("UPDATE resume_version SET status='failed', fail_reason=:r WHERE id = :i AND status <> 'published'"),
                {"r":reason,"i":version_id},
            )
        raise


def pipeline_open_file(object_key: str) -> str:
    from app.core.storage import open_file

    return open_file(object_key)
