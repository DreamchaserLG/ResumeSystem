ALTER VIEW resume_ability_input RENAME TO resume_ability_source;
REVOKE SELECT ON resume_ability_source FROM rs_app;

CREATE TABLE resume_ability_input (
    version_id bigint NOT NULL REFERENCES resume_version(id) ON DELETE CASCADE,
    policy_version integer NOT NULL,
    body text NOT NULL,
    extra_text text,
    source_hash text GENERATED ALWAYS AS (md5(extra_text)) STORED,
    full_fallback boolean NOT NULL,
    PRIMARY KEY (version_id, policy_version)
);

INSERT INTO resume_ability_input (version_id, policy_version, body, extra_text, full_fallback)
SELECT s.version_id, s.policy_version, s.body, s.extra_text, s.full_fallback
FROM resume_ability_source s JOIN resume_version v ON v.id=s.version_id
WHERE v.status='published';

ALTER TABLE resume_ability_input ENABLE ROW LEVEL SECURITY;
CREATE POLICY current_ability_input ON resume_ability_input FOR SELECT TO rs_app USING (
    app_client_id() IS NULL
    AND policy_version=(SELECT policy_version FROM search_state WHERE singleton)
    AND EXISTS (
        SELECT 1 FROM application a WHERE a.active_version_id=resume_ability_input.version_id
          AND a.deleted_at IS NULL AND a.handling_department_id=ANY(app_departments())
    )
);
GRANT SELECT ON resume_ability_input TO rs_app;

CREATE FUNCTION save_published_ability_input() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
BEGIN
    INSERT INTO resume_ability_input (version_id, policy_version, body, extra_text, full_fallback)
    SELECT version_id, policy_version, body, extra_text, full_fallback
    FROM resume_ability_source WHERE version_id=NEW.id
    ON CONFLICT (version_id, policy_version) DO UPDATE
        SET body=excluded.body, extra_text=excluded.extra_text, full_fallback=excluded.full_fallback;
    RETURN NULL;
END;
$$;
REVOKE EXECUTE ON FUNCTION save_published_ability_input() FROM PUBLIC;

CREATE TRIGGER save_published_ability_input
AFTER UPDATE OF status ON resume_version FOR EACH ROW
WHEN (NEW.status='published' AND OLD.status IS DISTINCT FROM NEW.status)
EXECUTE FUNCTION save_published_ability_input();

CREATE FUNCTION save_policy_ability_inputs() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
BEGIN
    INSERT INTO resume_ability_input (version_id, policy_version, body, extra_text, full_fallback)
    SELECT s.version_id, s.policy_version, s.body, s.extra_text, s.full_fallback
    FROM resume_ability_source s JOIN resume_version v ON v.id=s.version_id
    WHERE s.policy_version=NEW.policy_version AND v.status='published'
    ON CONFLICT (version_id, policy_version) DO UPDATE
        SET body=excluded.body, extra_text=excluded.extra_text, full_fallback=excluded.full_fallback;
    PERFORM pg_notify('resume_retrieval_refresh', '');
    RETURN NULL;
END;
$$;
REVOKE EXECUTE ON FUNCTION save_policy_ability_inputs() FROM PUBLIC;

CREATE TRIGGER save_policy_ability_inputs
AFTER UPDATE OF policy_version ON search_state FOR EACH ROW
WHEN (OLD.policy_version IS DISTINCT FROM NEW.policy_version)
EXECUTE FUNCTION save_policy_ability_inputs();

CREATE TABLE workspace_job_score (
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

CREATE INDEX workspace_job_score_order
    ON workspace_job_score (job_id, score_version, match_total DESC NULLS LAST, application_id DESC);

ALTER TABLE workspace_job_score ENABLE ROW LEVEL SECURITY;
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
