ALTER TABLE job_retrieval_index ADD COLUMN cache_generation bigint GENERATED ALWAYS AS IDENTITY;
ALTER TABLE resume_retrieval_index ADD COLUMN cache_generation bigint GENERATED ALWAYS AS IDENTITY;
ALTER TABLE search_state ADD COLUMN workspace_score_revision bigint NOT NULL DEFAULT 1;

CREATE FUNCTION notify_workspace_score_refresh() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_notify('workspace_score_refresh', '');
    RETURN NULL;
END;
$$;

CREATE TRIGGER workspace_score_application
AFTER INSERT OR DELETE OR UPDATE OF job_id, active_version_id, handling_department_id, status, deleted_at ON application
FOR EACH STATEMENT EXECUTE FUNCTION notify_workspace_score_refresh();

CREATE TRIGGER workspace_score_job_index
AFTER INSERT OR UPDATE OR DELETE ON job_retrieval_index
FOR EACH STATEMENT EXECUTE FUNCTION notify_workspace_score_refresh();

CREATE TRIGGER workspace_score_resume_index
AFTER INSERT OR UPDATE OR DELETE ON resume_retrieval_index
FOR EACH STATEMENT EXECUTE FUNCTION notify_workspace_score_refresh();

CREATE TRIGGER workspace_score_policy
AFTER UPDATE OF policy_version, workspace_score_revision ON search_state
FOR EACH STATEMENT EXECUTE FUNCTION notify_workspace_score_refresh();

CREATE FUNCTION bump_workspace_score_revision() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    UPDATE search_state SET workspace_score_revision=workspace_score_revision+1 WHERE singleton;
    RETURN NULL;
END;
$$;

CREATE TRIGGER workspace_score_skills AFTER INSERT OR UPDATE OR DELETE ON skill
FOR EACH STATEMENT EXECUTE FUNCTION bump_workspace_score_revision();
CREATE TRIGGER workspace_score_skill_aliases AFTER INSERT OR UPDATE OR DELETE ON skill_alias
FOR EACH STATEMENT EXECUTE FUNCTION bump_workspace_score_revision();
CREATE TRIGGER workspace_score_field_status AFTER UPDATE OF status ON field_definition
FOR EACH STATEMENT EXECUTE FUNCTION bump_workspace_score_revision();
CREATE TRIGGER workspace_score_current_permissions AFTER UPDATE OR DELETE ON field_usage_policy
FOR EACH STATEMENT EXECUTE FUNCTION bump_workspace_score_revision();
