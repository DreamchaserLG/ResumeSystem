ALTER TABLE talent
    DROP CONSTRAINT talent_status_check,
    ADD CONSTRAINT talent_status_check CHECK (
        status IN ('uncontacted','interviewing','pending_onboard','hired','rejected','blacklist','custom')
    ),
    ADD COLUMN onboarded_month date,
    ADD COLUMN onboarding_folders text[],
    ADD CONSTRAINT talent_onboarded_metadata CHECK (
        (onboarded_month IS NULL OR (status='hired' AND EXTRACT(DAY FROM onboarded_month)=1))
        AND (onboarding_folders IS NULL OR (onboarded_month IS NOT NULL AND cardinality(onboarding_folders)>0))
    );

-- 申请及其原文沿申请权限链隐藏。同一候选人的多份申请使用同一个入职状态。
CREATE FUNCTION app_candidate_onboarded(target_candidate bigint) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,public AS $$
    SELECT EXISTS (
        SELECT 1 FROM public.talent WHERE candidate_id=target_candidate AND status='hired'
    )
$$;
REVOKE ALL ON FUNCTION app_candidate_onboarded(bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app_candidate_onboarded(bigint) TO rs_app;

CREATE POLICY hired_application_super_admin ON application AS RESTRICTIVE FOR SELECT TO rs_app USING (
    (SELECT app_is_super_admin()) OR NOT app_candidate_onboarded(candidate_id)
);
CREATE POLICY hired_talent_super_admin ON talent AS RESTRICTIVE FOR SELECT TO rs_app USING (
    (SELECT app_is_super_admin()) OR status<>'hired'
);
CREATE POLICY hired_talent_followup_super_admin ON talent_followup AS RESTRICTIVE FOR SELECT TO rs_app USING (
    (SELECT app_is_super_admin()) OR status IS DISTINCT FROM 'hired'
);

CREATE INDEX talent_onboarded_month ON talent(onboarded_month) WHERE status='hired';

-- 补齐此前已安排面试但仍停留在待跟进的记录。
UPDATE talent t SET status='interviewing'
WHERE t.status='uncontacted' AND EXISTS (SELECT 1 FROM talent_interview i WHERE i.talent_id=t.id);
