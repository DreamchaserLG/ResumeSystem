# 实现任务

## [delta] 规格变更

- [x] 产出 delta 文件到 `deltas/prd/2-product-design/2-page-design/core-01-user-folder-permissions.html` — 用户管理页改版原型（无部门筛选、文件夹权限列与多选编辑、创建对话框文件夹多选；plan 阶段已随提案产出）
- [x] 产出 delta 文件到 `deltas/api/core-folder-permissions.yaml` — OpenAPI 规格：新增 PUT /admin/users/{user_id}/folders，POST /admin/users payload 改 folder_paths，organization/settings users 行新增 folders 字段（整文件替换，首行 ADDED 控制行）
- [x] 产出 delta 文件到 `deltas/test/core-S01-test-cases.md` — 新建 S01 用户文件夹权限测试规格（UT/ST：授权修改、全公司语义、payload 映射、perm_version 失效、非法文件夹校验；ADDED 整文件）

## [code] 代码实现

- [ ] 单切片：实现文件夹权限授权端到端闭环——admin.py 新增 PUT /admin/users/{user_id}/folders（顶层文件夹→department 翻译、差量写入、perm_version 递增、审计）、POST /admin/users 改 folder_paths、organization/settings 增加 folders 反解字段、scripts/clear_department_grants.sql 清零脚本；前端 UserManagementView.vue 去部门筛选、文件夹权限列与多选编辑下拉、创建对话框文件夹多选、api 类型同步；tests/conftest.py 增加 OpenLogos JSONL reporter 钩子并修复 verify.pre_run_command 为 .venv/bin/python -m pytest tests -q。删后续自检：六维评分 8 分达大任务，但前端改版无前端测试管线（verify 仅 pytest），拆出前端片将产生零测试 owned 集合、无法自证 checkpoint 闭环，且 UI 与 API 契约需同片交付以保证一致性，任何垂直切法过不了删后续证伪门，故显式单片。（覆盖 UT-S01-01..08、ST-S01-01..05）