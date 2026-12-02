# 实现任务

## [delta] 规格变更
- [ ] 产出 delta 文件到 `deltas/test/core-S01-test-cases.md` — 新建 S01 认证与会话管理测试规格（ADDED 整文件：test_auth.py / test_managed_accounts.py 用例 ID 映射 + 缺口用例声明）
- [ ] 产出 delta 文件到 `deltas/test/core-S02-test-cases.md` — 新建 S02 简历上传与解析测试规格（test_parsing.py / test_resume_preview_masks.py）
- [ ] 产出 delta 文件到 `deltas/test/core-S03-test-cases.md` — 新建 S03 简历结构化与人才档案测试规格（test_extraction_names.py / test_resume_cards.py / test_profile.py）
- [ ] 产出 delta 文件到 `deltas/test/core-S04-test-cases.md` — 新建 S04 岗位管理与导入测试规格（test_job_import.py）
- [ ] 产出 delta 文件到 `deltas/test/core-S05-test-cases.md` — 新建 S05 人才检索与匹配评分测试规格（test_ability_search.py / test_semantic_search.py / test_vector_retrieval.py / test_workspace_scores.py）
- [ ] 产出 delta 文件到 `deltas/test/core-S06-test-cases.md` — 新建 S06 招聘工作台与跟进测试规格（test_recruiting_workspace.py / test_recruitment.py / test_recruitment_atlas.py）
- [ ] 产出 delta 文件到 `deltas/test/core-S07-test-cases.md` — 新建 S07 AI 分析与对话测试规格（test_analysis_contract.py / test_answer_guard.py / test_conv_memory.py / test_reasoning_zh.py）
- [ ] 产出 delta 文件到 `deltas/test/core-S08-test-cases.md` — 新建 S08 统计报表测试规格（test_recruitment_statistics.py）
- [ ] 产出 delta 文件到 `deltas/test/core-S09-test-cases.md` — 新建 S09 系统管理与数据权限测试规格（test_rls.py / test_migrations.py）
- [ ] 产出 delta 文件到 `deltas/test/core-S10-test-cases.md` — 新建 S10 端到端工作流与系统集成测试规格（test_v1_workflow.py / test_m7_integration.py）

## [code] 代码实现
（本段在 plan 段留空：本提案需要代码实现——既有用例 ID 迁移、conftest.py reporter 钩子、缺口用例、verify.pre_run_command 修复——但 `[code]` 切片由 merge 后的 `slice-planner` 基于已合并规格和真实 UT/ST ID 统一规划。此处仅保留 `## [code]` 标题，勿提前填写切片项。）
