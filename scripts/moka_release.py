"""在 CentOS 逐批发布冻结版本，并记录可恢复的批次结果。"""
from argparse import ArgumentParser
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import file_digest
import json
from pathlib import Path
from shutil import disk_usage
import subprocess
import sys
from time import monotonic

from sqlalchemy import text

from app.core.db import owner_engine
from app.core.storage import open_file, storage_root
from app.core.workflow import audit, new_version
from app.parsing.pdf_parser import BASELINE_REPARSE_MARKER
from scripts.report_resume_batch_accuracy import summarize

FIELDS = """
SELECT
 EXISTS(SELECT 1 FROM resume_profile p WHERE p.version_id=v.id AND nullif(btrim(p.name),'') IS NOT NULL) name,
 EXISTS(SELECT 1 FROM resume_education e WHERE e.version_id=v.id) school,
 EXISTS(SELECT 1 FROM resume_work w WHERE w.version_id=v.id) company,
 EXISTS(SELECT 1 FROM resume_contact c WHERE c.version_id=v.id AND c.type='phone') phone,
 v.avatar_key IS NOT NULL avatar,
 EXISTS(SELECT 1 FROM resume_work w WHERE w.version_id=v.id AND nullif(btrim(w.description),'') IS NOT NULL) work_paragraphs,
 EXISTS(SELECT 1 FROM resume_record r WHERE r.version_id=v.id AND cardinality(r.moka_source_fields)>0) used_134
FROM resume_version v WHERE v.id=:v
"""


def load_source(stream):
    with owner_engine.begin() as cn:
        count = 0
        for line in stream:
            row = json.loads(line)
            count += cn.execute(text("""
                INSERT INTO moka_verified_fields(document_id,sha256,source_resume_id,fields)
                SELECT d.id,d.sha256,:sid,CAST(:fields AS jsonb)
                FROM resume_document d
                WHERE d.id=:doc AND d.sha256=:sha
                  AND EXISTS (
                    SELECT 1 FROM application a JOIN resume_version v ON v.id=a.active_version_id
                    JOIN ftp_catalog_file f ON f.application_id=a.id AND f.present AND f.sha256=d.sha256
                    WHERE a.deleted_at IS NULL AND v.document_id=d.id
                    AND substring(f.path from '_([0-9]{1,8})[.][^.]+$')=:sid
                  )
                ON CONFLICT(document_id) DO UPDATE SET fields=excluded.fields,verified_at=now()
                WHERE moka_verified_fields.sha256=excluded.sha256
                  AND moka_verified_fields.source_resume_id=excluded.source_resume_id
            """), {"doc": row["document_id"], "sha": row["sha"], "sid": str(row["source_id"]),
                   "fields": json.dumps(row["fields"], ensure_ascii=False)}).rowcount
    return count


def prepare(target):
    with owner_engine.begin() as cn:
        row = cn.execute(text("""
            SELECT a.active_version_id,a.pending_version_id,d.object_key,d.id AS document_id,
                   d.sha256,p.status AS pending_status,p.parser_version AS pending_parser,
                   p.id IS NOT NULL AND p.created_at < now()-interval '12 hours' AS expired,
                   p.document_id AS pending_document_id
            FROM application a JOIN resume_version v ON v.id=a.active_version_id
            JOIN resume_document d ON d.id=v.document_id
            LEFT JOIN resume_version p ON p.id=a.pending_version_id
            WHERE a.id=:aid AND a.deleted_at IS NULL AND EXISTS(
                SELECT 1 FROM ftp_catalog_file f WHERE f.application_id=a.id AND f.present AND f.sha256=:sha
            ) FOR UPDATE OF a
        """), target).mappings().one_or_none()
        if not row or row["sha256"] != target["sha"] or row["document_id"] != target["did"]:
            return None, "source_changed"
        if row["active_version_id"] != target["vid"]:
            was_published = cn.execute(text("""
                SELECT 1 FROM audit_log WHERE action='moka_batch_reparse' AND target_id=:aid
                  AND detail->>'version_id'=:active AND detail->>'old_id'=:old
            """), {"aid":str(target["aid"]), "active":str(row["active_version_id"]), "old":str(target["vid"])}).first()
            return (row["active_version_id"], "completed") if was_published else (None, "application_changed")
        with Path(open_file(row["object_key"])).open("rb") as original:
            if file_digest(original, "sha256").hexdigest() != target["sha"]:
                return None, "sha_mismatch"
        version = row["pending_version_id"]
        if version:
            ours = row["pending_parser"] == BASELINE_REPARSE_MARKER
            obsolete = row["pending_parser"] == "ftp-reparse-baseline-v5" and (
                row["pending_status"] == "failed" or row["expired"])
            if row["pending_document_id"] != row["document_id"] or not (ours or obsolete):
                return None, "pending_external"
            cn.execute(text("""
                UPDATE resume_version SET status='parsing',fail_reason=NULL,parser_version=:parser WHERE id=:v
            """), {"parser": BASELINE_REPARSE_MARKER, "v": version})
        else:
            version = new_version(cn, target["vid"], "parsing")
            cn.execute(text("UPDATE resume_version SET parser_version=:parser WHERE id=:v"),
                       {"parser": BASELINE_REPARSE_MARKER, "v": version})
            cn.execute(text("UPDATE application SET pending_version_id=:v WHERE id=:aid"),
                       {"v": version, "aid": target["aid"]})
        audit(cn, None, "moka_batch_reparse", target["aid"], {"old_id": target["vid"], "version_id": version})
    return version, "ready"


def child(version, ocr_mode):
    from app.parsing import ocr
    from worker.tasks.parse import process_resume

    if ocr_mode != "paddle":
        def rapid():
            ocr._ocr_kind = "rapid"
            return ocr._get_rapid()

        ocr._get_ocr = rapid
        ocr._layout_unavailable = True
    process_resume.run(version)


def verify_published(target):
    with owner_engine.connect() as cn:
        cn.execute(text("SET TRANSACTION READ ONLY"))
        active = cn.execute(text("""
            SELECT a.active_version_id FROM application a
            JOIN audit_log log ON log.target_id=CAST(a.id AS text) AND log.action='moka_batch_reparse'
            WHERE a.id=:aid AND a.deleted_at IS NULL AND log.detail->>'old_id'=:old
              AND log.detail->>'version_id'=CAST(a.active_version_id AS text)
            LIMIT 1
        """), {"aid":target["aid"], "old":str(target["vid"])}).scalar_one_or_none()
        if not active:
            return {"version_id":target["vid"], "status":"failed","fields":{},"reason":"unverified_sample"}
        fields = dict(cn.execute(text(FIELDS), {"v":active}).mappings().one())
    source = fields.pop("used_134")
    return {"version_id":target["vid"],"status":"completed","used_134":source,
            "fields":{k:{"present":v} for k,v in fields.items()}}



def process(target):
    result = {"version_id": target["vid"], "status": "failed", "fields": {}}
    version = None
    try:
        version, state = prepare(target)
        if state == "ready":
            for mode in ("rapid", "paddle"):
                try:
                    with open("/tmp/moka-parse-diagnostic.log", "ab") as log:
                        completed = subprocess.run([sys.executable, "-m", "scripts.moka_release", "--one", str(version),
                                                    "--ocr", mode], stdout=log, stderr=log, timeout=480)
                    if completed.returncode == 0:
                        break
                except subprocess.TimeoutExpired:
                    continue
            with owner_engine.begin() as cn:
                cn.execute(text("""
                    UPDATE resume_version SET status='failed',fail_reason='批量解析与备用路径均未完成，可重试'
                    WHERE id=:v AND status='parsing'
                """), {"v":version})
        if version:
            with owner_engine.connect() as cn:
                active = cn.execute(text("SELECT active_version_id FROM application WHERE id=:id"),
                                    {"id":target["aid"]}).scalar_one_or_none()
                if active == version:
                    fields = dict(cn.execute(text(FIELDS), {"v":version}).mappings().one())
                    source = fields.pop("used_134")
                    return {**result, "status":"completed", "used_134":source,
                            "fields":{k:{"present":v} for k,v in fields.items()}}
        result["reason"] = state if state != "ready" else "parse_failed"
    except Exception as exc:
        diagnostic = getattr(getattr(getattr(exc, "orig", None), "diag", None), "constraint_name", None)
        result["reason"] = type(exc).__name__ + (":" + diagnostic if diagnostic else "")
    return result


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--load-sources", action="store_true")
    parser.add_argument("--one", type=int)
    parser.add_argument("--ocr", choices=("rapid", "paddle"), default="rapid")
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--reports", type=Path)
    parser.add_argument("--offset", type=int, default=0)
    parser.add_argument("--limit", type=int, default=3997)
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--verified-prefix", type=int, default=0)
    parser.add_argument("--resume", action="store_true", help="只读识别已发布记录，只处理未完成的版本")
    args = parser.parse_args()
    if args.load_sources:
        print(json.dumps({"source_rows_loaded":load_source(sys.stdin)}))
        return
    if args.one:
        child(args.one, args.ocr)
        return
    targets = list(map(json.loads, args.manifest.read_text().splitlines()))
    assert len(targets) == 3997 and len({row["aid"] for row in targets}) == len(targets)
    assert len({row["vid"] for row in targets}) == len(targets)
    args.reports.mkdir(exist_ok=True)
    with ThreadPoolExecutor(max_workers=args.workers) as workers:
        end = min(len(targets), args.offset+args.limit)
        first = args.offset - args.offset % 500
        for offset in range(first, end, 500):
            if disk_usage(storage_root()).free < 1500 * 1024**2:
                raise SystemExit("存储余量不足 1.5 GiB，已暂停发布")
            started = monotonic()
            begin = max(offset,args.offset)
            prefix = targets[offset:begin]
            if prefix and begin != args.verified_prefix:
                raise SystemExit("首批已有版本必须指定只读核验范围")
            rows = [verify_published(row) for row in prefix]
            if any(row["status"] != "completed" for row in rows):
                raise SystemExit("只读核验未确认先前批次完成")
            remaining = targets[begin:min(end,offset+500)]
            if args.resume:
                verified = [(target, verify_published(target)) for target in remaining]
                rows.extend(report for _, report in verified if report["status"] == "completed")
                remaining = [target for target, report in verified if report["status"] != "completed"]
            for row in workers.map(process, remaining):
                rows.append(row)
                if len(rows) % 10 == 0:
                    print(json.dumps({"offset":offset,"handled":len(rows),
                                      "completed":sum(x["status"]=="completed" for x in rows)}), flush=True)
            report, = summarize(rows)
            report.update(batch=offset//500+1, offset=offset, seconds=round(monotonic()-started, 1),
                          used_134=sum(row.get("used_134",False) for row in rows),
                          errors=dict(Counter(row["reason"] for row in rows if "reason" in row)))
            target = args.reports / f"{offset:04d}.json"
            temporary = target.with_suffix(".tmp")
            temporary.write_text(json.dumps(report, indent=2, ensure_ascii=False)+"\n")
            temporary.replace(target)
            failures = [row for row in rows if row["status"] != "completed"]
            (args.reports / f"{offset:04d}-failures.json").write_text(json.dumps(failures, ensure_ascii=False))
            print(json.dumps(report, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
