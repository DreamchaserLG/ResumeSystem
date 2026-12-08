-- 申请和入职状态变动与缓存失效在同一事务内提交。
CREATE FUNCTION bump_screening_revision() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
BEGIN
    UPDATE public.search_state SET search_revision=search_revision+1 WHERE singleton;
    RETURN NULL;
END;
$$;

REVOKE ALL ON FUNCTION bump_screening_revision() FROM PUBLIC;

CREATE TRIGGER screening_application_insert_delete
AFTER INSERT OR DELETE ON application
FOR EACH STATEMENT EXECUTE FUNCTION bump_screening_revision();

CREATE TRIGGER screening_application_update
AFTER UPDATE OF candidate_id,job_id,active_version_id,handling_department_id,submitted_at,status,deleted_at ON application
FOR EACH STATEMENT EXECUTE FUNCTION bump_screening_revision();

CREATE TRIGGER screening_talent_visibility
AFTER INSERT OR DELETE OR UPDATE OF candidate_id,status,removed_at ON talent
FOR EACH STATEMENT EXECUTE FUNCTION bump_screening_revision();

CREATE TRIGGER screening_job_title_update
AFTER UPDATE OF title ON job
FOR EACH STATEMENT EXECUTE FUNCTION bump_screening_revision();
