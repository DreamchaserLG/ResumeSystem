CREATE TABLE job_candidate_snapshot (
    application_id bigint PRIMARY KEY REFERENCES application(id) ON DELETE CASCADE,
    version_id bigint NOT NULL REFERENCES resume_version(id) ON DELETE CASCADE,
    policy_version integer NOT NULL,
    job_title text NOT NULL,
    display_month integer NOT NULL,
    payload jsonb NOT NULL
);

ALTER TABLE job_candidate_snapshot ENABLE ROW LEVEL SECURITY;
CREATE POLICY job_candidate_snapshot_read ON job_candidate_snapshot FOR SELECT TO rs_app USING (
    app_client_id() IS NULL
    AND policy_version=(SELECT policy_version FROM search_state WHERE singleton)
    AND EXISTS (
        SELECT 1 FROM application a WHERE a.id=job_candidate_snapshot.application_id
          AND a.active_version_id=job_candidate_snapshot.version_id AND a.deleted_at IS NULL
          AND a.handling_department_id=ANY(app_departments())
    )
);
GRANT SELECT ON job_candidate_snapshot TO rs_app;
