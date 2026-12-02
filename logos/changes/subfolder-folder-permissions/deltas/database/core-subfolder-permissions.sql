## ADDED — logos/resources/database/core-subfolder-permissions.sql（新文件，整文件）
-- 迁移 055：子文件夹权限授权事实源（subfolder-folder-permissions 提案）。
-- user_folder_perm 存精确授权路径（任意层级，'*'=全公司）；执行层仍为 department_admin（由应用同步），RLS 策略零改动。
CREATE TABLE user_folder_perm (
    user_id    bigint NOT NULL REFERENCES app_user(id) ON DELETE CASCADE,
    folder_path text NOT NULL,
    granted_by bigint REFERENCES app_user(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, folder_path),
    CHECK (folder_path <> '')
);
CREATE INDEX idx_user_folder_perm_path ON user_folder_perm(folder_path);
ALTER TABLE user_folder_perm ENABLE ROW LEVEL SECURITY;
CREATE POLICY user_folder_self_read ON user_folder_perm FOR SELECT TO rs_app
    USING (user_id = NULLIF(current_setting('app.user_id', true), '')::bigint);
GRANT SELECT ON user_folder_perm TO rs_app;
-- 回滚：DROP TABLE user_folder_perm;（独立新表，回滚即删）
