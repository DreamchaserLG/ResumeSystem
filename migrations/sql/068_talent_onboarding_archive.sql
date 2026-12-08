ALTER TABLE talent ADD COLUMN onboarding_source_path text;
ALTER TABLE talent ADD CONSTRAINT talent_onboarding_archive_source
    CHECK (onboarding_source_path IS NULL OR source_application_id IS NULL);
CREATE UNIQUE INDEX talent_onboarding_source_path ON talent(onboarding_source_path)
    WHERE onboarding_source_path IS NOT NULL;

CREATE POLICY onboarding_talent_candidate ON candidate FOR SELECT TO rs_app USING (
    app_client_id() IS NULL AND (SELECT app_is_super_admin()) AND EXISTS (
        SELECT 1 FROM talent t WHERE t.candidate_id=candidate.id
          AND t.onboarding_source_path IS NOT NULL AND t.removed_at IS NULL
    )
);

CREATE POLICY onboarding_talent_version ON resume_version FOR SELECT TO rs_app USING (
    app_client_id() IS NULL AND (SELECT app_is_super_admin()) AND EXISTS (
        SELECT 1 FROM talent t WHERE t.active_version_id=resume_version.id
          AND t.onboarding_source_path IS NOT NULL AND t.removed_at IS NULL
    )
);
