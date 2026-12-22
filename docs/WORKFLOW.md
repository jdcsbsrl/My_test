# Test ERP 项目工作流

本文只概括两条工作流和对应入口。项目启动、授权、文件位置及 Git 保护以根目录 [AGENTS.md](../AGENTS.md) 为准；各任务细节以专项规范为准。

## 工作流

```text
需求 → KnowledgeRetriever 检索依据 → 测试计划或正式用例 → 对应审核 → 交付
当前任务明确要求执行时 → 确认 test/uat 环境和范围 → 复用回归或 UI/API 探索 → 报告
```

用例生成和测试执行是两条独立工作流。生成用例不会自动执行测试；用户明确要求 UI 测试时，按自动化规范先查现有回归、页面对象、fixture 和接口，再探索 ERP 中尚未覆盖的可观察行为。对未确认的口径只标记受影响的断言，不停止其他可验证工作。

业务知识只通过 `KnowledgeRetriever` API 读取；原始知识文件不得直接读取。运行报告写入 `.runtime/reports/`，正式测试用例和交付文件按编号归档。有编号的需求按产物规范进入迭代目录，无编号兼容 `workspace/YYYYMMDD/`。

## 个人测试工作台

`python tools/test_portfolio.py` 生成本地 HTML 需求索引。优先复用已归档材料。索引中的文件名与登记关系仅供定位，执行状态读取已归档轮次。个人记录按需求、类型和编号追加；工时按工作类别登记累计值。看板可导入双环境记录，总览可导出备份。浏览器存储与本地备份不自动同步。个人备注、业务数据、脚本和路径仅在本机查看，避免外发。

## 专项入口

| 任务 | 规范或接口 |
|---|---|
| 测试计划和 TAPD 文本 | [erp-requirement-test-plan Skill](../.agents/skills/erp-requirement-test-plan/SKILL.md) |
| 正式测试用例生成 | [TRAE_TEST_WORKFLOW.md](TRAE_TEST_WORKFLOW.md) |
| 自动化执行和 ERP 页面探索 | [AUTO_TEST_WORKFLOW.md](AUTO_TEST_WORKFLOW.md) |
| 知识检索 | [KNOWLEDGE_BASE_RETRIEVER.md](KNOWLEDGE_BASE_RETRIEVER.md) |
| 知识维护 | [KNOWLEDGE_BASE_UPDATE_WORKFLOW.md](KNOWLEDGE_BASE_UPDATE_WORKFLOW.md) |
| 模块接口与交接 | [MODULE_INTEGRATION.md](MODULE_INTEGRATION.md) |
| 文件与运行产物 | [PROJECT_ARTIFACT_PLACEMENT.md](PROJECT_ARTIFACT_PLACEMENT.md) |

## 查询已测需求

助手每轮测试后按 [累计测试规则](AUTO_TEST_WORKFLOW.md) 登记，咨询先恢复需求档案。执行 python tools/test_portfolio.py 可刷新离线工作台快照。原始报告仍用于证据复核。

## 双周迭代

本期 2026-12-02 至 2026-12-15，之后按 14 天计算。新目录按首次指定归档期，旧目录按首次建档日推算。未完成的已知事项跨期保留，已发布、已取消和暂停折叠，旧资料缺少进度时独立筛选。工作台是离线快照，不自动登录 TAPD。每次开始需求工作时执行 python tools/test_portfolio.py 刷新，阶段变化用 python tools/plan_to_html.py --resume 数字编号 --stage 阶段 --note 依据。正式用例仅在明确要求时导出。历史迁移先列清单，既有文件保持原位。

提交检查使用 --check-index。无暂存变更时 index_check.checked 为 false，不能据此确认提交完整。--checkout 核对整个索引。--blocking-only 保留 audit_exit_code 审核原值，exit_code 与命令实际退出码一致。

### 排期与查找

首次发布可附 --iteration 下期、本期或期内日期 YYYY-MM-DD。按用户指定、需求材料明确排期、原记录、本期依次选择。已建档调整使用 python tools/plan_to_html.py --resume 编号 --iteration 2026-12-30。目录永久固定，不移动历史。个人工作台按归档期、最近排期、阶段与执行记录、当前结转筛选，阶段为最新状态。新增按归档期，完成只计有日期的已发布记录，不将取消或测试通过计入。待我处理汇总需核实和未关闭的评审项，助手先自行排查。按需执行 python tools/test_portfolio.py --report 下期 输出摘要，不自动生成迭代文件。

旧日期计划改期仅新增管理目录和排期，原计划保留原位。历史阶段文件按文件名“需求编号_阶段记录_YYYYMMDD…”中的显式日期识别发布，缺少日期不按修改时间推算。发布按每期去重，首次发布独立统计。重复目录和无法读取的记录单列全局归属待核实，不计入新增。

### 需求知识整理

需求恢复、阶段录入及测试归档均展示知识待办。Agent 按证据增量提炼、只读比对并记录候选。个人工作台提供全部迭代知识筛选，知识待办独立于测试状态。离线页面只展示快照，刷新失败保留记录并单独重试。巡检和授权边界见知识更新规范。
