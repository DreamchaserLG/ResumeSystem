-- 技能原文随简历展示，归一化技能字段继续服务于筛选与匹配。
INSERT INTO field_definition(field_key, display_name, value_type, description)
VALUES ('skill.description', '专业技能原文', 'text', '按原文顺序展示的技能说明');

INSERT INTO field_usage_policy(field_key, purpose, allowed, reason, policy_version, granted_by)
SELECT 'skill.description', purpose, allowed, '技能原文跟随原有技能预览设置', policy_version, granted_by
FROM field_usage_policy WHERE field_key='skill.name' AND purpose='preview';
