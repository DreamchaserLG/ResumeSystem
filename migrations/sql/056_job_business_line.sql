-- 056_job_business_line.sql
-- 岗位 → 业务线映射，用于简历按部门归档（见 output/db_sample/部门归档方案-20261202.md）
--
-- == 为什么需要这层 ==
-- 源库 res_resume.moka_job_id 覆盖 99.5%（5245/5271），但 res_job_position /
-- res_moka_job_temp 都是空表，132 个岗位 UUID 在库内是黑盒。
-- 岗位名需要从 Moka 接口 jobInfo.title 补，或从 data/ 下 JD 汇总 md 手工录入。
-- 业务线（生物/法律/百货…）不是源库字段，只能由岗位名派生。

-- 1) 岗位目录：先落 job_id → 岗位名 → 平台
CREATE TABLE IF NOT EXISTS moka_job_directory (
    moka_job_id   text PRIMARY KEY,
    job_title     text NOT NULL CHECK (length(btrim(job_title)) BETWEEN 1 AND 120),
    mj_code       text,                       -- Moka 职位编号，如 MJ000090
    platform      text REFERENCES department(name),  -- 新百总部/商业平台/健康平台…
    resume_count  integer NOT NULL DEFAULT 0, -- 该岗位下简历数，便于判断优先级
    source        text NOT NULL DEFAULT 'manual'
                  CHECK (source IN ('manual','moka_api','inferred')),
    updated_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_moka_job_platform ON moka_job_directory(platform);

-- 2) 业务线映射：按岗位名关键词匹配
CREATE TABLE IF NOT EXISTS job_business_line_mapping (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    match_type    text NOT NULL CHECK (match_type IN ('mj_code','title_keyword','job_id')),
    match_value   text NOT NULL,
    business_line text NOT NULL,
    priority      int  NOT NULL DEFAULT 100,   -- 数字小的先匹配
    note          text,
    UNIQUE (match_type, match_value)
);

-- 3) 归档结果：每条简历落在哪个目录，可追溯
CREATE TABLE IF NOT EXISTS resume_archive_placement (
    resume_id      bigint PRIMARY KEY,
    moka_job_id    text,
    job_title      text,
    platform       text,
    business_line  text,
    archive_path   text NOT NULL,             -- storage/archive/<platform>/<bucket>/<sha>.pdf
    sha256         char(64),
    confidence     real NOT NULL DEFAULT 0 CHECK (confidence BETWEEN 0 AND 1),
    decided_by     text NOT NULL
                   CHECK (decided_by IN ('job_id','platform_fallback','content_hint','manual')),
    needs_review   boolean NOT NULL DEFAULT false,
    created_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_archive_review ON resume_archive_placement(needs_review)
    WHERE needs_review;

-- 4) 初始业务线规则（按真实数据归纳，可增补）
INSERT INTO job_business_line_mapping (match_type, match_value, business_line, priority, note) VALUES
    ('title_keyword', '招商',    '百货商业', 10, '商业平台'),
    ('title_keyword', '企划',    '百货商业', 10, '商业平台'),
    ('title_keyword', '商业运营','百货商业', 10, '商业平台'),
    ('title_keyword', '零售',    '百货商业', 10, '商业平台'),
    ('title_keyword', '药学',    '生物医药', 10, '健康/医疗平台'),
    ('title_keyword', '临床',    '生物医药', 10, '健康/医疗平台'),
    ('title_keyword', '医药代表','生物医药', 10, '健康/医疗平台'),
    ('title_keyword', '护理',    '生物医药', 10, '健康/医疗平台'),
    ('title_keyword', '法务',    '法律',    10, '总部职能，实测法学专业→新百总部 85.2%'),
    ('title_keyword', '律师',    '法律',    10, '总部职能'),
    ('title_keyword', '合规',    '法律',    10, '总部职能'),
    ('title_keyword', '财务',    '财务',    20, '总部职能'),
    ('title_keyword', '会计',    '财务',    20, '总部职能'),
    ('title_keyword', '审计',    '财务',    20, '总部职能'),
    ('title_keyword', '算法',    '信息技术', 20, '总部职能'),
    ('title_keyword', '软件',    '信息技术', 20, '总部职能'),
    ('title_keyword', '计算机',  '信息技术', 20, '总部职能'),
    ('title_keyword', 'CTO',     '信息技术', 20, '总部职能'),
    ('title_keyword', 'HR',      '人力资源', 30, '各平台都招，仅作标签'),
    ('title_keyword', '人力资源','人力资源', 30, '各平台都招，仅作标签'),
    ('title_keyword', '行政',    '行政',    30, '各平台都招，仅作标签')
ON CONFLICT (match_type, match_value) DO NOTHING;

-- 5) 安全基线：全部表启用 RLS（无策略 → 对 rs_app 全拒，与 ftp_catalog_folder 的
--    owner-only 模式一致；归档管道走 owner 通道，后续若需 HR 读再补策略）。
ALTER TABLE moka_job_directory ENABLE ROW LEVEL SECURITY;
ALTER TABLE job_business_line_mapping ENABLE ROW LEVEL SECURITY;
ALTER TABLE resume_archive_placement ENABLE ROW LEVEL SECURITY;
