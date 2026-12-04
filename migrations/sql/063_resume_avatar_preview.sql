-- 只补默认预览用途。显式设置的策略、部门权限和文件检查继续生效。
WITH granted AS (
    INSERT INTO field_usage_policy(field_key,purpose,allowed,reason,policy_version)
    SELECT 'profile.avatar','preview',true,'授权招聘人员在简历管理中查看原文头像',policy_version
    FROM search_state WHERE singleton
    ON CONFLICT DO NOTHING
    RETURNING 1
)
UPDATE search_state SET search_revision=search_revision+1
WHERE singleton AND EXISTS (SELECT 1 FROM granted);
