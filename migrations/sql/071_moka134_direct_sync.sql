-- 原始字段来源和原文证据使用相同的检索政策，Moka 字段只登记 JSON 路径。
ALTER TABLE resume_source_span DROP CONSTRAINT resume_source_span_extraction_method_check;
ALTER TABLE resume_source_span ADD CONSTRAINT resume_source_span_extraction_method_check CHECK (
    extraction_method IN ('pdf_text','ocr','docx_paragraph','docx_table','docx_header','docx_footer',
                          'layout_detection','manual','moka_field')
);
ALTER TABLE resume_source_span ADD CONSTRAINT moka_field_locator_check CHECK (
    extraction_method <> 'moka_field' OR (locator ? 'json_path' AND NOT (locator ? 'page'))
);
ALTER TABLE moka_verified_fields DROP CONSTRAINT moka_verified_fields_source_resume_id_check;
ALTER TABLE moka_verified_fields ADD CONSTRAINT moka_verified_fields_source_resume_id_check
    CHECK (source_resume_id ~ '^(temp-)?[0-9]+$');

ALTER TABLE resume_source_import
    ADD COLUMN moka_candidate_id text,
    ADD COLUMN source_payload_hash text CHECK (source_payload_hash ~ '^[0-9a-f]{64}$'),
    ADD COLUMN direct_review_reason text,
    ADD COLUMN source_salary_text text;
CREATE INDEX resume_source_import_candidate_lookup
    ON resume_source_import (source_system,moka_candidate_id) WHERE moka_candidate_id IS NOT NULL;
CREATE INDEX resume_source_import_application_lookup
    ON resume_source_import (source_system,moka_application_id) WHERE moka_application_id IS NOT NULL;

ALTER TABLE resume_work ADD COLUMN source_department text,
    ADD COLUMN reporting_to text, ADD COLUMN direct_report_count integer CHECK (direct_report_count >= 0),
    ADD COLUMN reason_for_leaving text;
ALTER TABLE resume_card_private
    ADD COLUMN birth_date date,
    ADD COLUMN birth_year smallint CHECK (birth_year BETWEEN 1901 AND 9999);
ALTER TABLE resume_version ADD COLUMN moka_sync_batch_no text;

-- 手工导入登记以受信任连接读取，统一纳入业务表行级安全基线。
ALTER TABLE ftp_import_request ENABLE ROW LEVEL SECURITY;
ALTER TABLE ftp_import_request FORCE ROW LEVEL SECURITY;
REVOKE ALL ON ftp_import_request FROM PUBLIC,rs_app;

CREATE TABLE moka134_sync_batch (
    run_date date PRIMARY KEY,
    batches jsonb NOT NULL CHECK (jsonb_typeof(batches)='array'),
    completed_at timestamptz NOT NULL DEFAULT now(),
    outcome jsonb NOT NULL CHECK (jsonb_typeof(outcome)='object')
);
ALTER TABLE moka134_sync_batch ENABLE ROW LEVEL SECURITY;
ALTER TABLE moka134_sync_batch FORCE ROW LEVEL SECURITY;
REVOKE ALL ON moka134_sync_batch FROM PUBLIC,rs_app;
