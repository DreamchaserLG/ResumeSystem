-- 看板通过已验证的招聘部门范围读取申请，申请及关联表沿用原有可见性。
ALTER POLICY app_select ON application USING (
    deleted_at IS NULL AND (
        handling_department_id = ANY (app_departments())
        OR id = ANY (app_application_ids())
        OR EXISTS (
            SELECT 1 FROM integration_job ij JOIN integration_client c ON c.id = ij.client_id
            WHERE ij.job_id = application.job_id AND ij.client_id = app_client_id()
              AND c.status = 'active'
              AND (ij.handling_department_id IS NULL OR ij.handling_department_id = application.handling_department_id)
        )
    )
);
