# FTP 岗位目录与内网部署

## 目录与同步

Windows 文件服务器保管目录和简历。CentOS 定时读取目录和文件元数据，数据库记录目录、岗位和简历指纹。岗位管理读取数据库并提供手动同步。同步只下载相对上次成功同步新增和变更的简历。目录完整扫描及文件校验后再提交数据库变更。文件服务器删除源文件后，系统隐藏该来源创建的申请，保留申请历史。岗位目录消失时隐藏该来源创建的岗位，原有独立岗位保留。

- 根下可建分类目录，例如 `2026入职`。分类可继续嵌套。
- 页面创建岗位时选择已存在的部门，并写入 FTP 岗位标记。Windows 中的实况目录可有多层分类，已归属部门的子目录含简历或有效岗位标记时建立岗位。空分类目录也入库。数据库按 FTP 路径保存父路径、层级和分类，目录变化在后续同步中重新读取。
- 当一个新顶层目录中有简历岗位且整条分支尚未归属任何部门时，使用该目录原名建立独立部门。已有部门关系优先，新建部门不向任何账号新增部门授权。无法确定归属的文件在同步结果中计入 `unassigned`。
- 岗位详情、流程和状态保存在系统中。外部岗位目录与已有岗位同部门且名称唯一匹配时复用已有岗位。
- 目录列表遵守部门权限。超级管理员可管理根目录和执行全局同步，部门招聘人员可在所属部门的目录中创建。
- 支持 PDF、DOC、DOCX、PNG、JPEG、WEBP，每份不超过 20 MB。向 FTP 投递时先用临时文件名写完，再重命名为正式文件名。
- 同步使用专用根目录和标记文件，防止连错目录时影响系统数据。解析任务仍使用现有简历处理队列。

## 发布与验收

本地先验证目录权限、叶子约束、增删改、不变文件零下载和读取异常时的回滚。GitHub 只发布源码和配置样例。CentOS 拉取已验证的提交，保留现有数据库、存储和环境配置。首次部署使用 Docker Compose 启动数据库、Redis、API、后台任务和 Nginx，Nginx 绑定指定内网地址。FTP 根目录、目录标记和实际简历通过独立的受限配置迁入 Windows 文件服务器。

上线检查包括局域网访问、登录、空目录和岗位创建、FTP 到数据库的首轮同步、重复同步、修改和删除、定时任务状态。回滚时停 FTP 调度，恢复上一版本容器和对应备份。

## CentOS 安装

1. 把服务配置写入服务器上权限为 `0600` 的 `.env`。参考 `.env.example` 设置数据库、FTP、存储与 `FRONTEND_BIND`、`FRONTEND_PORT`。原件缓存目录由容器用户 1000 写入。SELinux 启用时给共享缓存目录设置容器访问标签。如服务端支持 FTPS，使用默认的证书校验。
2. 在 FTP 上准备专用根目录，并用 `python -m scripts.seed_ftp_catalog 已分类目录 部门映射.json` 迁入源文件。映射的值为目标数据库现有部门编号。缺少部门的文件保留在待归类目录。同名已迁文件按内容核对，避免覆盖。
3. 新数据库先运行 `docker compose -f docker-compose.yml -f docker-compose.ftp.yml up -d pg redis migrate`，确认迁移完成后运行 `docker compose -f docker-compose.yml -f docker-compose.ftp.yml run --rm --no-deps api python -m scripts.init_lan_admin` 初始化内网管理员并禁用仍使用初始密码的演示账号。
4. 运行 `docker compose -f docker-compose.yml -f docker-compose.ftp.yml up -d --build` 启动服务。Nginx 对外提供网页并代理 API。最后从另一台局域网设备验证网页与登录。

用户可在简历管理的单份或批量导入中选择关联到 FTP 的招聘中岗位。文件按所选岗位写入 Windows，随后由后台同步和解析。

## 全量原件核对与版本重解析

在 `/opt/resume-lan` 提交一次 FTP 全量核对。任务双读每份受支持的原件并校验 SHA-256。相同内容复用申请和已存原件，发现本地原件丢失或损坏时将正确的原件写到新位置并更新引用。原件在双读间变化时，保留已发布版本，等待下一次完整核对。命令返回后台任务编号。

```bash
docker exec -i resume_lan-ftp-worker-1 python - --verify-ftp < app/scripts/ftp_parse_batch.py
```

核对成功后，先用 `--enqueue 35` 做小批量重解析。队列优先处理旧失败件，再按申请顺序选择旧规则版本。通过小批量后用更大的批次提交剩余文件。已启用的规则版本及本轮已尝试的失败版本自动跳过。新解析完成并回放人工复核后才替换发布版本。

```bash
docker exec -i resume_lan-ftp-worker-1 python - --enqueue 35 < app/scripts/ftp_parse_batch.py
bash app/deploy/ftp-health-check.sh
```

修复批次失败原因后，可使用 `--enqueue 35 --retry-failed` 重试已失败的批次版本。该模式复用尚未发布的版本，并保留已有生效版本。

扫描页优先采用 200 DPI。页面位图尺寸超限或 OCR 内存不足时使用较低分辨率，证据记录实际 DPI。原件文件和 SHA-256 继续保留。

服务器可每两小时运行 `bash /opt/resume-lan/app/deploy/ftp-health-check.sh`。巡检日志包含 Git 版本、容器和 API 健康、待消费任务、FTP 文件数、失败类别及磁盘用量。巡检刷新 `monitor/ftp-tree.json`，其中记录 FTP 当前目录、父路径、层级和文件计数。数据库同步直接读取 FTP，目录 JSON 用于核对。
