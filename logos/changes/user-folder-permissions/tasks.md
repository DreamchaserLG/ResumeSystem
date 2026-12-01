# 实现任务

## [delta] 规格变更

- [x] 产出 delta 文件到 `deltas/prd/2-product-design/2-page-design/core-01-user-folder-permissions.html` — 用户管理页改版原型（无部门筛选、文件夹权限列与多选编辑、创建对话框文件夹多选；plan 阶段已随提案产出）
- [x] 产出 delta 文件到 `deltas/api/core-folder-permissions.yaml` — OpenAPI 规格：新增 PUT /admin/users/{user_id}/folders，POST /admin/users payload 改 folder_paths，organization/settings users 行新增 folders 字段（整文件替换，首行 ADDED 控制行）
- [x] 产出 delta 文件到 `deltas/test/core-S01-test-cases.md` — 新建 S01 用户文件夹权限测试规格（UT/ST：授权修改、全公司语义、payload 映射、perm_version 失效、非法文件夹校验；ADDED 整文件）

## [code] 代码实现

（本段在 plan 段留空：本提案需要代码实现——admin.py 端点、UserManagementView.vue 改版、conftest reporter 钩子、新测试、verify.pre_run_command 修复——但 `[code]` 切片由 merge 后的 `slice-planner` 基于已合并规格和真实 UT/ST ID 统一规划。此处仅保留 `## [code]` 标题，勿提前填写切片项。）
