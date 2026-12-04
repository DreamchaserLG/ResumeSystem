CREATE TABLE ftp_import_request (
    job_id bigint NOT NULL REFERENCES job(id) ON DELETE CASCADE,
    request_id uuid NOT NULL,
    folder_path text NOT NULL,
    path text NOT NULL UNIQUE,
    sha256 text NOT NULL,
    application_id bigint REFERENCES application(id) ON DELETE SET NULL,
    version_id bigint REFERENCES resume_version(id) ON DELETE SET NULL,
    accepted_at timestamptz NOT NULL DEFAULT now(),
    attempted_at timestamptz,
    finished_at timestamptz,
    fail_reason text,
    PRIMARY KEY (job_id,request_id)
);

CREATE INDEX pending_ftp_upload ON ftp_import_request (accepted_at)
WHERE finished_at IS NULL;
