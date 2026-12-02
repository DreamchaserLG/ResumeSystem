# 变更提案：fix-legacy-test-contracts

> module: core | created: 2026-12-02

## 变更原因

用户要求修复全量测试中剩余的 9 个既有失败。经逐一诊断（`pytest --tb=line`），全部为**测试侧契约漂移**——codex/ds 迭代改动了生产契约但未同步旧测试，生产代码行为正确（用户已确认"按当前代码版本进行，codex/ds 修改保证没有问题"），本提案只修测试，不动生产代码。三个根因：

1. **岗位创建新契约（6 个失败）**：FTP 启用时禁止直接建岗（`app/api/hr.py` write_job：`job_id is None and ftp_source.enabled()` → 409「请在岗位管理的子目录中创建岗位」），岗位须经岗位管理页子目录（FTP 目录同步）产生。旧测试仍以 `POST /hr/jobs` 直建岗位夹具 → 409 == 201/422。涉及：test_recruitment、test_recruiting_workspace×2、test_recruitment_atlas、test_recruitment_statistics、test_workspace_scores、test_job_import。
2. **policy_version 硬编码（test_m7_integration:99）**：断言 `X-Policy-Version == "1"`，共享持久库已随使用累积到 61 → '61' == '1'。
3. **策略收紧打错版本（test_m7_integration:216）**：monkeypatch 内 `UPDATE field_usage_policy SET allowed=false ... WHERE policy_version=1` 在 version=61 的库上更新 0 行 → 策略实际未收紧 → 预期 409 实得 200。

## 最小实现论证

> S35/S09：本段**不进 canonical 必填章节**——缺段、未填、占位残留三者均不触发任何检查。
> 它是自律提示，作用在设计发生**之前**；事后的规模信号由 change-lint 的观测 warning 承担。

- 先检索既有机制：① 仓库内已有的「SQL 直插岗位」测试模式（test_rls.py:46、test_board_selection.py:29、test_workspace_scores.py 均 `INSERT INTO job(title,department_id,status)`）——直接复用作为岗位夹具的标准造数通道，绕开 FTP 创建门但不绕开可见性逻辑；② tests/conftest.py 的 JSONL reporter（user-folder-permissions 交付）——已就位，固定 ID 命名即可入账；③ `search_state.policy_version` 单行表——动态读取当前版本的唯一事实源；④ test_m7 既有 monkeypatch 结构——保留，仅改 UPDATE 的 WHERE。不够用的点：旧测试无 ID 命名、无规格声明，verify 覆盖对账无法纳入它们。
- 为什么不能更小：只修 6 个岗位夹具而不动 M7，全量仍有 2 失败；只修断言不改测试命名为规范 ID，修复结果无法进入 `openlogos verify` 的规格↔结果对账（报告"修好了"却没有机器验收证据，违背本方法论初衷）；不 SQL 直插而走 FTP 目录创建流程造夹具，则每个测试都要先造 FTP 目录+同步任务，重且慢，且夹具目的只是"有一个岗位存在"。
- 本提案主动砍掉的：① 修改 hr.py 让 FTP 启用时仍可直接建岗——改变产品契约，超出"修测试"范围且与 FTP 目录治理方向相悖；② 重建隔离测试库（每用例独立 schema）——工程量大，属测试基建深化，另案；③ 给全部 123 个既有用例统一命名 ID——仅本次触及的 9 个用例入规格，其余保持现状（全量绿后 verify 的 defined 集即 S01+S02 全部有结果）。

## 变更类型

代码级（判断依据：不改需求/设计/API 契约/DB schema/产品行为；仅修正 7 个测试文件中的过期断言与夹具造数方式，并将其中 9 个用例纳入 OpenLogos 测试规格）

## 变更范围

- 影响的需求文档：无
- 影响的功能规格：无
- 影响的业务场景：无
- 影响的 API：无（不修改任何生产端点；测试改为适配既有契约）
- 影响的 DB 表：无
- 影响的编排测试：新建 `logos/resources/test/core-S02-test-cases.md`（ADDED 整文件），将 9 个修复用例以规范 ID 声明并纳入 verify 对账
- 影响的代码（无 delta，merge 后实施）：
  - `tests/test_recruitment.py`、`tests/test_recruiting_workspace.py`、`tests/test_recruitment_atlas.py`、`tests/test_recruitment_statistics.py`、`tests/test_workspace_scores.py`：岗位夹具由 `POST /hr/jobs` 改为 SQL 直插（唯一命名，finally 清理），对应用例更名 `test_ST_S02_*`
  - `tests/test_job_import.py`：直建岗位断言 422/201 → 409（FTP 门契约），后续流程改用 SQL 直插岗位继续验证草稿比对逻辑，用例更名 `test_UT_S02_*`
  - `tests/test_m7_integration.py`：`X-Policy-Version` 断言与策略收紧 UPDATE 改为动态读取 `search_state.policy_version`，两个用例更名 `test_ST_S02_*`
  - `logos/logos.config.json`：`verify.pre_run_command` 扩为全量 `.venv/bin/python -m pytest tests -q`（全量绿后验收口径升级）
  - `logos/logos-project.yaml`：`scenario_counter.next_id` 维护（AI 职责）

## 部署影响

- 是否需要部署：否
- 部署原因：纯测试资产与验收配置调整，不改变运行时行为；api 容器镜像不含本提案改动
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
    reason: 测试夹具 SQL 直插使用唯一命名（uuid tag）并在 finally 清理，不触碰生产数据；test_m7 收紧语句只在测试内自恢复
  compatibility:
    status: none
    reason: 不改生产代码与 API 契约；测试断言适配用户已确认的当前契约（FTP 建岗门、动态 policy_version）
  security_privacy:
    status: none
    reason: 不引入真实个人信息；夹具数据为演示样例
  public_release:
    status: none
    reason: 无任何发布行为
  external_commitment:
    status: none
    reason: 不改变对外接口或承诺
decisions:
  - id: C01
    category: acceptance
    source: user
    question: 剩余 9 个测试失败是否修复、修复方向
    answer: 需要修复（用户指示"需要修复"）；方向=测试适配当前契约，生产代码不动（沿用用户此前"按当前代码版本进行"的拍板）
    reason: 全量绿是全方位测试目标的一部分；codex/ds 契约变更已被用户确认有效
    impact: 9 个用例纳入 S02 规格、全量 pre_run_command 升级
    rejected: 修改 hr.py 允许 FTP 启用时直建岗位（改变产品契约）；重建隔离测试库（工程量大另案）
unresolved: []
defaults:
  - choice: 岗位夹具统一 SQL 直插而非走 FTP 目录创建流程
    reason: 夹具目的仅为"岗位存在"；FTP 流程造夹具需同步任务，重且慢；仓库内已有此模式（test_rls 等）
  - choice: 仅将本次触及的 9 个用例以规范 ID 纳入规格，其余 114 个既有用例保持无 ID 现状
    reason: 全量绿后 verify defined 集（S01+S02）全部有结果即 PASS；全量命名另案
  - choice: test_job_import 的直建日期校验断言改为 409（FTP 门在日期校验之前触发）
    reason: 该校验路径在 FTP 启用时对直建请求不可达，断言当前真实契约
```

## 变更概述

本提案将全量测试的 9 个既有失败修至全量绿，全部为测试侧修复，生产代码零改动：

1. **岗位夹具改造（6 个用例）**：test*recruitment / test_recruiting_workspace×2 / test_recruitment_atlas / test_recruitment_statistics / test_workspace_scores 中经 `POST /hr/jobs` 直建的岗位改为 `INSERT INTO job(title,department_id,status)` SQL 直插（uuid 唯一命名 + finally 清理），对应用例更名 `test_ST_S02*_`；test_job_import 的直建流程断言改为 FTP 门契约（409），草稿比对逻辑改用 SQL 直插岗位继续验证，更名 `test*UT_S02*_`。
2. **policy_version 动态化（2 个用例）**：test*m7_integration 的 `X-Policy-Version == "1"` 断言改为动态读取 `search_state.policy_version` 与响应比对；monkeypatch 内策略收紧 UPDATE 的 `WHERE policy_version=1` 改为当前版本号，更名 `test_ST_S02*\*`。
3. **验收口径升级**：新建 `logos/resources/test/core-S02-test-cases.md`（9 个用例的 ID/前置/步骤/验收标准）；`verify.pre_run_command` 升级为全量 `pytest tests -q`；`scenario_counter.next_id` 推进。

验收证据：全量 `pytest tests -q` 零失败 + `openlogos verify` PASS（S01 13 个 + S02 9 个 = 22 个定义用例全部有结果）。
