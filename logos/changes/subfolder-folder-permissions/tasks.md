# 实现任务

## [delta] 规格变更

- [x] 产出 delta 文件到 `deltas/prd/2-product-design/2-page-design/core-02-subfolder-permission-selector.html` — 选择器层级化原型（plan 阶段产出）
- [x] 产出 delta 文件到 `deltas/database/core-subfolder-permissions.sql` — 迁移 055：user_folder_perm 表 DDL（RLS + 自读策略 + rs_app SELECT，整文件 ADDED 控制行）
- [x] 产出 delta 文件到 `deltas/api/core-subfolder-permissions.yaml` — OpenAPI：PUT folders 接受任意层级路径 + jobs 列表 scope 语义 + 会话 folder_prefixes（整文件 ADDED 控制行）
- [x] 产出 delta 文件到 `deltas/test/core-S03-test-cases.md` — S03 子文件夹权限测试规格（ADDED 整文件）

## [code] 代码实现

（本段在 plan 段留空：本提案需要代码实现——admin.py 路径校验/同步、auth.py 会话 folder_prefixes、jobs.py 与 ftp_catalog.py 前缀可见性、UserManagementView.vue 层级选择器、clear 脚本补清——但 `[code]` 切片由 merge 后的 `slice-planner` 基于已合并规格和真实 UT/ST ID 统一规划。此处仅保留 `## [code]` 标题，勿提前填写切片项。）
