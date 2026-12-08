"""核对活动简历的字段，并有备份地修复已确认的结构化正文残句。"""
import argparse
from collections import Counter
import json
import os
from pathlib import Path

from sqlalchemy import text

from app.core.db import owner_engine
from app.core.resume_text import clean_resume_prose, clean_resume_title, text_identity

ACTIVE = """
    SELECT active_version_id AS version_id FROM application WHERE deleted_at IS NULL AND active_version_id IS NOT NULL
    UNION
    SELECT active_version_id FROM talent WHERE removed_at IS NULL AND onboarding_source_path IS NOT NULL
      AND active_version_id IS NOT NULL
"""
TABLES = {
    "resume_profile": ("version_id", "record_no"),
    "resume_card_private": ("version_id",),
    "resume_contact": ("version_id", "record_no"),
    "resume_education": ("version_id", "record_no"),
    "resume_work": ("version_id", "record_no"),
    "resume_project": ("version_id", "record_no"),
    "resume_skill": ("version_id", "record_no"),
    "resume_extra_value": ("version_id", "record_no", "span_no"),
}
EXPERIENCES = (
    ("work", "resume_work", "company", "title"),
    ("project", "resume_project", "project_name", "role"),
)


def audit_counts(connection):
    totals = {}
    for table, excluded in TABLES.items():
        totals[table] = dict(connection.execute(text(f"""
            WITH active AS ({ACTIVE}), values AS (
                SELECT t.version_id, to_jsonb(t)-CAST(:excluded AS text[]) AS fields
                FROM {table} t JOIN active USING(version_id)
            ), copies AS (
                SELECT count(*) n FROM values GROUP BY version_id,fields
            )
            SELECT coalesce(sum(n),0)::int AS records,
                   coalesce(sum(n-1),0)::int AS repeated_records FROM copies
        """), {"excluded": list(excluded)}).mappings().one())
    return totals


def duplicate_fields(connection, table, excluded):
    # 清理重复的结构化值，原记录和证据坐标继续供复核与索引引用。
    return list(connection.execute(text(f"""
        WITH active AS ({ACTIVE}), fields AS (
            SELECT t.version_id,t.record_no,to_jsonb(t) AS original,
                   row_number() OVER (
                       PARTITION BY t.version_id,to_jsonb(t)-CAST(:excluded AS text[]),
                                    r.moka_source_id,r.moka_source_fields,trust.fields,issues.reasons
                       ORDER BY protected.flag DESC,t.record_no
                   ) AS ordinal,
                   protected.flag AS protected
            FROM {table} t JOIN active USING(version_id)
            LEFT JOIN resume_record r USING(version_id,record_no)
            CROSS JOIN LATERAL (
                SELECT count(*)>0 AS flag
                FROM application_field_review a
                WHERE (a.version_id,a.record_no)=(t.version_id,t.record_no)
            ) reviews
            CROSS JOIN LATERAL (
                SELECT coalesce(array_agg(DISTINCT e.field_key ORDER BY e.field_key),ARRAY[]::text[]) AS fields,
                       coalesce(bool_or(s.extraction_method='manual'),false) AS manual
                FROM resume_evidence_link e JOIN resume_source_span s USING(version_id,span_no)
                WHERE (e.version_id,e.record_no)=(t.version_id,t.record_no)
                  AND NOT s.is_sensitive AND s.span_kind<>'photo'
                  AND e.start_offset>=0 AND e.end_offset>e.start_offset AND e.end_offset<=char_length(s.raw_text)
            ) trust
            CROSS JOIN LATERAL (
                SELECT coalesce(jsonb_object_agg(i.field_key,i.reason),'{{}}'::jsonb) AS reasons
                FROM resume_field_issue i WHERE (i.version_id,i.record_no)=(t.version_id,t.record_no)
            ) issues
            CROSS JOIN LATERAL (
                SELECT (reviews.flag OR trust.manual OR coalesce((to_jsonb(t)->>'reviewed')::boolean,false)) AS flag
            ) protected
        )
        SELECT version_id,record_no,original FROM fields WHERE ordinal>1 AND NOT protected
        ORDER BY version_id,record_no
    """), {"excluded":list(excluded)}).mappings())


def corrections(connection):
    updates = {}
    counts = Counter()
    for kind, table, name, title in EXPERIENCES:
        rows = connection.execute(text(f"""
            WITH active AS ({ACTIVE}), protected AS (
                SELECT DISTINCT version_id,record_no,field_key FROM application_field_review
                WHERE version_id IN (SELECT version_id FROM active)
                UNION
                SELECT e.version_id,e.record_no,e.field_key FROM resume_evidence_link e
                JOIN active USING(version_id) JOIN resume_source_span s USING(version_id,span_no)
                WHERE s.extraction_method='manual'
            )
            SELECT d.version_id,d.record_no,d.{name} AS heading,d.{title} AS role,d.description,
                   '{kind}.description'=ANY(coalesce(r.moka_source_fields,ARRAY[]::text[]))
                       OR EXISTS(SELECT 1 FROM protected p WHERE (p.version_id,p.record_no)=(d.version_id,d.record_no)
                                 AND p.field_key='{kind}.description') AS protected_description,
                   '{kind}.{title}'=ANY(coalesce(r.moka_source_fields,ARRAY[]::text[]))
                       OR EXISTS(SELECT 1 FROM protected p WHERE (p.version_id,p.record_no)=(d.version_id,d.record_no)
                                 AND p.field_key='{kind}.{title}') AS protected_role
            FROM {table} d JOIN active USING(version_id) JOIN resume_record r USING(version_id,record_no)
            ORDER BY d.version_id,d.record_no
        """)).mappings()
        edits = []
        for row in rows:
            old_role, old_text = row["role"], row["description"]
            new_role = clean_resume_title(old_role) if kind == "work" else old_role
            new_text = clean_resume_prose(
                [old_text or ""], headers=(row["heading"], new_role), work=kind == "work", preserve_breaks=True,
            ) or None
            if text_identity(new_text) == text_identity(old_text) or row["protected_description"]:
                new_text = old_text
            if row["protected_role"]:
                new_role = old_role
            if (new_role,new_text) != (old_role,old_text):
                edits.append({"version_id":row["version_id"],"record_no":row["record_no"],
                              "old_role":old_role,"old_text":old_text,"role":new_role,"description":new_text})
                counts[f"{kind}_roles"] += int(new_role != old_role)
                counts[f"{kind}_descriptions"] += int(new_text != old_text)
                counts[f"{kind}_records"] += 1
        updates[table] = (title, edits)
    return updates, counts


def apply(connection, updates, duplicates, backup_path):
    descriptor = os.open(backup_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as backup:
        for table, rows in duplicates.items():
            for row in rows:
                backup.write(json.dumps({"table":table,"restore_row":row["original"]},ensure_ascii=False)+"\n")
        for table, (title, edits) in updates.items():
            for edit in edits:
                backup.write(json.dumps({"table":table,"role_column":title,**edit},ensure_ascii=False)+"\n")
        backup.flush()
        os.fsync(backup.fileno())
    for table, rows in duplicates.items():
        if rows:
            removed = connection.execute(text(f"""
                DELETE FROM {table} t WHERE version_id=:version_id AND record_no=:record_no
                  AND to_jsonb(t)=CAST(:original AS jsonb)
            """), [{**row,"original":json.dumps(row["original"],ensure_ascii=False)} for row in rows])
            if removed.rowcount != len(rows):
                raise RuntimeError("重复字段在核对后发生变化，修复已回滚")
    for table, (title, edits) in updates.items():
        removed_keys={(row["version_id"],row["record_no"]) for row in duplicates.get(table,())}
        edits = [edit for edit in edits if (edit["version_id"],edit["record_no"]) not in removed_keys]
        if edits:
            updated = connection.execute(text(f"""
                UPDATE {table} SET {title}=:role,description=:description
                WHERE version_id=:version_id AND record_no=:record_no
                  AND {title} IS NOT DISTINCT FROM :old_role AND description IS NOT DISTINCT FROM :old_text
            """), edits)
            if updated.rowcount != len(edits):
                raise RuntimeError("字段在核对后发生变化，修复已回滚")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", type=Path, metavar="备份文件")
    options = parser.parse_args()
    with owner_engine.begin() as connection:
        if options.apply is None:
            connection.execute(text("SET TRANSACTION READ ONLY"))
        else:
            connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
            connection.execute(text("SET LOCAL lock_timeout='5s'"))
        connection.execute(text("SET LOCAL statement_timeout='60s'"))
        active = connection.execute(text(f"SELECT count(*) FROM ({ACTIVE}) a")).scalar_one()
        totals = audit_counts(connection)
        updates, counts = corrections(connection)
        duplicates = {table:duplicate_fields(connection,table,TABLES[table])
                      for table in ("resume_contact","resume_education","resume_work","resume_project","resume_skill","resume_extra_value")
                      if totals[table]["repeated_records"]}
        if options.apply is not None:
            apply(connection, updates, duplicates, options.apply)
    print(json.dumps({"versions":active,"tables":totals,"corrections":dict(counts),
                      "duplicate_fields":{table:len(rows) for table,rows in duplicates.items()},
                      "applied":options.apply is not None},ensure_ascii=False))


if __name__ == "__main__":
    main()
