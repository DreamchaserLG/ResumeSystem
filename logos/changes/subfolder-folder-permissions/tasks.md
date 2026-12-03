# 实现任务

## [delta] 规格变更

- [x] 产出 delta 文件到 `deltas/prd/2-product-design/2-page-design/core-02-subfolder-permission-selector.html` — 选择器层级化原型（plan 阶段产出）
- [x] 产出 delta 文件到 `deltas/database/core-subfolder-permissions.sql` — 迁移 055：user_folder_perm 表 DDL（RLS + 自读策略 + rs_app SELECT，整文件 ADDED 控制行）
- [x] 产出 delta 文件到 `deltas/api/core-subfolder-permissions.yaml` — OpenAPI：PUT folders 接受任意层级路径 + jobs 列表 scope 语义 + 会话 folder_prefixes（整文件 ADDED 控制行）
- [x] 产出 delta 文件到 `deltas/test/core-S03-test-cases.md` — S03 子文件夹权限测试规格（ADDED 整文件）

## [code] 代码实现

- [x] 单切片：实现子文件夹授权端到端闭环——迁移 055 落库；admin.py _resolve_folder_grants 放行任意层级路径（部门继承最近祖先）+ user_folder_perm 同步 + _folders_view 直读（遗留回退顶层映射）；auth.py 登录会话与 require_auth 携带 folder_prefixes；jobs.py 列表/单岗位前缀可见性分支；ftp_catalog.py list_folders 前缀可见集 + 祖先链；UserManagementView.vue 选择器层级化（全公司+顶层分组含子文件夹）与完整路径标签；clear 脚本补清 user_folder_perm。删后续自检：六维评分 7（跨前后端+DB 迁移+契约变更+9 用例），但授权链（表→会话→可见性→UI）互相咬死，任何横切都过不了删后续门，故单片。（覆盖 UT-S03-01..07、ST-S03-01..05）

## 验证阶段修复记录

- 接手续作修复（验证阶段发现的链路缺陷）：① remove_user 补 DELETE user_folder_perm（软删不触发 FK CASCADE，规格 UT-S03-06 要求级联清除）；② _folder_prefixes_of 改走 owner_engine（rs_app 自读 RLS 策略下未设 app.user_id 恒空，会话永远拿不到前缀）；③ create_session payload 漏带 folder_prefixes（写入侧/读取侧已加但存储层遗漏）；④ set_user_folders 路径集合变化（同部门换子文件夹）也递增 perm_version 失效旧会话；⑤ jobs.py 三处引用 ftp_catalog_folder 的 SQL 改为 owner 通道预计算 scoped/bound job_id 数组（该表对 rs_app 未授权，直接引用报权限拒绝 500）。测试补齐：tests/test_subfolder_permissions.py（12 用例）+ 旧测试 422→404 语义同步；全套 134 passed + vue-tsc 通过
