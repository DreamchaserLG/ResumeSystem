INSERT INTO field_usage_policy(field_key,purpose,allowed,reason,policy_version)
SELECT 'profile.gender',purpose,true,'仅使用简历与原始投递记录明确提供的性别',s.policy_version
FROM search_state s CROSS JOIN (VALUES ('preview'),('filter')) AS use_case(purpose)
WHERE s.singleton
ON CONFLICT (field_key,purpose,policy_version)
DO UPDATE SET allowed=excluded.allowed,reason=excluded.reason;
