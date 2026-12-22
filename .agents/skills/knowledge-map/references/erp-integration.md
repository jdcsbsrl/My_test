# ERP 接入

通过 `KnowledgeRetriever(read_only=True)` 获取知识，按需调用 `retrieve()`、
`search_business_rules()`、`search_module()`、`search_page_info()` 或
`search_cross_module_flows()`。遵循 `docs/KNOWLEDGE_BASE_RETRIEVER.md`，
禁止直接读取知识库原始 JSON、分块或索引文件。导航归属以正式检索契约为准。

需求编号按项目需求恢复流程获取档案。区分需求原文、用户补充、实现观察、
执行证据及推断。沿来源、触发、过滤转换、归属、展示操作、导出下游、历史追溯调查。
已有需求 Skill 的计划、审核及归档职责保持不变。

知识候选和正式入库遵循现有 `tools/requirement_knowledge.py` 及维护规范，
分别取得所需授权。地图分析不触发入库、索引修复、真实测试或外部写入。
