# 实现任务

## [delta] 规格变更
- [x] 定义 134 直迁、身份匹配与招聘状态继承规则
- [x] 定义 20:00 批次完成条件与失败重试
- [x] 产出测试规格 `deltas/test/core-S04-test-cases.md`
- [x] 产出部署方案 `deltas/prd/3-technical-plan/3-deployment/core-04-moka-source-priority.md`

## [code] 代码实现

- [x] 实现代码变更及隔离验证

## [deploy] 部署
- [x] 执行 CentOS 结构迁移、应用发布和 20:00 定时器配置
- [ ] 使用管理员配置的 134 只读账户执行小批对照与历史数据补迁
