-- 工作台分数表曾随另一条分支的 040 迁移落库，两种历史库统一保留现有数据。
CREATE TABLE IF NOT EXISTS workspace_job_score (
    application_id bigint NOT NULL REFERENCES application(id) ON DELETE CASCADE,
    job_id bigint NOT NULL REFERENCES job(id) ON DELETE CASCADE,
    version_id bigint NOT NULL REFERENCES resume_version(id) ON DELETE CASCADE,
    policy_version integer NOT NULL,
    score_version text NOT NULL,
    input_stamp text NOT NULL,
    payload jsonb NOT NULL,
    match_total double precision GENERATED ALWAYS AS ((payload->'score'->>'total')::double precision) STORED,
    calculated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (application_id, job_id, score_version)
);

CREATE INDEX IF NOT EXISTS workspace_job_score_order
    ON workspace_job_score (job_id, score_version, match_total DESC NULLS LAST, application_id DESC);

ALTER TABLE workspace_job_score ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS workspace_score_read ON workspace_job_score;
CREATE POLICY workspace_score_read ON workspace_job_score FOR SELECT TO rs_app USING (
    app_client_id() IS NULL
    AND policy_version=(SELECT policy_version FROM search_state WHERE singleton)
    AND EXISTS (
        SELECT 1 FROM application a JOIN job j ON j.id=workspace_job_score.job_id
        WHERE a.id=workspace_job_score.application_id AND a.active_version_id=workspace_job_score.version_id
          AND a.deleted_at IS NULL AND a.status<>'closed'
          AND a.handling_department_id=ANY(app_departments())
          AND (a.job_id=j.id OR (a.job_id IS NULL AND a.handling_department_id=j.department_id))
    )
);
GRANT SELECT ON workspace_job_score TO rs_app;
