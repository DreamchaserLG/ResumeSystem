"""复核活动简历的公司值，并在确认后标记待复核的解析字段。"""
import argparse
import json

from sqlalchemy import text

from app.core.db import owner_engine
from app.core.resume_text import valid_work_company
from scripts.repair_resume_fields import ACTIVE


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    with owner_engine.begin() as db:
        db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ" +
                        ("" if args.apply else " READ ONLY")))
        db.execute(text("SET LOCAL statement_timeout='60s'"))
        versions = db.execute(text(f"SELECT count(*) FROM ({ACTIVE}) a")).scalar_one()
        rows = db.execute(text(f"""
            WITH active AS ({ACTIVE})
            SELECT w.version_id,w.record_no,w.company,w.is_current,
                   (SELECT min(e.span_no) FROM resume_evidence_link e
                      WHERE (e.version_id,e.record_no,e.field_key)=(w.version_id,w.record_no,'work.company')) span_no,
                   EXISTS(SELECT 1 FROM resume_field_issue i
                      WHERE (i.version_id,i.record_no,i.field_key)=(w.version_id,w.record_no,'work.company')) flagged,
                   EXISTS(SELECT 1 FROM application_field_review review
                      WHERE (review.version_id,review.record_no,review.field_key)=(w.version_id,w.record_no,'work.company')
                        AND review.action='correct')
                   OR EXISTS(SELECT 1 FROM resume_evidence_link e JOIN resume_source_span s USING(version_id,span_no)
                      WHERE (e.version_id,e.record_no,e.field_key)=(w.version_id,w.record_no,'work.company')
                        AND s.extraction_method='manual') corrected
            FROM resume_work w JOIN active USING(version_id)
        """)).mappings().all()
        invalid = [row for row in rows if not valid_work_company(row["company"])]
        pending = [dict(row) for row in invalid if not row["flagged"] and not row["corrected"]]
        if args.apply and pending:
            db.execute(text("SET LOCAL lock_timeout='5s'"))
            db.execute(text("""
                INSERT INTO resume_field_issue(version_id,record_no,field_key,span_no,reason)
                SELECT version_id,record_no,'work.company',:span_no,'pending_review'
                FROM resume_work WHERE (version_id,record_no,company)=(:version_id,:record_no,:company)
                ON CONFLICT DO NOTHING
            """), pending)
    print(json.dumps({"versions":versions,"companies_checked":len(rows),"suspect_companies":len(invalid),
                      "suspect_ongoing":sum(row["is_current"] for row in invalid),
                      "new_review_flags":len(pending),"applied":args.apply}))


if __name__ == "__main__":
    main()
