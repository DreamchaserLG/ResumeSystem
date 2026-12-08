# CentOS 部署与冒烟检查

正式发布目录为 `/opt/resume-lan/releases/v1.0.0-test-cleanup`。一键启动使用 `/opt/resume-lan/compose-current.json` 定位当前发布。发布切换沿用既有数据库、Redis、文件卷、Nginx 访问规则及 FTP 调度配置。

验收记录关注 API 健康、页面 `release.json`、解析与 FTP 队列，以及 Redis 排名缓存。通过后清理已解除引用的旧应用发布和标签，恢复所需的业务备份继续保留。以 Git 标签作为代码恢复点。 [交付记录](../06-发布与交付/v1.0.0-隔离测试清理与检索基线.md)
