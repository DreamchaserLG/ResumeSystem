# 变更提案：moka-source-priority

> module: core | created: 2026-12-07

## 变更原因
CentOS 上仍有简历缺少姓名、头像或结构化经历。用户确认采用 134 源库已有字段，缺项由简历原件补齐。原件去水印、工作描述去重和跨页续段仍需验收。

## 最小实现论证

> S35/S09：本段**不进 canonical 必填章节**——缺段、未填、占位残留三者均不触发任何检查。
> 它是自律提示，作用在设计发生**之前**；事后的规模信号由 change-lint 的观测 warning 承担。

- 先检索既有机制：复用 FTP 目录版本、原件 SHA-256、来源导入登记、原件证据、人工校订回放及行级权限。此前的 Qoder 补全仅凭文件名编号找源记录，且源字段和原文字段缺少来源标记。
- 为什么不能更小：发布之前需要核对编号、文件路径和 SHA-256，再按字段合并。否则文件名相似、同一公司不同任期以及已有人工校订都可能被错误覆盖。
- 本提案主动砍掉的：省去全量原始 JSON、过期签名链接及新外部查询接口。采用支持现有字段的最小投影，通过已授权的只读连接获取。

## 变更类型
设计级变更。新增可信来源与原件按字段合并的发布规则，沿用现有角色权限。

## 变更范围
- 影响的需求文档：原件、字段准确性与简历人工验收。
- 影响的功能规格：姓名、教育、联系方式、任职、头像与字段来源。
- 影响的业务场景：FTP 同步、缺项补读、简历浏览与管理员校订。
- 影响的 API：沿用简历详情和列表，详情附字段来源，原件证据保持现有坐标结构。
- 影响的 DB 表：复用 `resume_source_import`、`resume_document`、`resume_version`，登记已校验的简历版本和字段来源。
- 影响的编排测试：一致原件的字段选用、冲突关联拦截、历史人工校订回放、来源字段权限、批量失败及恢复。

## 部署影响
- 是否需要部署：是
- 部署原因：CentOS 的结构化字段在版本发布阶段采用 134 来源，历史记录按批启用。
- 影响环境：本地测试、CentOS 项目环境。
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
    status: resolved
    reason: 用户确认采用 134 已有字段，计划先核验真实小样本，按简历版本保留历史
  compatibility:
    status: resolved
    reason: 管理员校订优先，沿用现有字段读取和预览权限
  security_privacy:
    status: resolved
    reason: 使用现有本机只读连接，CentOS 接收已验证的字段投影，报告仅保存汇总
  public_release:
    status: none
    reason: 内网项目
  external_commitment:
    status: none
    reason: 无外部承诺
decisions:
  - choice: 已核实的人工校订、134 可信字段、原件解析依次采用
    reason: 用户确认 134 有值时采用，缺项继续解析原件
  - choice: 以来源编号、已确认原件引用及 SHA-256 关联
    reason: 同一哈希或单独的文件名编号都可能对应多条源记录
unresolved: []
defaults: []
```

## 变更概述
以 FTP 条目中的来源编号定位 134 记录，对照源库文件引用和 CentOS 原件 SHA-256。候选关联有冲突或文件版本变更时，走原件解析并进入复核。发布时按已核实的人工校订、134 可用值、原件解析的顺序选择字段。来源字段登记源标识与采纳字段，只有从原件抽取的内容关联原文坐标。

姓名、经格式校验的联系方式、学校学历专业及任职标题可采用 134。经历按公司和日期对齐，保留同家公司不同任期。职责正文来自去水印原件，并按已有规则去重和拼接。已校验通过的 134 头像可生成私有头像资产，其余由原件检测补齐。常见匿名占位值视为缺失。

先处理真实小样本，报告关联率、源字段采用率、待补读量、头像可用性、源段和试切片水印量。生产批量发布沿用用户的小批验收顺序，向量库和评分沿用后续独立阶段。
