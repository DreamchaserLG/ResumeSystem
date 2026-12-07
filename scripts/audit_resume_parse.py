"""只读核对现行解析版本与正式字段，试跑时仅输出聚合数据。"""
from argparse import ArgumentParser
from collections import Counter, defaultdict
from hashlib import file_digest
import json
import os
import re
from statistics import median
from time import perf_counter
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from sqlalchemy import text

from app.core.db import owner_engine
from app.parsing.watermark import has_export_watermark

WATERMARK_SQL = (
    r"(^|[^A-Za-z0-9_])ID[[:space:]]*[:：][[:space:]]*[0-9]+([^A-Za-z0-9_]|$)"
    r"|仅供招聘专用|禁止外传|应聘公司[[:space:]]*[:：]"
)
VERSION_QUALITY_SQL = """
    SELECT v.id, v.status, coalesce(to_jsonb(v)->>'parse_path','legacy') AS path,
           (to_jsonb(v)->>'parse_duration_ms')::integer AS duration_ms,
           nullif(btrim(v.avatar_key),'') IS NOT NULL AS avatar, p.name,
           ARRAY(SELECT c.value FROM resume_contact c WHERE c.version_id=v.id
                 AND c.type IN ('phone','mobile') ORDER BY c.record_no) AS phones,
           ARRAY(SELECT w.company FROM resume_work w WHERE w.version_id=v.id
                 AND nullif(btrim(w.company),'') IS NOT NULL ORDER BY w.record_no) AS companies,
           (SELECT e.school_raw FROM resume_education e WHERE e.version_id=v.id
            AND nullif(btrim(e.school_raw),'') IS NOT NULL
            ORDER BY array_position(ARRAY['phd','master','bachelor','associate','high_school','other'],
                                    e.degree_level) NULLS LAST,
                     coalesce(e.end_date, e.start_date) DESC NULLS LAST,
                     e.end_period_raw DESC NULLS LAST, e.start_period_raw DESC NULLS LAST, e.record_no LIMIT 1) AS school,
           coalesce(s.marks,0) AS watermark_spans, coalesce(c.marks,0) AS watermark_chunks,
           coalesce(c.total,0) AS chunks
    FROM resume_version v
    LEFT JOIN resume_profile p ON v.id=p.version_id
    LEFT JOIN (SELECT version_id,count(*) FILTER (WHERE raw_text ~* :watermark) marks
               FROM resume_source_span GROUP BY version_id) s ON s.version_id=v.id
    LEFT JOIN (SELECT version_id,count(*) total,count(*) FILTER (WHERE body ~* :watermark) marks
               FROM resume_retrieval_chunk GROUP BY version_id) c ON c.version_id=v.id
"""
QUALITY_SQL = VERSION_QUALITY_SQL + """
    WHERE EXISTS (SELECT 1 FROM application a WHERE a.active_version_id=v.id AND a.deleted_at IS NULL)
"""
DEGREE_RANK = {degree: i for i, degree in enumerate(("other", "high_school", "associate", "bachelor", "master", "phd"))}


def phone(value):
    value = re.sub(r"[^0-9]", "", str(value or ""))
    if len(value) == 13 and value.startswith("86"):
        value = value[2:]
    return value if re.fullmatch(r"1[3-9][0-9]{9}", value) else ""


def normalized(value):
    import unicodedata

    return re.sub(r"[\s（）()·．,，。、\-—_]+", "", unicodedata.normalize("NFKC", str(value or ""))).casefold()


def official_data():
    import pymysql

    counts = Counter()
    source, portraits = {}, []
    # 两张库的明细只在本进程内参与比较。
    with pymysql.connect(host="10.162.0.134", port=13306, user="resume",
                         password=os.environ["RESUME_AUTHORITY_PASSWORD"], database="resume_ai",
                         connect_timeout=5, read_timeout=60) as conn, conn.cursor() as cursor:
        cursor.execute("START TRANSACTION READ ONLY")
        cursor.execute("""
            SELECT r.phone,r.name,r.school,r.current_company,
                   (SELECT JSON_UNQUOTE(JSON_EXTRACT(IF(JSON_VALID(t.raw_data),t.raw_data,NULL),
                                                       '$.basicInfo.portraitUrl'))
                    FROM res_moka_resume_temp t WHERE t.moka_resume_id=r.moka_resume_id LIMIT 1)
            FROM res_resume r WHERE r.del_flag=0 OR r.del_flag IS NULL ORDER BY r.resume_id DESC
        """)
        for mobile, name, school, company, portrait in cursor:
            values = {"name": normalized(name), "school": normalized(school), "company": normalized(company)}
            has_portrait = isinstance(portrait, str) and portrait.strip() not in ("", "null")
            counts.update({"rows": 1, "name": bool(values["name"]), "school": bool(values["school"]),
                           "current_company": bool(values["company"]), "portrait_url": has_portrait,
                           "phone_nonempty": bool(str(mobile or "").strip()), "phone_valid": bool(phone(mobile))})
            if has_portrait:
                portrait = portrait.strip()
                portraits.append(portrait)
            if key := phone(mobile):
                source.setdefault(key, {**values, "portrait": has_portrait})
    counts["unique_phone"] = len(source)
    return dict(counts), source, list(dict.fromkeys(portraits))


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def portrait_access(url):
    try:
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.netloc != "moka-co.oss-cn-beijing.aliyuncs.com":
            return "invalid_url"
        request = Request(url, headers={"Range": "bytes=0-4095"})
        with build_opener(_NoRedirect()).open(request, timeout=5) as response:
            return ("downloadable" if response.headers.get_content_maintype() == "image" and response.read(32)
                    else "non_image_response")
    except HTTPError as error:
        with error:
            details = error.read(2048).lower()
        if error.code == 410 or b"request has expired" in details or b"expiredtoken" in details:
            return "expired"
        if error.code == 404:
            return "missing"
        if error.code == 401:
            return "authentication_required"
        if error.code == 403:
            return "forbidden"
        return "other_http_error"
    except (URLError, OSError, ValueError):
        return "unreachable"


def official_phone_keys(row, official):
    return list(dict.fromkeys(key for mobile in row["phones"] if (key := phone(mobile)) in official))


def summarize(rows, official, *, reference_keys=None):
    total = len(rows)
    durations = [r["duration_ms"] for r in rows if r["duration_ms"] is not None]
    coverage = Counter()
    counts = {field: Counter() for field in ("name", "school", "company")}
    for row in rows:
        keys = official_phone_keys(row, official)
        coverage.update({"name": bool(normalized(row["name"])), "school": bool(normalized(row["school"])),
                         "work_company": bool(row["companies"]), "phone": any(map(phone, row["phones"])),
                         "avatar": row["avatar"], "matched_phone": len(keys) == 1,
                         "ambiguous_phone": len(keys) > 1})
        if reference_keys is not None:
            key = reference_keys.get(row["id"])
            keys = [key] if key else []
        if len(keys) != 1:
            continue
        authority = official[keys[0]]
        if not row["name"] and authority["name"]:
            coverage["missing_name_covered_by_134"] += 1
        if not row["avatar"] and authority["portrait"]:
            coverage["missing_avatar_with_134_link"] += 1
        for field, stat in counts.items():
            expected = authority[field]
            if not expected:
                continue
            actual = ([normalized(c) for c in row["companies"]] if field == "company"
                      else [normalized(row[field])])
            actual = [value for value in actual if value]
            stat["compared"] += 1
            stat["match"] += (any(expected in value for value in actual) if field == "company"
                              else expected in actual)
            if actual:
                stat["legacy_compared"] += 1
                stat["legacy_match"] += any(expected in value or value in expected for value in actual)
    return {
        "documents": total, "covered": dict(coverage),
        "median_ms": round(median(durations), 2) if durations else None, "timed": len(durations),
        "compared": {field: {**stat, "rate": stat["match"] / stat["compared"] if stat["compared"] else None,
                            "legacy_rate": stat["legacy_match"] / stat["legacy_compared"]
                            if stat["legacy_compared"] else None} for field, stat in counts.items()},
        "watermark_spans": sum(r["watermark_spans"] for r in rows),
        "watermark_chunks": (sum(r["watermark_chunks"] for r in rows)
                             if any(r["chunks"] is not None for r in rows) else None),
        "indexed_documents": (sum(bool(r["chunks"]) for r in rows)
                              if any(r["chunks"] is not None for r in rows) else None),
    }


def pilot_chunks(document, records, tokenizer, fields):
    from app.core.vector_index import clean_source, make_chunks

    names = {r.fields["profile.name"] for r in records if r.fields.get("profile.name")}
    spans = {span.span_no: span for span in document.spans}
    for record in records:
        if record.kind not in {"work", "project"}:
            continue
        rows = []
        for field, sources in record.sources.items():
            if field not in fields or field in record.issues:
                continue
            for source in sources:
                span = spans[source.span]
                if (span.is_sensitive or span.span_kind == "photo" or source.end <= source.start
                        or (span.ocr_confidence is not None and span.ocr_confidence < .9)):
                    continue
                value = clean_source(span.raw_text[source.start:source.end], names)
                if value.strip() and "█" not in value:
                    rows.append({"span_no": source.span, "field_key": field, "start_offset": source.start,
                                 "value": value, "span_kind": span.span_kind, "kind": record.kind,
                                 "employment_type": record.fields.get("work.employment_type")})
        rows.sort(key=lambda row: (spans[row["span_no"]].reading_order, row["start_offset"]))
        for part_no, row in enumerate(rows, 1):
            row["part_no"] = part_no
        if rows:
            yield from make_chunks(tokenizer, rows)


def pilot_rows(connection, limit, tokenizer):
    from app.core.resume_pipeline import prepare_extraction
    from app.core.storage import open_file
    from app.core.vector_index import FIELD_LABELS
    from app.parsing.preview import embedded_avatar, render_preview
    from worker.tasks.parse import parse_resume_source

    fields = set(connection.execute(text("""
        SELECT f.field_key FROM field_usage_policy f JOIN search_state USING(policy_version)
        JOIN field_definition d ON d.field_key=f.field_key AND d.status='active'
        WHERE f.allowed AND f.purpose='search'
    """)).scalars()) & FIELD_LABELS.keys()
    candidates = connection.execute(text("""
        SELECT v.id,d.object_key,d.original_filename,d.mime_type,d.sha256,
               ARRAY(SELECT DISTINCT s.locator->>'page' FROM resume_source_span s
                     WHERE s.version_id=v.id AND s.extraction_method='ocr') AS region_pages
        FROM resume_version v JOIN resume_document d ON d.id=v.document_id
        WHERE v.status='published' AND d.mime_type='application/pdf'
          AND to_jsonb(v)->>'parse_path' IS NULL
          AND EXISTS (SELECT 1 FROM application a JOIN ftp_catalog_file f
                      ON f.application_id=a.id AND f.present
                      WHERE a.active_version_id=v.id AND a.pending_version_id IS NULL AND a.deleted_at IS NULL)
        ORDER BY md5(v.document_id::text || '/20261204'),v.id LIMIT :limit
    """), {"limit": limit}).mappings().all()
    rows, completed, errors = [], [], Counter()
    verified = 0
    for row in candidates:
        try:
            path = open_file(row["object_key"])
            with open(path, "rb") as original:
                if file_digest(original, "sha256").hexdigest() != row["sha256"]:
                    errors["original_hash_mismatch"] += 1
                    continue
            verified += 1
            started = perf_counter()
            pages = row["region_pages"]
            region_pages = {int(page) for page in pages} if all(p and p.isdigit() for p in pages) else None
            document, avatars = parse_resume_source(path, row["mime_type"], region_pages=region_pages)
            document.meta["original_filename"] = row["original_filename"]
            records = prepare_extraction(connection, document)
            duration = round((perf_counter() - started) * 1000)
            if not any(s.raw_text and not s.is_sensitive and s.raw_text.strip("█ \r\n\t") for s in document.spans):
                errors["no_usable_text"] += 1
                continue
            _, avatar = render_preview(path, row["mime_type"], document, True)
            avatar = avatar or embedded_avatar(avatars, True)
            chunks = list(pilot_chunks(document, records, tokenizer, fields))
        except (OSError, RuntimeError, ValueError, MemoryError) as error:
            errors[type(error).__name__] += 1
            continue
        education = [r for r in records if r.fields.get("education.school_raw")]
        school = max(education, key=lambda e: (
            DEGREE_RANK.get(e.fields.get("education.degree_level"), -1),
            str((period := e.fields.get("education.period", {})).get("end_date") or period.get("start_date") or ""),
            period.get("end_period_raw") or "",
            period.get("start_period_raw") or "",
        ), default=None)
        rows.append({
            "id": row["id"], "status": "published", "path": document.meta["parse_path"], "duration_ms": duration,
            "name": next((r.fields.get("profile.name") for r in records if r.kind == "profile"), None),
            "phones": [r.fields["contact.phone"] for r in records if r.fields.get("contact.phone")],
            "school": school.fields["education.school_raw"] if school else None, "avatar": bool(avatar),
            "companies": [r.fields["work.company"] for r in records if r.fields.get("work.company")],
            "watermark_spans": sum(has_export_watermark(s.raw_text or "") for s in document.spans),
            "watermark_chunks": sum(has_export_watermark(chunk.body) for chunk in chunks), "chunks": len(chunks),
        })
        completed.append(row["id"])
    before = connection.execute(text(VERSION_QUALITY_SQL + " WHERE v.id = ANY(:versions)"),
                                {"watermark": WATERMARK_SQL, "versions": completed}).mappings().all() if completed else []
    return rows, before, {"selected": len(candidates), "sha256_verified": verified,
                          "completed": len(rows), "errors": dict(errors)}


def load_tokenizer(model_dir):
    from pathlib import Path

    from tokenizers import Tokenizer

    from scripts.backfill_retrieval import verify_model_files

    model_dir = Path(model_dir)
    verify_model_files(model_dir, ("tokenizer.json",))
    tokenizer = Tokenizer.from_file(str(model_dir / "tokenizer.json"))
    tokenizer.no_padding()
    tokenizer.no_truncation()

    def tokenize(value, *, add_special_tokens=True, return_offsets_mapping=False, verbose=False):
        encoded = tokenizer.encode(value, add_special_tokens=add_special_tokens)
        result = {"input_ids": encoded.ids}
        if return_offsets_mapping:
            result["offset_mapping"] = encoded.offsets
        return result

    return tokenize


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--pilot", type=int, choices=[50], help="在内存试跑已批准批次的 50 份原件")
    parser.add_argument("--model-dir", default=os.getenv("EMBED_MODEL_DIR", "/models/bge-m3"),
                        help="试跑使用的 BGE-M3 分词文件目录")
    parser.add_argument("--portrait-sample", type=int, default=0, help="免应用凭据请求头像链接的抽样数量")
    parser.add_argument("--authority-only", action="store_true", help="仅核对正式库字段覆盖与头像链接")
    args = parser.parse_args()
    if args.authority_only and args.pilot:
        parser.error("仅核对正式库时不能执行解析试跑")
    if args.portrait_sample < 0:
        parser.error("头像抽样数量须大于或等于 0")
    covered, official, portraits = official_data()
    result = {"authority": covered}
    if args.portrait_sample:
        from random import Random

        sample = Random(20261204).sample(portraits, min(args.portrait_sample, len(portraits)))
        access = Counter(map(portrait_access, sample))
        result["portrait_sample"] = {"sampled": len(sample), "outcomes": dict(access),
                                     "expired_rate": access["expired"] / len(sample) if sample else None}
    if not args.authority_only:
        with owner_engine.connect() as connection:
            connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
            if args.pilot:
                rows, before, result["pilot"] = pilot_rows(connection, args.pilot, load_tokenizer(args.model_dir))
                result["pilot"]["before"] = summarize(before, official)
                references = {row["id"]: keys[0] for row in before
                              if len(keys := official_phone_keys(row, official)) == 1}
                result["pilot"]["paired_before"] = summarize(before, official, reference_keys=references)
                result["pilot"]["paired_after"] = summarize(rows, official, reference_keys=references)
            else:
                rows = connection.execute(text(QUALITY_SQL), {"watermark": WATERMARK_SQL}).mappings().all()
        result["version_status"] = dict(Counter(row["status"] for row in rows))
        by_path = defaultdict(list)
        for row in rows:
            if row["status"] == "published":
                by_path[row["path"]].append(row)
        result["all_published"] = summarize([row for group in by_path.values() for row in group], official)
        result["by_path"] = {path: summarize(group, official) for path, group in sorted(by_path.items())}
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
