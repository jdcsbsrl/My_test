---
title: 项目文件与产物管理行为规范
purpose: 项目目录、运行时产物、workspace、Git 和清理边界
version: 2.10.1
updated: 2026-12-17
authority: 项目强制规范
---

# 项目文件与产物管理行为规范

## 1. 适用范围

本规范约束开发人员、AI Agent、测试脚本、构建脚本和 CI/CD 产生的文件。核心原则是：长期维护内容进入正式目录，运行时产物进入 `.runtime/`，需求交付物按第 4 节落在 workspace。

## 2. 顶层目录总表

允许的项目目录：

```text
.agents/ .github/ assets/ configs/ data/ docs/ evaluation/ fixtures/
modules/ tests/ tools/ workspace/ .runtime/ .venv/ browsers/
```

目录职责以第三章为准；本表是总表，不替代目录详细定义。

## 3. 目录职责

| 目录 | 职责 |
|---|---|
| `.github/` | CI/CD 工作流 |
| .vscode/settings.json | 仅限 Git 忽略的本地编辑器配置，不放脚本或业务数据 |
| `.agents/` | Codex 项目级 Skill 放入 `skills/`；仅 `skills/` 内容纳入 Git，其他本地 Agent 运行内容仍忽略 |
| `assets/` | 本地知识库和固定资源；真实知识库不提交 |
| `configs/` | 正式配置和脱敏配置模板 |
| `data/` | 可变测试数据；真实数据放 `data/private/` |
| `docs/` | 项目规范和技术文档 |
| `evaluation/` | RAG 和质量评估代码/样例 |
| `fixtures/` | 固定、不可变测试资源 |
| `modules/` | 项目核心源码 |
| `tests/` | 通用和跨模块测试 |
| `tools/` | 通用工具和 CLI 脚本 |
| `workspace/` | 最终交付文件，按日期分目录 |
| `.runtime/` | 缓存、日志、报告和临时产物 |
| `.venv/` | 本地 Python 虚拟环境，不提交 |
| `browsers/` | 浏览器运行环境，不提交 |

## 4. workspace 规则

有数字编号的需求按 workspace/需求/迭代起始年/YYYYMMDD-YYYYMMDD/编号_名称/ 建档，跨年归起始年，旧年份直挂目录继续原位读写，排期变动只追加 .records/iterations.jsonl，编号唯一，跨迭代复用。根部固定为测试计划.md、需求工作台.html、可选 TAPD任务.md，明确要求时才生成测试用例.xlsx 和独立测试报告。原始资料及已脱敏的缺陷附件按需进入需求资料、缺陷记录。手改冲突保留现场，程序管理的当前文件更新前备份到历史版本/时间/。个人测试工作台.html 固定在 workspace 根目录。旧日期交付物不移动，恢复时优先使用新计划。

无数字需求编号的交付文件直接放入 `workspace/YYYYMMDD/`，不创建 `formal/`、`draft/`、`test_cases/`、`exports/` 或模块子目录。`workspace/` 默认不进入 Git，只保留 `workspace/.gitkeep` 骨架；真实成果默认本地保存。workspace 是重要的历史测试知识库，任何自动清理工具都不得删除其中的历史文件；`workspace/.keep` 仅用于记录保护规则，不改变永久保留策略。

旧日期目录及无编号需求的测试计划允许使用 Markdown，直接放入 `workspace/YYYYMMDD/`。测试计划命名为 `需求{需求ID}{需求名称}_测试计划.md`；需求 ID 可选，没有 ID 时使用 `需求{需求名称}_测试计划.md`。文件名中的占位符不包含尖括号；同一需求的修订不得覆盖历史文件，使用 `_修订NN` 后缀递增。测试计划是计划类交付，不替代 `TRAE_TEST_WORKFLOW.md` 规定的 15 字段用例和 `.xlsx` 交付。

## 5. .runtime 规则

`.runtime/` 整体加入 `.gitignore`，只保留 `.keep` 或目录骨架。合法一级目录固定为：

```text
cache downloads logs reports scripts sheet_build uploads
```

`reports/` 可按需创建 `screenshots/`、`videos/`、`traces/`、`allure-results/`、`harness_metrics/`、`self_healing/`、`sales_report_regression/` 等子目录，均属于报告产物。`.runtime/.keep` 和子目录 `.keep` 中的匹配项由清理工具跳过。CI 只检查忽略规则和异常提交，本地使用 `tools/clean_runtime.py --keep-days 14` 清理。

## 6. 统一运行时 API

使用 [modules/trae_test/utils/runtime_paths.py](../modules/trae_test/utils/runtime_paths.py) 的 `runtime_dir()`。允许值固定为 `cache`、`downloads`、`logs`、`reports`、`scripts`、`sheet_build`、`uploads`。该 API 已实现项目根目录自动定位、绝对路径拒绝、`..` 拒绝、越界检查和自动建目录，并有单元测试。新增代码不得使用裸相对路径写文件；旧代码迁移期间由审核器先警告，迁移完成后再阻断。

## 7. 源码、脚本和测试

长期源码放 `modules/`，通用工具放 `tools/`，一次性脚本放 `.runtime/scripts/`。通用测试放 `tests/unit/`、`tests/integration/`、`tests/e2e/`；模块专属回归测试允许放在 `modules/<module>/tests/`，跟随模块维护。`evaluation/` 只保存评估代码和样例，评估结果写 `.runtime/reports/evaluation/`。

## 8. fixtures 与 data

固定、不可变、被代码直接引用的样本和模板放 `fixtures/`；可变、按环境或场景切换的输入放 `data/`。`data/test_accounts/` 只允许脱敏样例。真实数据统一放 `data/private/`，该目录被 Git 忽略，不提交。

## 9. 敏感数据
`.env`、`data/private/`、`assets/knowledge_base/`、`.runtime/`、`workspace/`、`.venv/`、`browsers/` 默认不提交。
## 10. 根目录例外登记

工具强制要求的根文件可以例外保留，但必须登记在本文件的“根目录例外登记表”中，并填写文件名、所属工具、保留原因、是否被 CI 使用、是否可迁移。本表由 `project_structure_auditor.py` 解析；修改列结构必须同步更新审核器和单元测试。

| 文件 | 所属工具 | 保留原因 | CI 使用 | 可迁移 |
|---|---|---|---|---|
| `pyproject.toml` | Python | 构建和依赖配置 | 是 | 否 |
| `setup.cfg` | setuptools | 将 egg-info 构建元数据输出到 `.runtime/` | 是 | 否 |
| `pytest.ini` | pytest | 测试配置 | 是 | 否 |
| `.env.example` | dotenv | 脱敏环境变量模板 | 否 | 否 |
| `skills-lock.json` | skills CLI | 锁定项目级 Skill 的来源、版本和内容哈希，供检查与更新使用 | 否 | 否 |

## 11. 命名规则

长期文件使用 `{模块}_{用途}.{扩展名}`；运行时文件使用 `{用途}_{日期}_{uuid}.{扩展名}`。有编号的需求计划使用测试计划.md，旧版或无编号计划按第 4 节的 `需求{需求ID}{需求名称}_测试计划.md` 命名。禁止 `new.xlsx`、`test2.json`、`最终版.xlsx` 等无语义名称。文件名不得包含 `\ / : * ? " < > |`。

## 12. 测试用例产物

测试用例质量门禁、评分和运行时字段以 [TRAE_TEST_WORKFLOW.md](TRAE_TEST_WORKFLOW.md) 为准；交付文件、运行产物及登记表位置与保留规则见本规范第 4、5、8 节及该工作流。

测试计划为独立的非用例交付物，可使用第 4 节规定的 Markdown 格式；计划矩阵不能代替固定 15 字段 JSON、AuditAgent 用例审核或统一 Excel 生成链路。

## 13. 审核与 CI

`project_structure_auditor.py` 检查目录、输出位置、workspace 禁止子目录、根目录脚本和异常产物。`--json` 模式将机器可读 JSON 输出到 stdout。退出码为：0 通过，1 警告，2 阻断。CI 在 push 和 pull request 时执行；pre-commit 可配置：

本地 pre-commit 对任何非零退出码都会阻断提交，这是有意的：本地提交应先处理警告；CI 则按退出码区分警告和阻断。

```yaml
- repo: local
  hooks:
    - id: project-structure-audit
      name: project structure audit
      entry: python tools/project_structure_auditor.py --json
      language: system
      pass_filenames: false
```

## 14. 清理规则

`tools/clean_runtime.py --keep-days 14` 清理过期运行时文件；正式清理前可使用 `--dry-run` 预览待删除路径。对历史遗留在 `.runtime` 根目录下的临时目录和脚本，必须显式增加 `--clean-legacy-roots` 才允许清理；该模式识别 `pytest-*`、`browser-temp-*`、`validate-report-*`、`real-response-validation-*` 等固定命名模式，并检查目录最新修改时间。若需在确认后清理近期遗留目录，使用 `--purge-legacy-roots`，建议先配合 `--dry-run` 预览；该选项只针对已识别的 `.runtime` 直属遗留根目录，不会扩大到未知目录。清理器始终阻止符号链接/Junction 越界，不跟随指向 `.runtime` 外部的依赖目录；单个目录无权限时跳过并继续其他清理。项目不提供自动清理 `workspace/` 的工具；workspace 历史测试用例由用户自行管理。运行时清理工具跳过 `.keep` 中匹配的文件，不处理 `assets/knowledge_base/`、`data/private/` 和 `workspace/`。

## 15. 变更记录

| 版本 | 变更 |
|---|---|
| v1.0 | 初始目录和产物规范 |
| v2.0 | 增加 workspace、`.runtime`、运行时 API、审核退出码 |
| v2.1 | 补齐实际目录、模块测试、私有数据、`.keep`、CI、例外登记和清理规则 |
| v2.2 | 补齐遗留临时目录模式，增加显式近期遗留清理和权限/链接安全处理 |
| v2.3 | 登记 Codex 项目级 Skill 目录；允许 Markdown 测试计划作为独立 workspace 交付并保留修订历史 |
| v2.4 | 登记本地编辑器配置，补充历史资料和配置接管说明 |
| v2.5 | 增加按轮保留的脱敏需求测试档案 |
| v2.6 | 统一固定需求目录、历史版本和累计档案 |
| v2.7 | 工作台中断恢复、手改保护和 Excel 临时稿管理 |
| v2.8 | 扩大文件核对范围，明确保存、刷新、恢复与异常退出码 |
| v2.9 | 新需求分迭代归档，保留旧路径与跨期唯一编号 |
| v2.10 | 非法周期中的需求单列为归属待核实，禁止写入，其他需求照常显示。正式用例审核与历史检索兼容原年份目录和新迭代目录。 |

## 历史资料和配置接管

历史重复工作簿、库存 SKU 导入失败样本、损坏及锁文件、历史报告和知识副本原位保留，不能自动覆盖或作为当前验收依据。知识来源见 [检索边界](KNOWLEDGE_BASE_RETRIEVER.md)。本地账号、Customer OpenAPI 单账号和多账号配置见 [配置说明](../configs/README.md)。权限矩阵、客户接口及订单筛选脱敏输入放 data/yaml/，环境与白名单由 modules/auto_test/core/environment.py 校验，配置由 config_manager.py 加载。

## 持久测试档案

旧日期下的归档 JSON 永久保留。新记录追加到需求目录 .records/execution.jsonl 和 stages.jsonl，published.json 保护交付物。来源报告与批次输入放 .runtime/，不复制原始业务明细。计划、看板和手工快照独立保留。

### 工作台中断恢复

记录已保存且有工作台待刷新提示时，只刷新失败的页面，无需重录或重测。需求入口为 python tools/plan_to_html.py --resume 需求编号，个人入口为 python tools/test_portfolio.py。入口后加 --check 检查文件指纹，再加 --refresh（替换 --check）重建。需求刷新也会尝试更新个人页。锁超时退出 2，等待其他会话完成后重试。

发现外部修改先对比当前 HTML 和历史版本，确认需要保留的内容。仅在确认允许替换后使用对应入口加 --refresh --recover 当前指纹，先备份再重建。指纹变动会拒绝恢复。发布中断可直接重试，按单文件前后指纹恢复清单，禁止手改清单或覆盖计划原稿。

正式 Excel 发布中间稿使用 .runtime/cache 下独立临时目录，正常返回及异常退出作用域时清理。保留已有报告和历史文件。

### 命令结果与重试范围

需求入口 --check 只读检查计划、TAPD 任务、用例、清单中的其他交付文件和两级工作台。个人入口只检查个人工作台。未登记也未生成的文件不告警。检查仅比对发布指纹，不验证业务内容、档案结论或页面是否包含最新一轮记录。

| 退出码 | 适用情形 | 操作 |
|---|---|---|
| 0 | 操作完成或检查未发现冲突 | 无需重试 |
| 1 | 检查发现手改、中断或已登记文件缺失，或阶段、归档、计划、正式用例保存成功但工作台待刷新 | 核对文件，必要时只刷新页面，不重复归档或测试 |
| 2 | 主操作失败、单独刷新失败或内部故障 | 查看保存状态及错误信息，先排查故障，禁止盲目重试写入 |

上述约定适用于工作台相关操作。脚本先看退出码和已保存标志，保留标准错误中的诊断信息。只有 HTML 工作台支持 --recover。计划、任务或 Excel 外部修改须先核对差异并保留原件。单次操作共享一次报告目录扫描结果，不持久缓存，下次查询重新盘点。

### 需求知识记录

固定需求目录按需创建 `.records/knowledge.jsonl`，追加候选、审核、水位、核验及提醒事件。旧日期档案只读发现，不自动迁移。临时候选输入和巡检报告放入 `.runtime/`。知识记录和工作台刷新复用需求写锁与发布保护，禁止自动清理历史。
