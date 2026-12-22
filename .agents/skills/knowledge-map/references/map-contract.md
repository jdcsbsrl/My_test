# 共享数据契约 v1

本文件由两个 Skill 共用。ID 在同一地图内唯一，使用稳定的业务标识。
示例见项目 `fixtures/knowledge_map/`。校验器位于本 Skill 的
`scripts/validate_map.py`，通过 `--map`、可选 `--impact` 和 `--view` 传入 JSON。

## MapDocument

必需字段为 `schema_version`（`1.0`）、`map_id`、`scope`、`nodes`、
`assertions`、`evidence`、`conflicts`、`open_questions`。
`scope` 包含 `topic`，可附模块和需求号。节点含 `id`、`type`、`name`。
断言含 `id`、`subject`、`relation`、`object`（节点 ID）、`claim`、
`conditions`（对象）、`status`、`evidence_ids`。状态为 `confirmed`、
`candidate`、`unknown`、`conflicting`。推断附 `derivation`，关键缺口附
`verification_action`。生命周期、有效期可按来源另附，未知保持未知。
复杂规则以规则节点表达，条件保留组合语义，不拆成无条件关系。

证据含 `id`、`type`、`source_ref`、`summary`，可附 `environment`、版本、
有效时间。类型为 `requirement`、`user_confirmation`、`knowledge_base`、
`implementation`、`test_execution`。冲突项含 `assertion_ids` 和 `reason`，
问题项含 `question` 和 `verification_action`。证据引用只保留必要的脱敏摘要。
可选 `test_results` 记录 `assertion_id`、`environment`（test 或 uat）、
`result`（pass、fail、partial、not_run）及 `evidence_id`。执行结果须关联同环境的
`test_execution` 证据，未执行时证据可为空。
用户确认通过使用 `user_confirmation` 证据并关联断言，环境未知时不填入
`test_results`。历史执行记录保留原环境和结果。

## ImpactReport

含 `analysis_id`、`source_map_id`、`change`（`target`、`type`、`description`）
及 `impacts`。每项含 `target`、`status`、`path`（断言 ID 数组）、
`reason`、`conditions`、`evidence_ids`。状态为 `confirmed_impact`、
`candidate_impact`、`blocked_by_unknown`、`conflicting`、`not_impact`、
`unknown`。确认影响和排除影响都须有对应依据。路径可以为空，表示未发现路径
或由直接需求证据支持的影响，须在原因中说明。缺口附 `verification_action`。

## ViewSpec

含 `source_map_id`、`view_type`、`focus_nodes`、`show_evidence`。
影响视图另需 `source_analysis_id`。类型为 `relationships`、`impact_map`、
`decision_table`、`test_matrix`。可附 `depth`、`filters`、`title`。
规则表和测试矩阵仅使用已有条件与证据；缺少对应数据时显示未知或未执行。
视图筛选应报告隐藏的待确认项数量。渲染项保留来源 ID。
