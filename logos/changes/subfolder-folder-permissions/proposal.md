# 变更提案：subfolder-folder-permissions

> module: core | created: 2026-12-02

## 变更原因

用户要求：用户管理页的文件夹权限选择器支持**子文件夹**粒度——例如「百货事业部」下的具体子目录也可以单独授权，不再只能选「全公司」或整个顶层文件夹。

现状（user-folder-permissions 交付后）：授权单位仅为顶层文件夹（`_resolve_folder_grants` 对含 `/` 的 path 一律 422），选择器选项 = 全公司 + 顶层文件夹；授权经翻译层落 `department_admin`。子文件夹无法出现在授权选项中。

## 最小实现论证

> S35/S09：本段**不进 canonical 必填章节**——缺段、未填、占位残留三者均不触发任何检查。
> 它是自律提示，作用在设计发生**之前**；事后的规模信号由 change-lint 的观测 warning 承担。

- 先检索既有机制：① 翻译层（`_resolve_folder_grants`→`department_admin`）——继续复用，RLS 31 处引用零改动；② `ftp_catalog_folder`（path 主键、department_id、job_id 绑定）——子文件夹的部门可继承最近祖先（core/ftp_catalog.py 的 named_department 继承语义）；③ 会话机制（auth.py login user dict 直存 Redis、perm_version 门）——folder_prefixes 加一个键即随版本失效；④ jobs.py 可见性 SQL（department 数组过滤）与 ftp_catalog.py list_folders（department scope 驱动可见集）——本次新增前缀可见性分支。不够用的点：授权存储只有 department 粒度，无法表达「授了哪个具体路径」，显示与子树隔离均不可能。
- 为什么不能更小：只放行含 `/` 的 path 进翻译层（最小改法）会让显示回退成部门映射的顶层文件夹（丢失真实授权路径），且同部门兄弟子文件夹在岗位树上仍全部可见——「授子文件夹」退化为「授其部门」，与顶层授权无差别，等于没做；不落库新表而塞进 department_admin 注释/扩展列则污染 31 处引用的既有模型。因此新增 `user_folder_perm(user_id, folder_path)` 作为授权意图事实源，effective departments（授权前缀子树部门并集）继续同步进 department_admin 驱动既有 RLS。
- 本提案主动砍掉的：① workspace/statistics/talent 的申请级数据改按文件夹前缀过滤——RLS 策略重写（31 处），超出小改动；这些页面保持部门粒度（授权前缀子树的部门并集），同部门兄弟子文件夹的申请数据在这些页面仍可见，如实记录为限制；② 岗位树可写性（创建/上传）改前缀判定——维持部门判定（授权即含其部门）；③ 撤掉 grant-dept-hr 遗留端点——AdminView 兼容保留，其授权在用户页显示为部门回退视图。

## 变更类型

接口级（判断依据：授权 API 接受任意层级文件夹 path 并新增可见性语义（岗位列表/详情按授权前缀），DB 新增 user_folder_perm 表；不改既有 RLS 策略与部门语义；附用户管理页选择器层级化 UI 变更）

## 变更范围

- 影响的需求文档：无
- 影响的功能规格：无
- 影响的业务场景：无（授权粒度细化，业务流程不变）
- 影响的 API：`app/api/admin.py`——`_resolve_folder_grants` 放行任意层级 present 文件夹（部门解析：自身 department_id，为空则继承最近祖先；完全无部门绑定则 422）；授权写入同步 `user_folder_perm`；`_folders_view` 直读 `user_folder_perm`（department_admin-only 的遗留授权回退为顶层文件夹映射）。`app/api/auth.py`——登录会话增加 `folder_prefixes`（`user_folder_perm` 全量路径，'\*'=全公司），require_auth 载入 AuthContext。`app/api/jobs.py`——非超管且有 folder_prefixes 时，岗位列表/单岗位可见性增加前缀分支（岗位绑定文件夹路径命中前缀 → 可见；未绑定文件夹的岗位按部门回退；有本人申请的岗位保持可见）；无 folder_prefixes 的用户走原部门规则。`app/api/ftp_catalog.py`——list_folders 非超管分支：有 folder_prefixes 时可见集 = 命中前缀的目录 + 其祖先链；否则走原部门 scope
- 影响的 DB 表：新增 `user_folder_perm(user_id, folder_path, granted_by, created_at)`（迁移 055，RLS 启用 + 自读策略 + rs_app SELECT 授权）；`department_admin` 结构不变（仍为授权执行层）
- 影响的编排测试：新建 `logos/resources/test/core-S03-test-cases.md`（ADDED 整文件）：子文件夹授权解析/校验、前缀可见性（兄弟子树岗位隔离）、'\*' 全公司不回归、遗留部门授权回退显示、perm_version 失效
- 影响的代码（无 delta，merge 后实施）：`frontend/src/views/UserManagementView.vue` 选择器层级化（全公司 + 顶层分组含子文件夹，授权列按完整路径显示）、`migrations/sql/055_user_folder_permissions.sql`、`scripts/clear_department_grants.sql` 补清 user_folder_perm

## 部署影响

- 是否需要部署：否
- 部署原因：迁移 055 需在本地库执行（实施阶段完成），但无独立部署物；前后端同仓库构建，本地验证即可
- 影响环境：本地
- 是否涉及数据迁移：是（新增 user_folder_perm 表；存量 department_admin 授权为部门粒度、无对应路径行，回退显示覆盖，无需数据回填）
- 是否需要回滚预案：否（新表独立，回滚 = 删表）
- 是否需要 smoke：否

## UI/UX 变更声明

```yaml
ui_impact: true # 用户管理页权限选择器层级化
design_system_mode: generated # generated | fallback（fallback 时须填 design_system_fallback_reason）
design_system_fallback_reason: ""
pages: # 每项 {id, prototype: core-NN-<slug>.html, description}
  - id: subfolder-permission-selector
    prototype: core-02-subfolder-permission-selector.html
    description: 文件夹权限选择器层级化原型——全公司 + 顶层文件夹分组含子文件夹选项，授权列按完整路径标签显示
```

## 决策澄清

```yaml
schema: openlogos/clarification@1
mode: adaptive
status: complete
impacts:
  data:
    status: none
    reason: 新增 user_folder_perm 表（迁移 055），存量授权无路径行由回退显示覆盖；不触生产数据
  compatibility:
    status: none
    reason: RLS 策略与 department_admin 语义零改动；无 folder_prefixes 的用户走原部门规则（AdminView 遗留授权完全兼容）；'*' 全公司语义不变
  security_privacy:
    status: none
    reason: 可见性收敛（前缀命中才可见）而非放大；修改仍限超管且 bump perm_version
  public_release:
    status: none
    reason: 无任何发布行为
  external_commitment:
    status: none
    reason: 内部管理端点契约扩展已同步前后端
decisions:
  - id: C01
    category: product
    source: user
    question: 文件夹权限是否支持子文件夹粒度
    answer: 支持——选择器提供顶层文件夹下的子文件夹选项（如百货事业部下的子目录），授权/显示按完整路径；可见性在岗位页按授权前缀隔离
    reason: 用户原话「加上下面的子文件夹的权限…不只是全文件夹」
    impact: 新表 user_folder_perm + 岗位页前缀可见性 + 选择器层级化
    rejected: 仅放行子路径进部门翻译（授权显示与隔离退化为部门粒度，等于没做）
unresolved: []
defaults:
  - choice: workspace/statistics/talent 的申请级数据保持部门粒度（授权前缀子树部门并集），不做文件夹前缀过滤
    reason: RLS 策略 31 处引用重写超出小改动；岗位页（用户主看面）已按前缀隔离；同部门兄弟子文件夹的申请数据在这些页面可见，如实记录为限制
  - choice: 子文件夹部门解析继承最近祖先（自身 department_id 为空时），完全无部门绑定的文件夹不可授权（422）
    reason: 与 core/ftp_catalog.py 的 named_department 继承语义一致；无部门绑定无法驱动翻译层
  - choice: 无 folder_prefixes 的用户（仅遗留部门授权）走原部门规则——岗位树按部门可见
    reason: AdminView 遗留授权完全兼容，行为不变
  - choice: 岗位树可写性维持部门判定
    reason: 授权即含其部门；可写性与 RLS 写策略一致
```

## 变更概述

授权模型升级为「路径前缀事实源 + 部门执行层」双层：

1. **授权存储**：新增 `user_folder_perm(user_id, folder_path)`（迁移 055，'_'=全公司）记录精确授权路径（任意层级）；PUT folders / create_user 校验路径存在性后写入此表，并解析 effective departments（自身部门，空则继承最近祖先；'_'=全部 active 部门）做 department_admin 差量同步——RLS 管线零改动。
2. **可见性**：AuthContext 新增 folder_prefixes（登录会话携带，perm_version 门失效）。岗位列表/详情（jobs.py）：有前缀的用户按「岗位绑定文件夹路径命中前缀」判定，未绑定文件夹的岗位按部门回退，本人申请岗位保持可见；岗位文件夹树（ftp_catalog.py）：可见集 = 命中前缀目录 + 祖先链。无前缀用户（遗留部门授权）行为不变。
3. **前端**：选择器层级化（全公司 + 顶层文件夹分组含子文件夹选项）；授权列按完整路径标签显示；organization/settings folders 字段直读 user_folder_perm（忠实显示，遗留授权回退顶层映射）。

验收：子文件夹授权后岗位页仅见授权子树（兄弟子树隔离）、'\*' 不回归、遗留授权兼容、perm_version 失效；全量 pytest + openlogos verify PASS。
