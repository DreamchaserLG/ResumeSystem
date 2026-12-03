UPDATE field_definition
SET description='仅使用简历明确填写的性别，供获授权的简历筛选或预览'
WHERE field_key='profile.gender';

INSERT INTO field_usage_policy(field_key,purpose,allowed,reason,policy_version)
SELECT 'profile.gender','filter',true,'按简历明确填写的性别筛选',policy_version
FROM search_state WHERE singleton
ON CONFLICT DO NOTHING;
