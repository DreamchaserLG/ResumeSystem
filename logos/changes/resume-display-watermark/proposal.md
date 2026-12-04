# 变更提案：resume-display-watermark

> module: core | created: 2026-12-04

## 变更原因
简历筛选部门包含无可见岗位的部门。同版本列表响应会重新创建阅读器的预览 URL。部分 FTP PDF 的编号、企业抬头及平台说明进入预览和派生字段。部分原文含有姓名但没有被抽取，已存头像未获得当前预览策略授权。

## 最小实现论证

> S35/S09：本段**不进 canonical 必填章节**——缺段、未填、占位残留三者均不触发任何检查。
> 它是自律提示，作用在设计发生**之前**；事后的规模信号由 change-lint 的观测 warning 承担。

- 先检索既有机制：筛选复用岗位管理的岗位目录。阅读器按独立的简历 ID、版本、可用状态与跳页指令监听。复用 PDF 渲染和版本化发布。
- 为什么不能更小：只清字段会保留页面水印。只清页面会保留检索、结构化字段和证据中的水印。
- 本提案主动砍掉的：省去对 FTP 文件及本地原件的重写，避免破坏原件校验和已归档版本。

## 变更类型
代码级修复。沿用现行岗位、预览和原件接口与权限。

## 变更范围
- 影响的需求文档：无
- 影响的功能规格：既有简历筛选、阅读器和原件显示行为
- 影响的业务场景：简历管理、FTP 简历解析和历史简历重新发布
- 影响的 API：既有简历预览、下载、字段证据接口，路径和访问规则保持原样
- 影响的 DB 表：通过既有版本流程更新命中水印的派生数据，无表结构变化，增加头像预览策略默认项
- 影响的编排测试：部门目录、预览地址稳定性、PDF 原件和证据、权限及 SHA-256 核对

## 部署影响
- 是否需要部署：是
- 部署原因：前端、API 和解析任务需要更新。
- 影响环境：本地、CentOS 项目服务
- 是否涉及数据迁移：是，按现有流程分批重解析命中的历史版本
- 是否需要回滚预案：是
- 是否需要 smoke：是

## UI/UX 变更声明

```yaml
ui_impact: false            # 只修正选项来源和请求触发条件，沿用现有界面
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
    reason: FTP 和归档原件保持原始字节，历史字段沿用可回溯的版本发布流程
  compatibility:
    status: none
    reason: 复用已发布的接口契约及既有渲染视图
  security_privacy:
    status: none
    reason: 样本结果仅记录计数及必要形态，沿用权限和原件授权规则
  public_release:
    status: none
    reason: 本次修复针对内网项目
  external_commitment:
    status: none
    reason: 无外部承诺
decisions: []
unresolved: []
defaults: []
```

## 变更概述
从可见岗位生成部门选项，阅读器只在简历、解析版本和显式跳页变化时切换当前页。

以实际样本识别可独立移除的 PDF 绘制块，处理数字标记、斜排图层及平台抬头。新解析在抽字段前清除水印，历史预览和下载读取干净副本，已有版本按批完成修正。姓名以原文证据补齐，未识别时留空并可单独筛选，超级管理员可留痕补录。允许已获简历访问权限的招聘人员预览头像，向量和评分在人工验收前暂停重建。

工作经历按旧版证据的页码和块坐标定位导出水印，真实的一段任职经历保留公司原文。跨页复现的「工作经历」标题延续已开启的记录，新的公司或任职时间建立新记录。展示时归并明显续段，清除同一记录中的重复描述，并保留段落边界。
