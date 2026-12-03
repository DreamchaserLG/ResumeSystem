-- user-folder-permissions (C02 用户拍板)：清零 department_admin 存量部门授权。
-- 执行后所有 HR 账号的文件夹权限为空，由超级管理员在用户管理页经「文件夹权限」下拉重新分配。
-- 幂等：可重复执行；不触碰 system_admin（超管）与其他业务表。
-- subfolder-folder-permissions：user_folder_perm 授权路径事实源一并清零。
DELETE FROM department_admin;
DELETE FROM user_folder_perm;
