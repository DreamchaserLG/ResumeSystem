## ADDED — S03：子文件夹权限 — 测试用例

# S03：子文件夹权限

> 授权单位扩展为任意层级文件夹路径（user_folder_perm 事实源 + department_admin 执行层翻译）；岗位页可见性按授权前缀隔离（兄弟子树不可见）；'*'=全公司不回归。维度标注：黑盒 = HTTP 契约行为；白盒 = 路径解析/同步逻辑。

## 一、单元测试用例

| ID | 维度 | 用例 | 前置 | 步骤 | 验收标准 |
|---|---|---|---|---|---|
| UT-S03-01 | 黑盒 | 授予子文件夹路径 | 顶层目录 T（部门 D1，无 job）+ 绑定岗位的子目录 T/S1（D1）、T/S2（D1）+ 另一顶层 F2（D2）；超管会话 | PUT folders=["T/S1"] | 200；响应 folders==["T/S1"]；user_folder_perm 含该路径；department_admin=={D1} |
| UT-S03-02 | 白盒 | 部门继承解析 | 子目录 T/S3 自身 department_id 为空、祖先 T 绑定 D1 | PUT folders=["T/S3"] | 200；department_admin=={D1}（继承生效） |
| UT-S03-03 | 黑盒 | 非法路径校验 | 同 UT-S03-01 夹具 + 无任何部门绑定的独立子目录 T/X（department 全链为空） | PUT folders=["T/X"]→422；PUT folders=["不存在路径"]→404；PUT folders=["*","T/S1"]→422；PUT folders=["T/S1","T/S1"]→422 | 各错误码正确；department_admin 无变化 |
| UT-S03-04 | 黑盒 | 混合层级与全公司替换 | 账号已授权 ["T/S1"] | PUT folders=["T","F2"]（顶层+另一顶层）；再 PUT ["*"] | 200；department_admin 依次为 {D1,D2} → 全部 active；user_folder_perm 对应更新 |
| UT-S03-05 | 黑盒 | organization 忠实显示 | 账号授权 ["T/S1"] | GET /admin/organization | 该用户 folders==["T/S1"]（完整路径，非部门映射回退）；departments==[D1] |
| UT-S03-06 | 黑盒 | 创建账号带子文件夹路径 | 超管会话 | POST /admin/users folder_paths=["T/S1"] | 200；folders==["T/S1"]；user_folder_perm 与 department_admin 一致；删除账号后 user_folder_perm 级联清除 |
| UT-S03-07 | 黑盒 | 遗留部门授权回退显示 | 仅经 grant-dept-hr 授权 D1（无路径行） | GET /admin/organization | folders 回退为 D1 的顶层文件夹映射；departments==[D1] |

## 二、场景测试用例（API 编排）

| ID | 维度 | 场景 | 前置 | 步骤 | 验收标准 |
|---|---|---|---|---|---|
| ST-S03-01 | 黑盒 | 子树隔离的岗位可见性 | T/S1 绑定岗位 JA、T/S2 绑定岗位 JB（同部门 D1）；账号授权 ["T/S1"] 并登录 | GET /jobs；GET /job-catalog | items 含 JA 不含 JB；目录树可见 T（祖先）、T/S1，不可见 T/S2；未绑定文件夹的 D1 岗位可见（部门回退） |
| ST-S03-02 | 黑盒 | 全公司不回归 | 账号授权 ["*"] | GET /jobs；GET /job-catalog | 全部岗位与全部顶层目录可见（等价既有全公司行为） |
| ST-S03-03 | 黑盒 | 授权变更失效会话 | 账号已登录（旧会话） | 超管改为 ["T/S2"]；旧会话请求；重新登录后请求 | 旧会话 401；新会话岗位可见性变为 T/S2 子树 |
| ST-S03-04 | 黑盒 | 遗留授权用户行为不变 | 仅 grant-dept-hr 授权 D1 的账号登录 | GET /jobs；GET /job-catalog | 部门规则可见集与既有行为一致（无前缀分支触发） |
| ST-S03-05 | 黑盒 | 清零脚本覆盖新表 | department_admin 与 user_folder_perm 各有数据 | 执行 scripts/clear_department_grants.sql | 两表均清空（脚本已补清 user_folder_perm） |

## 三、验收门

- 全量 `pytest tests -q` 零失败。
- `openlogos verify` PASS：S01+S02+S03 定义用例全部有 JSONL 结果。
