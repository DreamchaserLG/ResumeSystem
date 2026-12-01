## S01：用户文件夹权限 — 测试用例

### S01：用户文件夹权限

> 授权单位为岗位管理页顶层文件夹（`ftp_catalog_folder` 中不含 `/` 且 `department_id` 非空的 path），底层翻译为 `department_admin` 部门授权；`"*"` 表示全公司。维度标注：黑盒 = HTTP 契约行为；白盒 = 服务端翻译/差量逻辑。

#### 一、单元测试用例

| ID | 维度 | 用例 | 前置 | 步骤 | 验收标准 |
|---|---|---|---|---|---|
| UT-S01-01 | 黑盒 | 授予单个顶层文件夹 | 超管会话；存在绑定部门的顶层文件夹 F1（部门 D1）与 F2（部门 D2） | PUT /admin/users/{id}/folders body={"folders":["F1"]} | 200；department_admin 仅新增 (D1,user)；响应 folders==["F1"] |
| UT-S01-02 | 黑盒 | 全公司语义 | 超管会话；存在 ≥2 个 active 部门 | PUT folders=["*"] | 200；department_admin 含全部 active 部门；响应 folders==["*"] |
| UT-S01-03 | 黑盒 | 非法文件夹校验 | 超管会话 | PUT folders=["不存在的目录"] / PUT folders=["<未绑定部门的顶层目录>"] | 404 / 422；department_admin 无变化 |
| UT-S01-04 | 白盒 | 差量更新与失效 | 账号已授权 [F1]；记 perm_version=v0 | PUT folders=["F1","F2"] | 仅新增 D2；perm_version==v0+1；审计含 permission_grant(D2) |
| UT-S01-05 | 黑盒 | 越权与自我保护 | 目标为超管账号 / 操作者本人 | PUT folders=["F1"] | 403；department_admin 无变化 |
| UT-S01-06 | 黑盒 | 创建账号带 folder_paths | 超管会话 | POST /admin/users body 含 folder_paths=["F1"] | 200；新账号 department_admin 含 D1；响应 folders==["F1"] |
| UT-S01-07 | 黑盒 | 创建账号未分配 | 超管会话 | POST /admin/users body 无 folder_paths | 200；department_admin 无该账号行；响应 folders==[] |
| UT-S01-08 | 黑盒 | organization folders 反解 | 账号授权部门 D1（D1 下有顶层 F1） | GET /admin/organization | users 行 folders==["F1"]；departments 字段保留 |

#### 二、场景测试用例（API 编排）

| ID | 维度 | 场景 | 前置 | 步骤 | 验收标准 |
|---|---|---|---|---|---|
| ST-S01-01 | 黑盒 | 授权→会话失效闭环 | HR 账号已登录（会话 v0），可访问 D1 岗位 | 超管 PUT folders=["F2"]；HR 用旧会话请求任意业务接口；HR 重新登录后请求 | 旧会话返回 401（权限已变更）；新会话仅见 D2 相关数据，D1 数据 403/不可见 |
| ST-S01-02 | 黑盒 | 部门级数据可见性 | HR 授权 [F1]（部门 D1） | HR 请求岗位列表 / 工作台 / 统计 | 仅 D1 的岗位/申请可见；D2 岗位不可见；scope 字段与既有 RLS 行为一致 |
| ST-S01-03 | 黑盒 | 全公司可见性 | HR 授权 ["*"] | HR 请求岗位列表 / 顶层文件夹目录 | 全部顶层文件夹与全部部门岗位可见（等价超管数据视图，但管理端点仍 403） |
| ST-S01-04 | 黑盒 | 清零脚本幂等 | department_admin 存量若干行 | 执行 scripts/clear_department_grants.sql 两次 | 第一次后行数为 0；第二次无报错；审计不含清零记录（数据操作非业务授权） |
| ST-S01-05 | 黑盒 | 遗留端点兼容 | AdminView 场景 | POST /admin/grant-dept-hr；GET /admin/organization | grant-dept-hr 仍 200；organization 同时返回 departments（数值）与 folders（path） |

#### 三、验收门

- 全部 UT/ST 用例有对应 JSONL 结果（`logos/resources/verify/test-results.jsonl`），`openlogos verify` PASS。
- 手工确认项（不入 JSONL）：原型交互与实现一致（权限下拉多选、全公司互斥联动、创建对话框文件夹多选）。
