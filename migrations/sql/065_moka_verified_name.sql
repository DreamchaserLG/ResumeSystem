CREATE TABLE moka_verified_fields (
    document_id bigint PRIMARY KEY REFERENCES resume_document(id) ON DELETE CASCADE,
    sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    source_resume_id text NOT NULL CHECK (source_resume_id ~ '^[0-9]+$'),
    fields jsonb NOT NULL CHECK (jsonb_typeof(fields) = 'object'),
    verified_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE moka_verified_fields ENABLE ROW LEVEL SECURITY;
ALTER TABLE moka_verified_fields FORCE ROW LEVEL SECURITY;
REVOKE ALL ON moka_verified_fields FROM PUBLIC, rs_app;

ALTER TABLE resume_record
    ADD COLUMN moka_source_id text,
    ADD COLUMN moka_source_fields text[] NOT NULL DEFAULT '{}';
