---
title: 知识库更新工作流程规范
purpose: 知识库 lint、迁移、处理、扫描和验证
version: 3.5.3
updated: 2026-12-17
authority: 专项规范
---

# 知识库更新工作流程规范

> 本项目真实知识库默认保留在本地：`assets/knowledge_base/`。原始知识文件位于
> `assets/knowledge_base/data/original/`。如需提交到 GitHub，只提交工具代码、流程文档和脱敏样例，
> 不提交真实业务知识内容。详细约定见 `docs/LOCAL_KNOWLEDGE_BASE_GUIDE.md`。

## 概述

本规范定义 test_erp 项目中知识库更新的标准流程。Agent 更新知识库时必须通过 `tools/kb_manager.py` 和 `KnowledgeRetriever` API，不直接读写原始业务 JSON。

## 核心原则

1. **隐私优先**: 导入前先 lint，避免写入密码、token、订单号、SKU、账号、环境地址等敏感内容。
2. **工具入口**: 新增、更新、扫描和验证都通过 `kb_manager.py` 完成。
3. **索引同步**: 更新后必须执行 `scan` 检查状态；需要全量重建时必须显式调用索引构建流程，不能把状态扫描当作重建。
4. **检索验证**: 交付前必须执行 `validate`，确认知识能被检索命中。

`lint` 会将普通上下文中的敏感词记录为 warning；只有高置信度的私钥、带凭据连接串、Bearer 凭据和真实密码赋值等结果才会进入 `blocked_findings` 并阻断导入。密码检测支持带业务前缀的键名，例如 `db_password`、`api_secret`；以 `_hash` 结尾的字段默认只告警，因为其值通常是哈希而非明文凭据。审核默认记录结果但不阻断流程；设置 `KB_AUDIT_ENABLED=1` 启用审核，设置 `KB_AUDIT_BLOCK_ON_FAIL=1` 时审核失败会使验证/迁移失败，迁移会执行回滚。

审核配置必须保持一致：当 `KB_AUDIT_BLOCK_ON_FAIL=1` 而 `KB_AUDIT_ENABLED` 未设置为 `1` 时，验证和迁移按失败处理，避免严格门禁被配置关闭绕过。迁移标题只能是知识库原始目录内的单层、合法文件名，不能使用路径分隔符、Windows 保留设备名或以空格/句点结尾。

## 新增知识流程

```bash
python tools/kb_manager.py lint --file path/to/source.json
python tools/kb_manager.py migrate --source path/to/source.json
python tools/kb_manager.py scan
python tools/kb_manager.py validate --title file_title --keyword keyword --expect-rule-id stable-rule-id --strict-rules
```

## 更新已有知识流程

```bash
python tools/kb_manager.py lint --file assets/knowledge_base/data/original/file_title.json
python tools/kb_manager.py process --file assets/knowledge_base/data/original/file_title.json
python tools/kb_manager.py scan
python tools/kb_manager.py validate --title file_title --keyword keyword
```

## 检索使用方式

Agent 访问知识库时必须使用 `KnowledgeRetriever`：

```python
from modules.trae_test.utils.knowledge_retriever import KnowledgeRetriever

r = KnowledgeRetriever()
result = r.retrieve("销售订单")

if not result:
    result = r.search_business_rules("销售订单")
```

### 注册表异常与维护权限

- `KnowledgeRetriever()` 默认只读。仅在已有实例且注册表可读时，缓存过期或临时读取故障恢复后可调用 `r.refresh_registry()` 重试一次。刷新只重读已有注册表，不能重建缺失的注册表。
- 注册表缺失、损坏或无法读取时，记录异常并核对路径和权限，保留现场。其他独立调查可以继续。注册表与索引不一致时先做只读核查。
- `split`、`index`、`process`、`process-all` 和向量同步在处理前通过 `KnowledgeRetriever.validate_registry()` 严格检查磁盘上的注册表。检查失败立即返回，禁止隐式修复。检查通过不保证后续写入具有事务性。
- 明确授权的 `migrate` 可在注册表缺失时执行首次注册。若已有注册表损坏，复制源文件前拒绝迁移。底层注册扫描与维护加载均严格检查已有文件记录、标签列表和反向引用，允许缩减文件数量的选项不能绕过损坏保护。
- 仅在获得单独授权后，允许通过 `KnowledgeRetriever(read_only=False)` 初始化缺失的注册表。损坏的注册表需另行诊断并按授权范围修复。维护后重新构造只读实例，复核注册表、索引一致性和目标规则检索结果。

## 目录结构

```text
assets/knowledge_base/
├── data/original/    # 原始知识文件
├── data/chunks/      # 大文件自动分块
├── index/global/     # 全局索引
├── index/inverted/   # 倒排索引
└── metadata/         # 文件注册表
```

## 命令参考

| 命令 | 用途 |
|------|------|
| `lint --file <path>` | 检查知识源格式和敏感内容 |
| `migrate --source <path>` | 将新知识源迁移到本地知识库 |
| `process --file <path>` | 处理已有知识文件，必要时分块并重建索引 |
| `scan` | 只读扫描知识库状态，报告待处理、缺失和不一致文件 |
| `health --json` | 只读检查注册表/全局索引一致性及处理状态，不修改知识或索引 |
| `dedupe --json` | 只读报告规范化标题、跨文件规则 ID、规则正文指纹重复及相似候选；不删除或合并知识 |
| `python tools/kb_health_check.py [--include-dedupe] [--write-report]` | 周期健康门禁；只读输出 JSON，退出码 0/1/2 分别表示健康/警告/阻断 |
| `validate --title <title> --keyword <keyword>` | 验证标题、索引和检索命中 |
| `list` | 列出知识库文件 |
| `verify --title <title>` | 验证文件完整性 |
| `process-all [--sync-vector] [--strict-rules]` | 批量处理待处理文件；批量结束后统一重建二级索引并刷新检索器，可选执行向量同步和严格规则校验 |

`dedupe` 的标题和正文重复判定仅忽略 Unicode 形式、大小写和空白差异；相似候选使用字符二元组 Jaccard 分数，只供人工复核，不能证明两条业务规则等价。所有清理、合并、停用或改写仍必须取得明确授权并保留审计记录。

`process-all` 只处理 `scan` 判定为待处理的文件；已处理文件会跳过，因此 `--sync-vector` 不会为已处理文件单独补建向量。需要仅补建向量时，应使用单文件 `process --sync-vector` 或另行设计专用命令。

`verify` 和 `file_splitter.py` 的完整性校验比较移除分割器元数据后的规范化 JSON 内容；JSON 缩进、字段顺序和末尾换行差异不会导致失败。结果中的 `hash_match` 表示内容哈希匹配，`byte_match` 仅用于诊断原始字节是否一致。

## 检查清单

更新前：

- [ ] 源文件已脱敏
- [ ] 已执行 `lint`
- [ ] 标题和关键词可用于后续验证
- [ ] 新增 JSON 的每条 `business_rules` 规则均具有唯一 `rule_id`、非空 `keywords` 和非空 `content`

更新后：

- [ ] 已执行 `migrate` 或 `process`
- [ ] 已执行 `scan`
- [ ] 已执行 `validate`
- [ ] 检索结果能命中新内容
- [ ] 使用每个声明的关键词和对应的 `--expect-rule-id` 验证目标规则

## 规则检索契约

`migrate` 会严格校验新增 JSON 的结构化规则：`business_rules` 必须为非空列表，且每条规则必须具有文档内唯一的非空 `rule_id`、至少一个非空 `keywords` 项和非空 `content`。这使导入后的规则可按稳定标识和业务词断言。

既有知识不会因普通 `process` 或普通 `validate` 被拒绝。维护旧 JSON 时，可显式使用 `--strict-rules` 先检查并补齐契约；新规则建议重复传入 `--keyword` 和 `--expect-rule-id` 完成检索验收。多个关键词都必须命中文件；期望规则 ID 必须出现在全部关键词检索结果的并集中。

## 生命周期字段与人工边界

`business_rules[]` 可以附加 `status`、`version`、`supersedes`、`owner`、`reviewed_at` 和 `change_reason`。`status` 仅允许 `draft`、`active`、`deprecated`、`superseded`；`superseded` 必须提供至少一个被替代的稳定 `rule_id`，且不得自引用。严格契约校验会阻断非法状态、缺失替代列表和自引用；非严格校验对历史文件保留兼容并给出警告。

`supersedes` 目标若在同一文件中可确定，校验会检查其存在；目标不在当前文件时不直接判错，而报告跨文件引用警告，必须由维护者确认目标是否真实存在。检索器不会自动变更状态，也不会因状态缺失删除旧规则：无 `status` 的旧规则标记为 `legacy`，显式未知值标记为 `unknown`。

`search_business_rules(keyword, include_history=False, include_draft=False)` 默认排除 `draft` 和 `superseded`，`deprecated` 仍可返回但排序靠后；显式 `include_history=True` 查看被替代历史，显式 `include_draft=True` 查看草稿。两个参数不会改变源文件或索引，扩展查询也不使用默认缓存结果，避免不同生命周期视图互相污染。

生命周期状态切换、替代关系确认、重复规则合并、删除和废弃均属于人工业务判断。健康检查、去重报告和契约验证只提供证据，不自动执行高风险清理。

### 需求候选的生命周期与审核清单

候选用 `lifecycle` 明确授权转换，字段为 `from`、`to` 和 `supersedes`。新增从空状态进入 `active`，普通更新保持 `active` 或 `deprecated` 原状态，默认保持 `active`。停用须明确从 `active` 转为 `deprecated`。本入口不执行替代关系变更，暂不支持写入 `draft` 或 `superseded`。更新或停用须核对目标匹配记录中的原状态与实际规则一致。写后核验须确认授权的目标状态及替代关系。旧审核缺少生命周期信息时须先追加修订并重新审核。

`review --pending --json` 同时返回正文、类型、适用条件、审核理由、生效范围和生命周期，供集中审核。候选及其条件、证据、理由、匹配信息须先脱敏。历史记录存在敏感值时保留原件并报告待确认，避免展示原值。

## 周期健康门禁

可由外部调度器周期执行：

```bash
python tools/kb_health_check.py --include-dedupe --write-report
```

门禁始终只读，不写入知识源、注册表或索引。退出码约定为：`0` 表示无发现；`1` 表示有待处理文件或重复/相似候选，需要人工复核；`2` 表示健康检查、索引一致性、去重读取或报告写入失败。启用 `--write-report` 时，报告写入 `.runtime/reports/knowledge_base/`，不会触碰 `workspace/` 和 `assets/knowledge_base/`。

本项目只提供门禁脚本，不自动创建 Windows Task Scheduler、Cron 或 Codex Automation。调度频率、执行账号、通知策略和报告保留期必须由项目负责人明确配置；调度器应根据退出码处理告警和阻断。

### 需求知识候选与巡检

`python tools/requirement_knowledge.py scan --iterations 2 --json` 检查本期和上期。`scan --all --limit 20 --json` 可使用返回的下一游标续查。`show --id 编号 --json` 恢复候选与证据水位。`record --id 编号 --input .runtime/reports/candidate.json` 记录脱敏候选，`review --pending --json` 生成审核清单。查询成功退出 0，部分异常或工作台待刷新退出 1，参数或主操作失败退出 2。

工作日检查变更，迭代末汇总，周度扫描历史。调度器可调用只读 scan 并使用 reminder 预览；成功交付后才调用 acknowledge 登记指纹。未送达和预览不登记。无变化静默。调度、通知渠道和正式入库分别取得授权，本项目不自动启用任务。正式写入须复用 kb_manager 维护流程并通过检索核验。写入回执不明时保留待核验，重试先核验，禁止重复写入。

可用 `check --iterations 2 --json` 预览待提醒事项。候选只读比对使用 `compare --id 编号 --candidate 候选ID --keyword 业务词 --json`，审核决定使用 `decide`，全量核对无新增后使用 `no-new`。通过 `--help` 查看必填参数。比对结果经人工核对后作为新修订记录。正式维护仅由单独授权的调用方使用 `MaintenanceAdapter` 和 `apply_authorized`，绑定授权范围、暂存文件摘要及目标版本。适配器使用现有维护命令并通过只读检索核验。更新时暂存文件必须保留其他规则和文档内容。

比对可加 `--save` 将脱敏结果登记到需求档案，供后续按编号恢复。默认比对保持只读。候选内容或关联证据变化后，已登记比对标记过期。审核通过显示已审核待入库，单独授权须绑定完整候选内容摘要、审核摘要、需求证据摘要及目标。写入前重新核对。已有知识覆盖使用 `decide --decision 已覆盖 --target 规则ID` 明确记录人工核对结果，不触发写入。

写入前检查失败可修正后重试。发起维护时先记录已发起写入。进程中断或结果未知时停止自动重写，须人工核实现场。成功回执持久化后进入待核验，重试只执行扫描和检索核验。检索确认目标内容及版本后才标记已沉淀。需求级全量核对水位通过 `no-new` 更新，候选关联证据单独计算。新增场景保留原候选结论并进入待整理。提醒指纹包含实际待办动作及问题类型。个人工作台迭代报告分别列出本期、往期、未来和归属待核实事项。
