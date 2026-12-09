# 变更提案：moka134-direct-sync

> module: core | created: 2026-12-09

## 变更原因
134 已有可信的工作、项目、教育和联系方式结构。每日补录直接发布 134 版本，原件按哈希同步，用户手动上传或 134 仅提供原件时使用现有解析。

## 最小实现论证

> S35/S09：本段**不进 canonical 必填章节**——缺段、未填、占位残留三者均不触发任何检查。
> 它是自律提示，作用在设计发生**之前**；事后的规模信号由 change-lint 的观测 warning 承担。

- 先检索既有机制：复用 FTP 校验、申请版本、历史状态、来源表、向量索引和评分守护进程。
- 为什么不能更小：增加结构化来源和同步检查点，保证结构化版本可重试，原件兜底有独立来源标识。
- 本提案主动砍掉的：保留历史原件及历史版本供回滚。由新活动版本取代旧 OCR 字段。

## 变更类型
设计级和部署级。

## 变更范围
- 影响的需求文档：现行 134 字段优先、申请历史和岗位检索。
- 影响的功能规格：现行 134 字段优先、申请历史和岗位检索。
- 影响的业务场景：现行 134 字段优先、申请历史和岗位检索。
- 影响的 API：继续使用简历详情与检索入口，展示 Moka 字段来源。
- 影响的 DB 表：来源映射、版本证据、工作经历与私有资料。
- 影响的编排测试：现行 134 字段优先、申请历史和岗位检索。

## 部署影响
- 是否需要部署：是
- 部署原因：CentOS 的 134 增量直迁和定时调度。
- 影响环境：隔离测试库及 CentOS。
- 是否涉及数据迁移：是
- 是否需要回滚预案：是
- 是否需要 smoke：是

## UI/UX 变更声明

```yaml
ui_impact: false            # 本次是否触及界面（GUI 项目才有意义）
design_system_mode: generated   # generated | fallback（fallback 时须填 design_system_fallback_reason）
design_system_fallback_reason: ""
pages: []                   # 每项 {id, prototype: core-NN-<slug>.html, description}
```

## 决策澄清

```yaml
schema: openlogos/clarification@1
mode: adaptive
status: ready
impacts:
  data:
    status: none
    reason: 待 change-writer 按仓库事实确认本次无数据高影响选择
  compatibility:
    status: none
    reason: 待 change-writer 按仓库事实确认本次无兼容高影响选择
  security_privacy:
    status: none
    reason: 待 change-writer 按仓库事实确认本次无安全隐私高影响选择
  public_release:
    status: none
    reason: 待 change-writer 按仓库事实确认本次无公开发布高影响选择
  external_commitment:
    status: none
    reason: 待 change-writer 按仓库事实确认本次无外部承诺高影响选择
decisions:
  - choice: 以 134 的结构化字段发布版本，历史版本退役
    reason: 用户确认直迁并保留招聘状态
  - choice: 09:00 起核对记录总数、待处理数和五分钟稳定窗口
    reason: 134 与 CentOS 同时触发，上游没有独立的完成标记
  - choice: 优先稳定身份编号，姓名加经验证的手机号只做补充匹配
    reason: 同名候选人和跨岗位投递须单独处理
unresolved: []
defaults: []
```

## 变更概述
源库连接只读。先核对当天批次记录总数、待处理数与最后更新时间。可用的历史卡单按原始 JSON 迁移，结果记账。09:00 开始等候，检查超时留待后续重试，经过核验的记录才进入发布。按源申请标识和规范字段哈希幂等更新。现有人工岗位归类优先。已有黑名单保留，历史同岗位淘汰继承，身份或岗位冲突生成待确认记录。

将 134 字段写入新的简历版本。工作、项目、教育、技能逐条保存，原始段落保留，附加字段按来源和权限发布。证据引用 JSON 路径。先验证 FTP 原件哈希，再切换活动版本。切片和评分连接到发布事件。

验收覆盖批次闸、同人状态、跨岗位、字段替换和重跑、FTP 失败、结构化证据和向量重算。回滚保留以前的活动版本和原件。
