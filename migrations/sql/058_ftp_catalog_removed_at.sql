-- 058_ftp_catalog_removed_at.sql
-- 网站删除简历 → FTP 反向删除的墓碑（tombstone）标记。
--
-- == 为什么需要这一列 ==
-- HR 在网站"清理申请"时 purge_application 会硬删 application/candidate/document，
-- 但 FTP 上的源文件还在。此前 30 分钟后的周期同步会重新扫到该文件，
-- sha256 去重查询只看未删除的 application（已删），于是重新建档、重新解析——
-- 刚删掉的简历又回来了（实测报告 §1.3 的闭环缺陷）。
--
-- == 语义 ==
--   removed_at IS NOT NULL：该文件已被 HR 从网站删除，等待从 FTP 物理删除。
--   同步遇到这类行一律跳过（不重建 application），并在同步末尾尝试补删；
--   worker.delete_ftp_catalog_file 删除成功后清除标记并置 present=false。
--   删除任务重试期间文件仍在 FTP，但因为有墓碑而不会复活。
ALTER TABLE ftp_catalog_file ADD COLUMN IF NOT EXISTS removed_at timestamptz;

-- 同步兜底与删除任务都要按墓碑筛选
CREATE INDEX IF NOT EXISTS ftp_catalog_file_removed_idx
    ON ftp_catalog_file(removed_at) WHERE removed_at IS NOT NULL;
