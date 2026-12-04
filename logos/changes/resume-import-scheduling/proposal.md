# 变更提案：resume-import-scheduling

> module: core | created: 2026-12-04

## 变更原因
网页 FTP 导入曾等待 20 秒后触发全树同步，并与 FTP 批量简历争用解析进程。拆开队列，按时段使用 CPU，并校验 OCR 提速前后的字段证据。

## 最小实现论证

> S35/S09：本段**不进 canonical 必填章节**——缺段、未填、占位残留三者均不触发任何检查。
> 它是自律提示，作用在设计发生**之前**；事后的规模信号由 change-lint 的观测 warning 承担。

- 先检索既有机制：复用目录锁、原件持久化、解析版本发布、原文索引和评分对账。现有单队列与全树入口不能保证用户上传即时登记。
- 为什么不能更小：独立队列解决排队，路径级登记和持久化请求解决 FTP 导入的等待与中断恢复，两者都需要。
- 本提案主动砍掉的：沿用现有部署栈和评分规则。OCR 候选引擎只有金标验证后才用于业务主路径。

## 变更类型
接口级与部署调度变更（增加上传跟踪和独立后台资源）。

## 变更范围
- 影响的需求文档：导入、凌晨同步及 OCR 加速设计。
- 影响的功能规格：网页单份与批量上传状态、FTP 目录登记、OCR 证据、队列和时段配额。
- 影响的业务场景：招聘用户导入、文件服务器增量同步、解析完成后增量索引与评分。
- 影响的 API：保留 FTP 上传端点，增加按请求查询状态。
- 影响的 DB 表：新增 ftp_import_request，沿用原件及版本表。
- 影响的编排测试：上传后无需扫描全目录即可发布，按请求号幂等并校验权限。

## 部署影响
- 是否需要部署：是
- 部署原因：新增数据库表、队列和后台进程。
- 影响环境：隔离测试与 CentOS。
- 是否涉及数据迁移：是（增量创建状态表）。
- 是否需要回滚预案：是
- 是否需要 smoke：是

## UI/UX 变更声明

```yaml
ui_impact: true            # 本次是否触及界面（GUI 项目才有意义）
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
decisions: []
unresolved: []
defaults: []
```

## 变更概述
保留现有导入界面，将挂起状态通过持久化请求跟踪。合成文件验证各 OCR 路径，后台按用户与批量两套队列分配 CPU。
