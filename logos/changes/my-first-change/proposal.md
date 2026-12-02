# 变更提案：my-first-change

> module: core | created: 2026-11-26

## 变更原因

用户要求对项目进行全方位黑白盒测试。存量接入 OpenLogos 后，验收闭环（`openlogos verify`）当前完全无法工作，三个病灶均可复现：

1. **测试命令在本机不可用**：裸 `pytest` 解析到 uv 全局 Python（无项目依赖），收集阶段即失败——`ModuleNotFoundError: No module named 'app'`，24 个收集错误、0 个用例被收集；必须用 `.venv/bin/python -m pytest`（98 个用例可正常收集）。当前 `logos/logos.config.json` 的 `verify.pre_run_command: "pytest"` 因此不可执行。
2. **测试结果账本缺失**：25 个测试文件、98 个用例均无 OpenLogos ID（`UT-SXX-XX` / `ST-SXX-XX`），也没有 reporter 向 `logos/resources/verify/test-results.jsonl` 写结果，verify 的「规格声明 ↔ 执行结果」双向对账无输入。
3. **覆盖缺口未盘点**：API 面 14 个路由模块、core 28 个模块、parsing 12 个模块，黑盒/白盒覆盖现状无系统映射，无法回答"哪些端点/模块零覆盖"。

## 最小实现论证

> S35/S09：本段**不进 canonical 必填章节**——缺段、未填、占位残留三者均不触发任何检查。
> 它是自律提示，作用在设计发生**之前**；事后的规模信号由 change-lint 的观测 warning 承担。

- 先检索既有机制：① 25 个既有测试文件（98 用例：httpx/TestClient 黑盒接口测试 + 纯函数白盒单测）——**全部复用不重写**，仅做 ID 迁移与缺口补充；② `tests/conftest.py`（DSN 环境变量、`sign_in` 登录冲突接管 fixture）——保留并扩展 reporter 钩子；③ `pytest.ini`（`slow` marker 隔离 OCR 慢测）——保留现有约定；④ `Makefile` 的 `make test`——保留为人工入口。以上机制不够用的点：均不产出 OpenLogos ID 与 JSONL 结果账本，也无法回答覆盖缺口在哪里。
- 为什么不能更小：只整合既有测试（最小整合口径）已在 C01 澄清中被用户否决——用户明确要求"全方位"；只补新测试不接 reporter，verify 的 ID 覆盖硬门（规格声明用例必须有执行结果）依然无法通过，验收闭环建不起来；不修复 `pre_run_command`，verify 连测试都跑不起来。
- 本提案主动砍掉的：① 场景时序文档基线——baseline-on-touch 闭包规范已于 0.15.0 废止，verify 只对账测试规格↔结果，逆向全库场景属 brownfield-adopter 可选加速器，不阻塞测试工程；② 前端 E2E——verify 管线仅支持 pytest，前端无测试基建，另立提案；③ 覆盖率百分比门槛——用户 C01 拍板不设，缺口以端点/模块为单位盘点补齐。

## 变更类型

代码级（判断依据：不改变需求、功能规格、API 契约、DB schema 与任何产品行为；新增物为测试规格文档与测试代码，外加测试运行配置修复）

## 变更范围

- 影响的需求文档：无
- 影响的功能规格：无
- 影响的业务场景：无（不改变任何用户可观察行为；各场景 GIVEN/WHEN/THEN 语境内嵌于测试规格）
- 影响的 API：无（不新增/修改端点；黑盒用例仅调用既有 `/api/v1/*` 端点）
- 影响的 DB 表：无（测试夹具使用本地 5434 演示库，无迁移）
- 影响的编排测试：新建测试规格 10 份（`deltas/test/core-S01-test-cases.md` … `core-S10-test-cases.md`），按功能域声明 UT/ST 用例 ID；API 编排断言以各域 ST 场景用例承载
- 影响的代码（无 delta，merge 后实施）：tests/ 既有用例 ID 迁移、tests/conftest.py 增加 OpenLogos reporter 钩子、新增缺口用例、`logos/logos.config.json` 的 `verify.pre_run_command` 修复为 `.venv/bin/python -m pytest tests -q`

## 部署影响

- 是否需要部署：否
- 部署原因：纯测试资产与测试运行配置，不改变运行时行为，无需发布
- 影响环境：无
- 是否涉及数据迁移：否
- 是否需要回滚预案：否
- 是否需要 smoke：否

## UI/UX 变更声明

```yaml
ui_impact: false # 本次是否触及界面（GUI 项目才有意义）
design_system_mode: generated # generated | fallback（fallback 时须填 design_system_fallback_reason）
design_system_fallback_reason: ""
pages: [] # 每项 {id, prototype: core-NN-<slug>.html, description}
```

## 决策澄清

```yaml
schema: openlogos/clarification@1
mode: adaptive
status: complete
impacts:
  data:
    status: none
    reason: 测试夹具仅指向本地演示库（tests/conftest.py 设 DATABASE_URL=localhost:5434），不触生产数据、不新增迁移
  compatibility:
    status: none
    reason: 不修改 API 契约、DB schema、依赖版本；仅新增测试规格、测试代码与 conftest 钩子
  security_privacy:
    status: none
    reason: 沿用既有 RLS/脱敏用例；不引入真实个人信息，样例数据取自仓库既有测试资产
  public_release:
    status: none
    reason: 无任何发布行为（无 npm publish / git tag / Release）
  external_commitment:
    status: none
    reason: 不改变对外接口、文档或承诺
decisions:
  - id: C01
    category: acceptance
    source: user
    question: 「全方位黑白盒测试」的验收证据用什么口径？
    answer: 全量绿+补缺口——98 个既有用例全部迁移至 OpenLogos ID 并接入 reporter，按 API 面与核心模块盘点补齐缺口用例，pytest 全绿 + openlogos verify PASS，不设覆盖率百分比门槛
    reason: verify 的 ID 覆盖硬门已保证规格↔结果双向对账，无需额外覆盖率门槛
    impact: 不引入 pytest-cov；缺口盘点以 API 路由面与 core/parsing 模块为单位
    rejected: 加覆盖率≥80% 门槛（引入并维护 pytest-cov，成本高）；最小整合口径（不满足用户明确的"全方位"）
unresolved: []
defaults:
  - choice: 前端 E2E 不纳入本提案，另立提案
    reason: verify 管线仅支持 pytest（logos.config.json），前端无测试基建；属可逆范围裁剪
```

## 变更概述

本提案分三条工作流把测试体系接入 OpenLogos 验收闭环：

1. **测试规格基线**：按 10 个功能域（S01 认证与会话管理、S02 简历上传与解析、S03 简历结构化与人才档案、S04 岗位管理与导入、S05 人才检索与匹配评分、S06 招聘工作台与跟进、S07 AI 分析与对话、S08 统计报表、S09 系统管理与数据权限、S10 端到端工作流与系统集成）新建测试规格，声明每个 UT/ST 用例的 ID、前置、步骤与验收标准；黑白盒维度逐用例标注（黑盒 = HTTP 契约行为，白盒 = 模块内部逻辑）。
2. **reporter 与 ID 迁移**：`tests/conftest.py` 按 `logos/spec/test-results.md` 的 pytest 模板加 `pytest_runtest_makereport` 钩子（写 `logos/resources/verify/test-results.jsonl`）；98 个既有用例按域迁移为规范 ID 命名（`test_UT_S01_01_*`）。
3. **缺口补齐与 verify 修复**：按 API 路由面与 core/parsing 模块盘点零覆盖项，新增黑盒/白盒用例并同步进规格；`verify.pre_run_command` 修复为 `.venv/bin/python -m pytest tests -q`。

验收证据（C01，用户拍板）：pytest 全绿 + `openlogos verify` PASS（全量 ID 覆盖、零失败）；不设覆盖率百分比门槛。
