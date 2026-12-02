# 实现任务

## [delta] 规格变更

- [x] 产出 delta 文件到 `deltas/test/core-S02-test-cases.md` — 新建 S02 历史契约回归测试规格（ADDED 整文件：9 个修复用例的 ID/前置/步骤/验收标准，覆盖岗位夹具 SQL 直插、FTP 建岗门契约、动态 policy_version）

## [code] 代码实现

- [x] 单切片：修复 9 个既有测试失败的契约漂移——test*recruitment/test_recruiting_workspace×2/test_recruitment_atlas/test_recruitment_statistics/test_workspace_scores 岗位夹具改 SQL 直插（uuid 唯一命名+finally 清理）并更名 test_ST_S02*_；test*job_import 直建断言改 409 FTP 门契约+SQL 直插继续草稿比对并更名 test_UT_S02*_；test*m7_integration 两用例 policy_version 动态化（断言与收紧 UPDATE 均读 search_state 当前版本）并更名 test_ST_S02*\*；logos.config.json verify.pre_run_command 升级全量 pytest tests -q；logos-project.yaml scenario_counter.next_id 推进。删后续自检：六维评分 6 分（7 文件相关、单一路径修复、9 用例）<8 非大任务，单切片即自闭环。（覆盖 UT-S02-01、ST-S02-01..08）
