"""只读验收 CentOS 发布批次。记录源字段一致性、覆盖和水印。"""
from argparse import ArgumentParser
from collections import Counter
import json
from pathlib import Path

from sqlalchemy import text

from app.core.db import owner_engine
from app.core.moka_name import fingerprint, usable, usable_name
from app.core.extraction import CONTACT

SQL = """
WITH targets AS (
    SELECT * FROM jsonb_to_recordset(CAST(:targets AS jsonb)) t(aid bigint,vid bigint)
), selected AS (
    SELECT t.aid, a.active_version_id version, f.fields source_fields,
           v.parse_path,v.parse_duration_ms,v.avatar_key,t.vid previous_version,
           EXISTS (SELECT 1 FROM audit_log l WHERE l.target_id=CAST(t.aid AS text)
                  AND l.action='moka_batch_reparse' AND l.detail->>'old_id'=CAST(t.vid AS text)
                  AND l.detail->>'version_id'=CAST(a.active_version_id AS text)) completed
    FROM targets t LEFT JOIN application a ON a.id=t.aid AND a.deleted_at IS NULL
    LEFT JOIN resume_version v ON v.id=a.active_version_id
    LEFT JOIN moka_verified_fields f ON f.document_id=v.document_id
)
SELECT x.completed,x.source_fields,x.parse_path,x.parse_duration_ms,x.avatar_key IS NOT NULL AS avatar,
    (SELECT p.name FROM resume_profile p WHERE p.version_id=x.version LIMIT 1) name,
    ARRAY(SELECT e.school_raw FROM resume_education e WHERE e.version_id=x.version) schools,
    ARRAY(SELECT w.company FROM resume_work w WHERE w.version_id=x.version) companies,
    ARRAY(SELECT c.value FROM resume_contact c WHERE c.version_id=x.version AND c.type='phone') phones,
    EXISTS (SELECT 1 FROM resume_work w WHERE w.version_id=x.version AND nullif(btrim(w.description),'') IS NOT NULL) work_paragraphs,
    EXISTS (SELECT 1 FROM resume_preview_page p WHERE p.version_id=x.version) has_preview,
    EXISTS (SELECT 1 FROM resume_source_span s WHERE s.version_id=x.version AND s.raw_text ~*
        '(^|[^A-Za-z0-9_])ID[[:space:]]*[:：][[:space:]]*[0-9]+|仅供招聘专用|禁止外传|应聘公司[[:space:]]*[:：]') watermarked,
    EXISTS (SELECT 1 FROM resume_version old WHERE old.id=x.previous_version AND old.avatar_key IS NOT NULL)
         AND x.avatar_key IS NULL AS lost_previous_avatar,
    EXISTS (SELECT 1 FROM resume_record_source rs
        LEFT JOIN resume_source_span s USING(version_id,span_no)
        WHERE rs.version_id=x.version AND (s.span_no IS NULL OR rs.start_offset < 0
              OR rs.end_offset<=rs.start_offset OR rs.end_offset>char_length(s.raw_text))) AS invalid_source_range,
    EXISTS(SELECT 1 FROM resume_record r WHERE r.version_id=x.version AND 'profile.name'=ANY(r.moka_source_fields)) name_from_134
FROM selected x
"""


def labels(items, key):
    return {fingerprint(label) for item in items if (label := usable(item.get(key)))}


def measure(rows, offset):
    coverage = Counter()
    paths = Counter()
    latency = {}
    name_source = Counter()
    compared = {field:Counter(matches=0, reference=0) for field in ("name", "school", "company", "phone")}
    for row in rows:
        if not row["completed"]:
            continue
        coverage["published"] += 1
        for key in ("name","schools","companies","phones","avatar","work_paragraphs","has_preview","watermarked"):
            coverage[key] += bool(row[key])
        for key in ("lost_previous_avatar","invalid_source_range"):
            coverage[key] += bool(row.get(key))
        name_source["source_134"] += row["name_from_134"]
        name_source["parsed_or_reviewed"] += bool(row["name"]) and not row["name_from_134"]
        paths[row["parse_path"] or "unknown"] += 1
        if row["parse_duration_ms"] is not None:
            latency.setdefault(row["parse_path"], []).append(row["parse_duration_ms"])
        source = row["source_fields"] or {}
        wanted_name = usable_name(source.get("name"))
        expected = {
            "name": {fingerprint(wanted_name)} if wanted_name else set(),
            "school": labels(source.get("education",[]), "school"),
            "company": labels(source.get("work",[]), "company"),
            "phone": {source["phone"]} if CONTACT["phone"].fullmatch(source.get("phone","")) else set(),
        }
        actual = {"name": {fingerprint(row["name"])} if row["name"] else set(),
                  "school": set(map(fingerprint,row["schools"])),
                  "company": set(map(fingerprint,row["companies"])), "phone":set(row["phones"])}
        for field, counts in compared.items():
            counts["reference"] += len(expected[field])
            counts["matches"] += len(expected[field] & actual[field])
    from statistics import median

    return {"batch":offset//500+1,"offset":offset,"documents":len(rows),"coverage":dict(coverage),
            "name_origin":dict(name_source),"paths":dict(paths),
            "median_parse_ms":{k:median(values) for k,values in latency.items()},
            "field_concordance_with_134":{key:{**row,"rate":row["matches"]/row["reference"] if row["reference"] else None}
                                         for key,row in compared.items()},
            "independent_accuracy":None}


def main():
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("manifest",type=Path)
    parser.add_argument("--complete-only", action="store_true")
    args=parser.parse_args()
    targets=list(map(json.loads,args.manifest.read_text().splitlines()))
    with owner_engine.connect() as cn:
        cn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        for offset in range(0,len(targets),500):
            batch=targets[offset:offset+500]
            scope=json.dumps([{"aid":row["aid"],"vid":row["vid"]} for row in batch])
            report=measure(cn.execute(text(SQL),{"targets":scope}).mappings().all(),offset)
            if not args.complete_only or report["coverage"].get("published",0)==len(batch):
                print(json.dumps(report,ensure_ascii=False),flush=True)


if __name__=="__main__":
    main()
