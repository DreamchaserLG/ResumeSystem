# 变更提案：user-folder-permissions

> module: core | created: 2026-12-01

## 变更原因

用户要求：用户管理页去掉老旧的部门筛选，改用「岗位管理页面的最高级文件夹（顶层文件夹）」做权限划分——除超管外所有账号的权限均可随时修改，授权单位为任意数量的顶层文件夹（1 个、2 个…）或全部（全部显示为「全公司」），通过下拉选项修改。

现状病灶（可复现）：

1. **用户管理页无权限编辑能力**：`frontend/src/views/UserManagementView.vue` 仅在创建账号时选择一次所属部门（L229-232，必填单选），创建后无法调整；页面的部门筛选下拉（L171-173）按部门过滤账号，即用户要求去掉的"老旧部门筛选"。
2. **权限单位与业务组织脱节**：岗位已按文件夹（`ftp_catalog_folder`，path 树）组织，文件夹绑定部门（`department_id`），但授权仍以 `department` 表为单位；超管在用户管理页看到的是抽象部门 ID，而非业务上的岗位文件夹。
3. **另一处遗留授权入口**：`frontend/src/views/AdminView.vue` L64-68 仍以 department_id 表单调用 `/admin/grant-dept-hr`、`/admin/revoke-dept-hr`（本提案保持其兼容，不改该页）。

## 最小实现论证

> S35/S09：本段**不进 canonical 必填章节**——缺段、未填、占位残留三者均不触发任何检查。
> 它是自律提示，作用在设计发生**之前**；事后的规模信号由 change-lint 的观测 warning 承担。

- 先检索既有机制：① `department_admin` 授权存储 + `perm_version` 会话失效（auth.py L129-186）——**完整复用**，作为翻译层的落库目标；② `ftp_catalog_folder`（path 主键、`department_id` 外键、job_id 绑定）——作为顶层文件夹清单来源，顶层文件夹 = 不含 `/` 的 path；③ `POST /admin/grant-dept-hr` / `revoke-dept-hr`（admin.py L164-192，含 `_lock_managed_account` 复核、bump、审计）——新端点内部复用同一套写入与失效原语；④ `/admin/organization`（admin.py L295-313）——用户管理页数据源，payload 增量扩展 `folders` 字段；⑤ AdminView.vue 的部门授权表单——保留不动（同一存储，两处入口语义一致）。不够用的点：以上均以 department 为授权单位，无文件夹粒度的读写端点，也无「全公司」表达。
- 为什么不能更小：仅改 UI 标签（部门→文件夹）不可行——文件夹集合是动态的（随 FTP 目录同步/创建变化），必须在 API 层提供文件夹↔部门的解析与校验；仅前端翻译不可行——创建/修改授权是写操作，校验与审计必须发生在服务端；不动 organization payload 不可行——列表列与编辑回填需要每个用户的文件夹授权视图。
- 本提案主动砍掉的：① 重写 RLS 策略/统计/图鉴中 31 处 `department_admin` 引用为文件夹原生过滤——风险与工作量远超收益，顶层文件夹与部门在"部门目录"主流程下 1:1，翻译层语义等价；② 删除 `department` 实体或 `job.department_id`——岗位/组织架构页仍依赖部门；③ 改造 AdminView.vue 遗留部门授权表单——功能可用，另案处理；④ 顶层文件夹下多文件夹同部门的细分隔离——翻译层按部门落库，同部门顶层文件夹授权互通（如实声明，见 defaults）。

## 变更类型

接口级（判断依据：不改变需求与业务场景定义；API 契约变更——新增 PUT /admin/users/{user_id}/folders、organization/settings/create_user payload 扩展；无 DB schema 变更、无 RLS 策略变更；附用户管理页 UI 交互变更）

## 变更范围

- 影响的需求文档：无
- 影响的功能规格：无
- 影响的业务场景：无（不改业务流程；授权粒度呈现由部门改为顶层文件夹，内部语义等价映射）
- 影响的 API：`app/api/admin.py`——新增 `PUT /admin/users/{user_id}/folders`（body: `{folders: ["<顶层path>"…]|["*"]}`，服务端解析顶层文件夹→department_id，复用 `_lock_managed_account`+`perm_version`+审计）；`POST /admin/users` payload `department_id` → `folder_paths: list[str]`（`"*"` = 全公司）；`GET /admin/organization` 与 `GET /admin/settings` 的 users 行新增 `folders` 字段（顶层文件夹 path 数组，由部门授权反解）；`grant-dept-hr`/`revoke-dept-hr`/`department_accounts` 保留兼容（AdminView 使用）
- 影响的 DB 表：无 schema 变更；数据操作：按用户拍板 C02 清零 `department_admin` 存量授权（一次性数据清理脚本，超管随后经新 UI 重新分配）
- 影响的编排测试：新建 `logos/resources/test/core-S01-test-cases.md`（ADDED 整文件），UT/ST 覆盖：文件夹授权修改、全公司语义、payload 映射、perm_version 失效、非法文件夹校验
- 触及 `prd/2-product-design` 的原因：本提案为 GUI 项目（product_type: web）的用户管理页交互改版，按 proposal-ui-ux-first 规范在提案阶段产出界面原型 delta（core-01-user-folder-permissions.html），供 plan-exit 批准时一并确认界面
- 影响的代码（无 delta，merge 后实施）：`app/api/admin.py`（上述端点）、`frontend/src/views/UserManagementView.vue`（去掉部门筛选下拉与路由 query 同步；所属部门列 → 文件夹权限列，显示顶层文件夹标签或「全公司」；新增权限编辑下拉——多选「全公司」+顶层文件夹；创建对话框部门单选 → 文件夹权限多选）、`frontend/src/api/` 相关类型、`tests/conftest.py` 增加 OpenLogos JSONL reporter 钩子、新测试文件（规范 ID 命名）、`logos/logos.config.json` 的 `verify.pre_run_command` 修复为 `.venv/bin/python -m pytest tests -q`

## 部署影响

- 是否需要部署：否
- 部署原因：无 DB schema 变更、无独立部署物；前后端同仓库经 docker compose 一体构建，本地验证即可；department_admin 清零为一次性数据脚本（随代码交付 `scripts/clear_department_grants.sql`，由超管在升级窗口手动执行）
- 影响环境：无
- 是否涉及数据迁移：否（仅一次性数据清零，无 schema 变更）
- 是否需要回滚预案：否（清零操作按用户拍板 C02 执行，授权数据可随时经 UI 重建；代码回滚即恢复旧 UI，存储层完全兼容）
- 是否需要 smoke：否

## UI/UX 变更声明

```yaml
ui_impact: true # 用户管理页交互与信息架构变更（GUI 项目）
design_system_mode: generated # generated | fallback（fallback 时须填 design_system_fallback_reason）
design_system_fallback_reason: ""
pages: # 每项 {id, prototype: core-NN-<slug>.html, description}
  - id: user-folder-permissions
    prototype: core-01-user-folder-permissions.html
    description: 用户管理页改版原型——无部门筛选，账号列表新增文件夹权限列（顶层文件夹标签/全公司），权限经多选下拉修改，创建对话框含文件夹权限多选
```

## 决策澄清

```yaml
schema: openlogos/clarification@1
mode: adaptive
status: complete
impacts:
  data:
    status: none
    reason: 存量 department_admin 授权处理已由用户拍板（C02 清零重新分配，见 decisions）；无 schema 变更
  compatibility:
    status: none
    reason: organization/settings payload 仅增量新增 folders 字段、departments 字段保留（AdminView 兼容）；grant/revoke-dept-hr 端点保留；旧前端构建仍可运行
  security_privacy:
    status: none
    reason: 授权粒度呈现变化、底层部门粒度与 RLS 完全不变；权限修改仍限超管（require_super_admin），变更即 bump perm_version 使旧会话失效
  public_release:
    status: none
    reason: 无任何发布行为（无 npm publish / git tag / Release）
  external_commitment:
    status: none
    reason: 不改变对外承诺；内部管理端点契约变更已同步前后端
decisions:
  - id: C01
    category: deployment
    source: user
    question: guard 被未完成提案占用如何处理 / 存量授权如何迁移
    answer: 归档释放 guard（my-first-change 因 verify 硬门死锁，经用户全权授权手动释放）；存量授权清零重新分配
    reason: 用户明确授权"完全权限直接执行"；清零方案避免换算误差
    impact: my-first-change 留存为休眠产物；department_admin 清零脚本随代码交付
    rejected: 自动换算迁移（部门→顶层文件夹映射，无对应文件夹的授权丢弃并记录）
  - id: C02
    category: data
    source: user
    question: 现有 department_admin 部门授权数据如何处理？
    answer: 清零重新分配——删除全部存量授权行，超管经新 UI 逐个重新分配
    reason: 用户在 AskUserQuestion 中明确选择
    impact: scripts/clear_department_grants.sql 随代码交付；上线后存量 HR 账号暂时无文件夹权限，需超管重新授予
    rejected: 自动换算迁移
  - id: C03
    category: product
    source: user
    question: 文件夹权限的授权与展示语义
    answer: 授权单位=岗位管理页顶层文件夹（不含 / 的 path）；可授予任意数量（1 个、2 个…）或全部；全部显示为「全公司」；除超管外均可经下拉选项修改；超管固定为全公司
    reason: 用户原始需求原话
    impact: UI 与 API 按此语义实现
    rejected: 部门粒度直接展示（与需求不符）
unresolved: []
defaults:
  - choice: 底层落库仍按部门翻译（顶层文件夹→department_id→department_admin），同部门多个顶层文件夹授权互通
    reason: 保护 31 处 RLS/策略引用的已验证授权链；部门目录主流程下顶层文件夹与部门 1:1，语义等价
  - choice: 仅 department_id 非空的顶层文件夹可作为授权选项；无部门绑定的顶层文件夹不进选择器
    reason: 翻译层需要确定的目标部门；此类文件夹多为未完成的临时目录
  - choice: 「全公司」存储为授予全部当前 active 部门（无新增标志列）；展示时授权集合覆盖全部 active 部门即显示「全公司」
    reason: 零 schema 变更；新建部门后未授予的账号自动回到列表展示，可再次勾选全公司
  - choice: 角色标签「部门 HR」更名为「HR 账号」，概览统计「部门」计数改为「顶层文件夹」计数
    reason: 页面授权单位已改为文件夹，避免文案割裂
  - choice: FTP 未接入（ftp_source.enabled()=false）时选择器仅剩「全公司」选项
    reason: 无文件夹实体可选；用户环境已接入 FTP，此为防御性边缘处理
```

## 变更概述

采用「文件夹翻译层」设计：岗位管理页的顶层文件夹（`ftp_catalog_folder` 中不含 `/` 的 path，且 `department_id` 非空）成为用户管理页的授权单位；授权落库时翻译为对应 `department_id` 写入既有 `department_admin`，RLS 与 31 处策略引用零改动，`perm_version` 会话失效机制原样生效。

后端（admin.py）：新增 `PUT /admin/users/{user_id}/folders` 接收顶层文件夹 path 数组（`"*"` 表示全公司=全部 active 部门），服务端校验文件夹存在且绑定部门、与当前授权做差量写入、bump perm_version、写审计；`POST /admin/users` 的 `department_id` 改为 `folder_paths` 数组；`organization`/`settings` 的 users 行新增 `folders` 字段（部门授权反解为顶层文件夹 path）。

前端（UserManagementView.vue）：删除部门筛选下拉与路由 query 同步；「所属部门」列改为「文件夹权限」列——显示顶层文件夹标签，覆盖全部 active 部门或超管显示「全公司」，无授权显示「未分配」；每行新增权限修改入口，点开多选下拉（选项：全公司 + 各顶层文件夹）保存即调 PUT 端点；创建对话框「所属部门」必填单选改为「文件夹权限」多选；角色标签改为「HR 账号」，概览统计改为顶层文件夹计数。

验收（C03，用户拍板语义）：授权修改即时生效（旧会话失效）、全公司/部分授权展示正确、非法文件夹被拒、AdminView 遗留入口不受影响。测试基建（conftest reporter 钩子 + 规范 ID + verify.pre_run_command 修复）随本提案交付，支撑 `openlogos verify` 验收闭环。
