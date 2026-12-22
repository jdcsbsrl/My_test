---
title: 知识库检索 API 指南
purpose: KnowledgeRetriever 的检索方式、结果生命周期和上下文边界
version: 3.4.2
updated: 2026-12-17
authority: 专项规范
---

# 知识库检索 API 指南

## 唯一访问入口

Agent 读取业务知识时必须使用 `modules/trae_test/utils/knowledge_retriever.py` 中的 `KnowledgeRetriever`。禁止直接读取原始 JSON、分块文件或底层索引文件。

```python
from modules.trae_test.utils.knowledge_retriever import KnowledgeRetriever

retriever = KnowledgeRetriever(read_only=True)
result = retriever.retrieve("销售订单退款状态")
```

文件清单和关键词统计应按需通过 `get_index()` 或 `list_available_files()` 获取；不要在 Agent 指令或脚本说明中维护具体业务文件名、文件大小或分块数。

## 检索方法

### `retrieve(keyword, mode="auto", *, include_history=False, include_draft=False)`

统一检索入口。返回结构随模式变化；当前支持：

| `mode` | 用途 |
|---|---|
| `auto` | 自动选择检索方式，默认模式 |
| `module` | 按模块检索 |
| `rules` | 检索业务规则 |
| `requirements` | 检索需求清单 |
| `semantic` | 显式执行语义检索 |
| `hybrid` | 显式执行倒排与语义混合检索 |

通常先用 `retrieve(keyword)`。没有结果时，可缩小或改写关键词，再使用 `search_business_rules()` 或 `search_requirements()`；不要把无结果转换为通用业务结论。

### 其他常用方法

```python
rules = retriever.search_business_rules("订单状态")
requirements = retriever.search_requirements(keyword="日志", module="销售订单")
index = retriever.get_index()
titles = retriever.list_available_files()
```

- `search_module(module_name)`：按模块检索知识。
- `search_business_rules(keyword, *, include_history=False, include_draft=False)`：按关键词检索规则。
- `search_requirements(keyword="", module="")`：检索需求清单。
- `get_index()` / `list_available_files()`：动态获取索引信息和可用文件名。
- `get_all_chunks(file_title, max_chunks=None)`：读取指定知识项的分块；只在需要较大范围内容时使用，并设置合理的 `max_chunks`。
- `get_chunk_by_id(file_title, chunk_index)`：读取指定分块。
- `load_aggregated_data(file_title)`：经 API 获取聚合内容；只在确需整体分析时使用。
- 注册表默认严格读取，校验文件记录、标签列表与反向引用。旧记录可省略可选字段。仅底层诊断允许显式关闭严格模式，异常时的空结果不能作为维护或验收依据。维护模式初始化失败须报告错误。
- `refresh_registry()`：只读模式只重读已有注册表，禁止隐式重建。

## 规则生命周期

规则结果可能包含 `lifecycle_status` 和 `status_source`：

- 有效状态包含 `active`、`deprecated`、`superseded`、`draft`、`legacy` 或 `unknown`。
- 默认检索排除 `superseded` 和 `draft`；`deprecated` 仍可能返回，但优先级较低。
- 没有 `status` 的历史规则标记为 `legacy`；未知显式状态标记为 `unknown`，不得静默当作 `active`。
- 需要查看被替代规则或草稿时，显式设置 `include_history=True` 或 `include_draft=True`。检索参数不会修改源规则状态。

规则的状态、版本、替代关系和业务含义由维护者确认。检索器只返回证据，不自动废弃、合并或修正业务规则。

## 上下文和异常处理

- 优先加载精准检索片段；只有用户要求全量分析且任务确有需要时，才获取较大的聚合内容。
- 检索无结果时，报告检索范围和未命中情况；继续检查其他已授权证据源，不编造业务规则。
- KnowledgeRetriever() 默认只读，缺少注册表时不会自动重建。仅在获得维护授权后使用 KnowledgeRetriever(read_only=False)。缺失或损坏时报告检索异常并继续其他调查，单独授权后才能修复。仅缓存过期或发生临时 `FileNotFoundError`/`OSError` 时，可先调用 `refresh_registry()` 再重试一次。不得为绕过检索错误而直接打开原始文件或索引文件。
- 知识库新增、更新、扫描、完整性验证和健康检查命令见 [KNOWLEDGE_BASE_UPDATE_WORKFLOW.md](KNOWLEDGE_BASE_UPDATE_WORKFLOW.md)。

## 非权威副本

禁止从 workspace/knowledge_base_backup_20260818/、workspace/默认模块接口知识.json 或其他历史副本检索、补齐索引或推断当前规则。仅通过 KnowledgeRetriever 获取当前知识。副本保留供历史追溯，不自动清理。

历史用例可用 r.search_historical_cases("销售订单", requirement_id="123") 按编号跨期精确检索。未指定编号时先查知识库，工作区按文件修改时间优先查近 30 天，近期未命中再查更早的文件。固定目录结果保留相对路径，便于区分同名文件。

### 需求候选比对

通过只读 KnowledgeRetriever 检索规则，保留文件、规则 ID、生命周期和版本。关键词命中仅用于排序与调查，条件、有效期及业务语义需核对。legacy、unknown 仅作线索。检索异常标记比对未完成，禁止据此判断无新增。

候选比对默认只读。使用需求知识工具的 `compare --save` 可将脱敏结果登记到需求档案，按需求编号恢复时展示。候选内容或关联证据变化后需要重新比对。关键词命中不会自动形成覆盖结论。
