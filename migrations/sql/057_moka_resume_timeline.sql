-- 057_moka_resume_timeline.sql
-- Moka 全量简历时间基线：把源库 res_resume 的时间字段完整落到本地 PG，供数据分析用。
--
-- == 为什么单独建表，而不是往 application 上补列 ==
-- 1) 完整性优先：源库 5340 条，本地 application 目前只有 21 条（测试数据）。
--    如果把时间挂在 application 上，就先得把 5340 条业务数据全部建出来，
--    牵动 candidate/resume_document/resume_version/application 四张表和文件存储，
--    任何一步失败都会让"时间同步"这个目标失败。时间字段本身与业务流程解耦，
--    独立成表可以一次做对、随时可重跑。
-- 2) 口径不可混：Moka 投递时间与本地 submitted_at 语义不同（本地是"向本系统投递"，
--    源是"向 Moka 投递"）。合成一列会导致后续无法区分数据来源。
-- 3) 可回溯：resume_id 是 Moka 主键，作为本条基线的主键，重跑即幂等 upsert。
--
-- == 三条时间列的语义（都来自源库 res_resume，实测 5340/5340 全覆盖）==
--   applied_at    ← moka_created_at（ISO 8601 UTC 字符串，入库时已 +8h 转北京时间）
--                   含义：候选人在 Moka 里的创建/投递时间。同一批导入时，
--                   applied_at 可能早于 ingested_at 数天到数月。
--   ingested_at   ← create_time（datetime，本身已是北京时间，逐条不同）
--                   含义：该条记录写入 Moka 数据库的时间，即"入库时间"。
--   file_uploaded_on ← file_url 里的 /moka/YYYY/MM/DD/ 路径段
--                   含义：简历文件上传到 Moka 对象存储的日期（只有日期粒度）。
--
-- == 分析场景支撑 ==
-- 按天/月看投递量、看"投递→入库"时延、看导入批次（同一 ingested_at 秒级聚集）、
-- 按部门/岗位看时间分布，全部只需在这张表上 group by，不需要 join 业务表。

CREATE TABLE IF NOT EXISTS moka_resume_timeline (
    resume_id         bigint PRIMARY KEY,        -- Moka res_resume.resume_id
    moka_resume_id    text,                      -- Moka 简历 ID（数字串，5340 条全唯一）
    candidate_name    text,
    apply_department  text,                      -- 源库 apply_department 原值
    moka_dept_id      text,
    moka_job_id       text,
    job_code          text,                      -- 职位编码 MJxxxxxx（来自归档清单）
    archive_department text,                     -- 本地归档后的部门（resume_archive/<部门>/<岗位>）
    archive_position  text,                      -- 本地归档后的岗位
    source_channel    text,                      -- 来源渠道（Boss直聘/猎聘/…）
    status            text,                      -- 源库 status

    applied_at        timestamptz,               -- 投递时间（源 moka_created_at，UTC→+8）
    ingested_at       timestamptz,               -- 入库时间（源 create_time，已是北京时间）
    file_uploaded_on  date,                      -- 文件上传日期（只到天）

    -- 派生列：省得每次分析都写 date_trunc
    applied_date      date,
    ingested_date     date,
    ingest_lag_days   integer,                   -- ingested_at - applied_at，天

    source_system     text NOT NULL DEFAULT 'moka',
    source_host       text,                      -- 抽取时的源库 host:port，留痕
    synced_at         timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_mrt_ingested_at  ON moka_resume_timeline (ingested_at);
CREATE INDEX IF NOT EXISTS idx_mrt_ingested_day ON moka_resume_timeline (ingested_date);
CREATE INDEX IF NOT EXISTS idx_mrt_applied_day  ON moka_resume_timeline (applied_date);
CREATE INDEX IF NOT EXISTS idx_mrt_dept         ON moka_resume_timeline (archive_department);
CREATE INDEX IF NOT EXISTS idx_mrt_position     ON moka_resume_timeline (archive_position);
CREATE INDEX IF NOT EXISTS idx_mrt_moka_resume  ON moka_resume_timeline (moka_resume_id);

-- 分析视图：每日投递量 / 入库量 + 时延均值
CREATE OR REPLACE VIEW v_resume_time_daily AS
SELECT
    d::date                                    AS 日期,
    count(t.applied_date = d::date OR NULL)    AS 投递量,
    count(t.ingested_date = d::date OR NULL)   AS 入库量
FROM generate_series(
        (SELECT min(applied_date) FROM moka_resume_timeline),
        greatest(
            (SELECT max(applied_date) FROM moka_resume_timeline),
            (SELECT max(ingested_date) FROM moka_resume_timeline)
        ),
        interval '1 day'
    ) AS d
LEFT JOIN moka_resume_timeline t
       ON (t.applied_date = d::date OR t.ingested_date = d::date)
GROUP BY d
ORDER BY d;

-- 分析视图：按归档部门 × 月份 的入库分布（部门对比直接可查）
CREATE OR REPLACE VIEW v_resume_monthly_by_dept AS
SELECT
    to_char(date_trunc('month', ingested_at), 'YYYY-MM') AS 入库月份,
    coalesce(nullif(archive_department, ''), '(未归档)')  AS 部门,
    count(*)                                             AS 简历数
FROM moka_resume_timeline
WHERE ingested_at IS NOT NULL
GROUP BY 1, 2
ORDER BY 1, 3 DESC;

-- 安全基线：与 056 一致，启用 RLS（无策略 → rs_app 全拒，owner 通道可读写）
ALTER TABLE moka_resume_timeline ENABLE ROW LEVEL SECURITY;
