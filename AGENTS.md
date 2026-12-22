# Test ERP Agent Workspace Index

HarnessEngineer · 项目执行规则

## 1. 先确认边界
只读确认项目根目录并读取本文件，记录 Git 状态。此前不得修改、删除、移动、测试、提交或推送。按第 3 节选择所有相关路线，先读对应规范。任何文件或运行产物操作先读 [产物规范](docs/PROJECT_ARTIFACT_PLACEMENT.md)。
系统与平台等上级要求优先，其次是用户当前明确指令、本文件、专项规范、实现与默认行为。冲突时先说明影响，仅暂停受阻部分。

## 2. 判断动作是否获准

1. **环境红线**：常规自动化测试仅允许在 UAT/内网测试环境执行（项目配置标识：`test`、`uat`）。生产环境默认禁止测试；只有用户在当前任务中明确要求时，才可按其指定范围处理。现有正式回归入口不支持 `prod`，完整边界见 [PROJECT_RULES.md](docs/PROJECT_RULES.md)。
2. **授权红线**：每次测试执行需用户明确批准。用户已长期授权本项目本地单元测试、静态审核及离线浏览器交互验证，限本地模拟数据，不重复询问。该授权不含真实 ERP、TAPD、外部服务、共享数据读写或用户浏览器会话；`--execute` 只是命令执行开关，不替代用户授权。未经用户明确授权，不得擅自提交、推送、删除或覆盖用户已有改动。
3. **数据红线**：必须通过 `KnowledgeRetriever` API 访问知识库，禁止直接按文件路径读取原始JSON。
4. **目录红线**：临时缓存、日志、报告、下载文件和脚本进入 `.runtime/`；有数字需求编号的交付物进入 workspace/需求/迭代起始年/YYYYMMDD-YYYYMMDD/编号_名称/，跨年复用。无编号任务和旧档案兼容 workspace/YYYYMMDD/。
5. **历史红线**：workspace 下的历史测试用例和交付记录永久保留，任何自动清理工具不得触碰。
6. **审核红线**：所有任务交付前必须经过适用的测试、结构审核和 AuditAgent 审核。
7. **保护红线**：执行前后必须核对 Git 状态，不得覆盖、回滚或删除用户未提交的改动。
- 只读定位可继续。测试前核对本次授权、目标环境、角色和数据范围。缺授权时列明拟执行项，继续静态核查。不得自行提交、推送、删除、恢复或重置。
- 需求原文、用户补充、实现观察和待确认项分开记录。保留原编号及缺号。业务预期不明先确认。开发完成、结构审核通过、UAT 验收通过分别记录。缺数据标记未验证。
- 知识库巡检只写规定报告。修复或重建索引需要单独授权。导航归属以检索 API 返回的路由契约为准。

### 需求生命周期

- 黑盒测试为主。收到新需求、补充、修复、部署、继续或复测指令，先用 `python tools/plan_to_html.py --resume 需求ID` 恢复档案，再按 [需求技能](.agents/skills/erp-requirement-test-plan/SKILL.md) 主动增量维护，不等用户提醒重写。仅进度变化追加阶段记录，不重复生成全套文件。无变化不写。
- 用户另行长期授权新需求调查时在 test 使用项目既有获准角色，只读查看相关旧页面、字段和必要样本。先核实环境，最小采集并脱敏。仅限业务调查，不扩展到 UAT、生产、其他角色、写入、触发业务或真实测试执行。开发完成不代表部署。
- test 完整测试 → 确认通过 → UAT 部署后精简复测 → 给出发布建议。两个环境的样本、结论独立。仅凭进度通知不得启动真实测试或发布。已授权的当前测试请求按范围执行。

- 先评审再设计。按 [需求技能](.agents/skills/erp-requirement-test-plan/SKILL.md) 区分影响判定、设计风险和自行验证。跨需求进度使用 [个人测试工作台](tools/test_portfolio.py)，复用前核实环境、样本、权限及有效期。发布前对照最新规则、缺陷回归和 UAT 记录，缺证据不推定通过。

### 自动化测试强制规则

- 主动探索。明确要求在 test/uat 执行 UI 自动化即授权本次指定范围的只读验证。先复用框架、回归和页面对象，缺实现时在授权范围内采集 ERP 页面、补充脚本。额外权限主动申请，只暂停受影响项。首次无样本、缺脚本或单一接口受限不能直接判阻断。
- 按风险选择快速验证、标准验证、深度验证或专项排查，仅升级受影响项。关键风险或有价值的新线索继续排查。按软时间预算复评，低收益探索可收束，记录已查路径、证据缺口与影响，不得据此判通过或阻断。继续其他独立项。
- 测试交付质量。逐项对照原需求及证据。缺陷给复现步骤、实际结果、预期结果及依据，数据不足给具体补充步骤、字段和数量。按需交付，简单任务可直接聊天汇报，说明结论、遗留风险和必要待办。仅交付完整结构化验收明细时按 [专项流程](docs/AUTO_TEST_WORKFLOW.md) 执行 `--check-delivery`，审核通过不代表业务通过。

## 3. 任务路由

| 任务类型 | 必读专项规范 | 代码/工具入口 | 验证入口 |
|---|---|---|---|
| 需求分析与测试计划 | [erp-requirement-test-plan](.agents/skills/erp-requirement-test-plan/SKILL.md)、[TRAE_TEST_WORKFLOW.md](docs/TRAE_TEST_WORKFLOW.md)、[KNOWLEDGE_BASE_RETRIEVER.md](docs/KNOWLEDGE_BASE_RETRIEVER.md)、[PROJECT_ARTIFACT_PLACEMENT.md](docs/PROJECT_ARTIFACT_PLACEMENT.md) | `KnowledgeRetriever`、`AuditAgent.audit_test_plan()` | 测试计划审核与用户审阅 |
| 测试用例生成 | [TRAE_TEST_WORKFLOW.md](docs/TRAE_TEST_WORKFLOW.md) | `case_generation_service.py`、`case_generator_cli.py` | 测试用例测试与人工审核 |
| 自动化测试执行 | [AUTO_TEST_WORKFLOW.md](docs/AUTO_TEST_WORKFLOW.md) | [run_regression.py](tools/run_regression.py)、`auto_test/` | 目标测试与报告 |
| 知识库检索 | [KNOWLEDGE_BASE_RETRIEVER.md](docs/KNOWLEDGE_BASE_RETRIEVER.md) | `KnowledgeRetriever` | 检索 API 测试 |
| 知识库更新 | [KNOWLEDGE_BASE_UPDATE_WORKFLOW.md](docs/KNOWLEDGE_BASE_UPDATE_WORKFLOW.md) | `tools/kb_manager.py` | lint / scan / validate |
| 文件与产物管理 | [PROJECT_ARTIFACT_PLACEMENT.md](docs/PROJECT_ARTIFACT_PLACEMENT.md) | `runtime_paths.py`、`clean_runtime.py` | 结构审计与产物测试 |
| 代码审核 | [AGENT_RULES.md](docs/AGENT_RULES.md)、[CODING_RULES.md](docs/CODING_RULES.md) | `AuditAgent` | `AuditResult` 与审核测试 |
| 文档维护 | 本文件、[PROJECT_ARTIFACT_PLACEMENT.md](docs/PROJECT_ARTIFACT_PLACEMENT.md) | `doc_consistency_checker.py` | 契约测试与文档一致性检查 |
| 环境配置 | [VIRTUAL_ENV.md](docs/VIRTUAL_ENV.md) | `configs/`、环境管理代码 | 配置检查与目标测试 |

## 4. 必要入口与例外

- [索引构建器](modules/trae_test/utils/index_builder_v3.py) 维护 v3 索引。
- **知识库 API 版本**: 3.0.0，独立于检索文档修订版本。

知识库文件数量以 registry/API 为准，关键词数量以索引元数据为准。业务文件列表必须动态获取，例如 `r.get_index()` 或 `r.list_available_files()`；不得在 Agent 指令中硬编码具体文件清单。
- [.agents/skills/erp-requirement-test-plan/references/tapd-task-template.md](.agents/skills/erp-requirement-test-plan/references/tapd-task-template.md)：TAPD 任务填报稿模板（任务描述、工时拆解、时间与完成标准）；只产出文本，不创建 TAPD 记录。
- [plan_to_html.py](tools/plan_to_html.py)：把计划 Markdown 渲染成单文件 HTML 工作台，可用 `--tapd` 附同版任务描述。聊天先讲业务变化、例子和测试重点，不重复全文；Markdown 仍是唯一审核对象，生成失败说明计划结构不符合模板。
- 测试计划审核使用 `AuditAgent.audit_test_plan()`；正式用例仍使用 `AuditAgent.audit_test_cases()` 和统一 Excel 链路。
- UI 自动化优先复用项目框架，浏览器选择遵循用户明确要求；执行与登录排查按 [AUTO_TEST_WORKFLOW.md](docs/AUTO_TEST_WORKFLOW.md) 进行。
- [__main__.py](modules/auto_test/__main__.py)：auto_test 模块原生排序审计入口；排序逻辑、测试和报告由模块维护。
- [report_generator.py](tools/report_generator.py)：`TestReportGenerator`，使用 `--help` 查看参数。
- `data/private/`：本地真实敏感数据；只保留脱敏样例或骨架文件。
- `data/`：可变、按场景切换的脱敏输入数据；真实数据放 `data/private/`。
运行时目录由 `runtime_dir()` 管理，允许的 kind 由 `RUNTIME_KINDS` 固定。`tools/clean_runtime.py` 只清理 `.runtime/`；项目不提供 workspace 自动清理工具。
重复件、零字节或锁文件样本、历史报告和非权威知识副本不得自动清理；是否删除按用户明确授权的范围执行。

## 5. 测试、审核与 CI

完成任务后按范围执行：

1. 目标功能测试；
2. `pytest tests/unit/test_agents_md_contract.py`；
3. `python tools/project_structure_auditor.py --json`；
4. `python tools/doc_consistency_checker.py --json`；
5. 必要时执行全量单元测试；
6. `git diff --check` 和 Git 状态对照。

审核结果复用 `AuditResult.to_dict()`，不创建平行结果格式。审核退出码统一为：`0` 通过、`1` 警告、`2` 阻断。独立 CI 结构审核 job 不依赖允许失败的代码质量 job。

本地 pre-commit 对任何非零退出码均阻断提交，这是预期行为；仅结构审核 CI 对退出码 `1` 记录警告，对退出码 `2` 阻断合并。pytest 核心/P0 用例跳过时使用退出码 `2`；仅包含非核心可选用例的全跳过 shard 保留不完整标记但不强制退出码 `2`。

## 6. Git 与交付

- 修改前保存 Git 状态快照，完成后与快照逐项对照。
- 只处理用户当前授权范围，不擅自扩大文件范围。
- AGENTS.md 与 `test_agents_md_contract.py` 的契约变更必须在同一修改批次完成，不允许产生不匹配的中间状态。
- 文档合并、删除前核对独有规则、操作限制、历史经验及接管位置，检查引用和测试，未接管先保留。实质变更同步版本和日期。
- 提交前执行 python tools/doc_consistency_checker.py --check-index 对照暂存区检查依赖，按任务范围核实新增模块、模板与测试。提交和推送必须获得用户明确授权。
- 最终汇报必须说明修改内容、功能影响、Agent 行为影响、目录/产物影响、测试结果、审核结果和未解决风险。

### 测试结果咨询和归档（强制）

- 询问测过什么、是否全面、遗留问题、是否重测或能否上线，先按需求 ID 执行 python tools/plan_to_html.py --resume 需求ID --summary。未指明本轮时默认累计。用户提醒用于定位证据，不能直接改判。ID 不明先从现有计划、工作台和关联报告定位。
- 按 [累计测试规则](docs/AUTO_TEST_WORKFLOW.md) 在每轮测试及缺陷复测结束后主动归档，核实增量变化。区分原计划、本轮、累计、缺陷、人工确认、TEST、UAT 及发布建议。跨对话同样执行，用户无需维护。

### 需求目录和迭代（强制）

- 正式 Excel 测试用例仅在用户明确要求生成时交付。计划、提测、自动化执行和复测均不以 Excel 为前置。独立测试报告按需生成。
- 发布计划、录入阶段及每轮归档后维护固定需求工作台和个人工作台，按 [工作流](docs/WORKFLOW.md) 处理。用户正常聊天即可，无需重复登记。用户提出修改需求时先核对并保护手工修改。
- 以 2026-12-02 至 2026-12-15 为锚点，每 14 天一期。恢复工作时刷新跨期状态，保留原归属及未完事项。无证据不改判、不假设部署或上线。

- 主动业务推导为强制步骤。首次分析和恢复旧稿均按需求技能查变更特征、上下游及排除项。合理关联不得仅凭需求未写、未开发或未获研发确认而排除。先查证再定预期，确认缺口才增量修订。
- 排期按用户明确指定、材料明确排期、已有排期、当前迭代依次取值。调整只记排期，旧年份目录兼容，不移动、不复制。

### 需求知识沉淀强制流程

- 恢复需求时查看 `--resume` 返回的知识状态、证据和待办。测试归档完成后增量核对知识候选，TEST 通过时形成待整理草稿，UAT、复测、重新打开及发布时仅核对受影响项。阶段录入和直接归档也适用。
- Agent 在用户纠正、业务例外、缺陷修复、跨模块关系及可复用验证方法出现时，及时记录脱敏摘要与来源。仅在对话中出现的事实须当场摘要。通过 `tools/requirement_knowledge.py` 记录、查重和生成审核清单，结束前汇报新增、更新、待确认数量。无变化不写。
- 仅有计划不能推定已验证。知识检索异常、证据冲突和目录异常列待确认。无新增须保存全量核对理由与证据水位。正式入库、索引维护、通知渠道与定时任务分别授权。知识失败不得改变测试结论、退出码、UAT 流转或发布建议。
