# Phase 3A 销售订单与商品销量迁移设计

## 范围和结论

本轮只完成静态盘点、复用分析、风险评估和迁移验收设计。Phase 2 本地技术验收由用户确认。真实 ERP、UAT、数据库及需求 1004106 业务验收仍未完成。本轮没有修改业务脚本，也没有调用真实服务。

建议先从订单和销量中均存在的分页完整性检查着手。现有实现已覆盖部分场景，优先保留原入口和业务断言，待第二个实际调用方证明复用后再决定是否抽取。排序规则、角色、业务键、组合 SKU 和导出任务关联继续由领域代码负责。

## 静态盘点

下表路径相对于 `modules/auto_test/`。数量为源码中 `test_*` 函数数，参数化展开后的用例数需运行收集确认，不能用此表推断真实通过数。

| 入口 | 函数数 | 现有能力及迁移处理 |
|---|---:|---|
| tests/test_pagination_requirement_1004106.py | 2 | UI 请求与响应捕获、页码/页大小、跨页身份及检查点。复用现有证据判断，保留 UI 操作和候选映射。 |
| tests/test_sales_order_sort_audit.py | 34 | 14 字段排序登记、方向、空值、映射与采样尾页。保留领域排序语义和未确认规则的警告。 |
| tests/test_sales_order_fixed_category_1003845.py | 4 | 固定类别及商品种数、总件数筛选，复用数量计算，保留筛选口径。 |
| tests/test_sales_order_export_all_templates.py | 1 | 页面模板及导出内容验证，保留 UI 和文件断言。 |
| tests/test_sales_order_export_field_validation.py | 1 | 实时模板字段及导出验证，保留字段映射。 |
| tests/test_sales_order_export_sort.py | 2 | 支付时间升降序导出，保留方向及字段断言。 |
| tests/test_export_requirement_1003531.py | 6 | 库存/销售当前页与全量异步导出，复用现有页大小及集合断言，保留任务条件核对。 |
| tests/test_sales_volume_regression.py | 34 | 多维度筛选、分页、销售量、订单/库存对账、同步异步导出及 UI。优先评估分页循环与订单来源读取。 |
| tests/test_sales_volume_role_regression.py | 8 | 采购角色、店铺可见性与管理员对照。通过 pytest 插件及直接导入复用销量测试辅助函数，须保护角色隔离。 |
| tests/test_sales_volume_sort_regression.py | 3 | UI 排序、展开、翻页及导出顺序，保留页面响应等待与数值排序。 |

补充调用方包括 `tests/test_sales_export_simple.py` 的导出冒烟，以及 `tests/test_requirement_1004359_ui.py` 的订单查询和角色调查。它们涉及页面或调查流程，列为影响观察项，本轮不迁移。通用导出流程文件及其他需求中的调用须在实际变更时按引用再次核对。

核心依赖与现有复用点

| 文件或入口 | 依赖及边界 |
|---|---|
| core/sales_order_sort_audit.py | `SalesOrderSortAuditor._audit_direction` 分页并单独补查尾页；`normalize_sort_value` 依赖国家码、店铺名和渠道目录，SKU 可能需订单明细。CLI 预览与执行分离。 |
| core/sales_order_delivery_status_regression.py | `query_status`、`extract_page`、`order_identity` 检查状态、重复订单、缺失编号及分页边界。无 total 时与有 total 时的完成判定不同。 |
| core/sales_order_quantity_filter.py | `order_product_metrics`、`metrics_by_order` 按顶层商品或组合明细计数，保留数量回退规则。 |
| core/export_requirement_1003531.py | `expected_page_rows`、`assert_complete_sku_pages` 对照分页长度、去重和异步任务集合。5000 是该场景的既有参数，不能推广到其他接口。 |
| core/sales_volume_contract.py | `build_filter`、`group_sales_by_sku`、`aggregate_orders`、`category_order_counts`、`find_underreported_sku_metrics`、`list_export_tasks`、`find_new_export_task`。包含 Decimal、作废/移除行过滤、按订单去重、任务关联。 |
| tests/test_sales_volume_regression.py | `_fetch_order_data`、`_fetch_bundle_order_sample`、`_assert_sku_sales_match_order_source`、`_assert_inventory_matches_report`、`_assert_async_export_matches_query`。含真实 HTTP、重试、样本搜索和导出下载。 |
| api/inventory_sku_api.py、api/sku_group_api.py、facades/api/sales_order_facade.py | 负责接口封装和响应校验。保留环境、认证及现有调用参数；API 页结构各异。 |
| pages/sales_order_page.py、pages/sales_order_export_page.py、pages/sales_order_fixed_category_page.py、facades/sales_order_facade.py | Playwright 页面、导航、选择、下载与等待。UI 状态和接口捕获留在现有页面层。 |

## 重复逻辑与不可合并边界

| 观察 | 候选复用 | 保留差异及风险 |
|---|---|---|
| 订单状态查询、订单来源扫描、销量任务列表都有页循环和上限 | 先对照 `query_status`、`_fetch_order_data`、`list_export_tasks` 的停止条件与错误结果 | 状态查询可返回 PARTIAL/BLOCKED，订单扫描对不完整抛错，任务列表有专用响应结构。不得统一成空列表成功。 |
| 1004106 跨页身份与 1003531 导出集合检查 | 复用已存在的身份、重复和数量证据思路，先做输入输出对照 | UI 两页证据不能证明全量；订单用 orderNo，SKU 用 itemId，类目用 classId，任务用任务 ID。不能统一用 orderId 或强行推断唯一键。 |
| 销量查询与导出均按 SKU/维度聚合 | 复用 `group_sales_by_sku` 和现有导出解析，保留各维度专用逻辑 | 类目订单数按订单去重，组合 SKU 按子件数量，库存包含零销量行，不能仅按行求和。 |
| 多处读取订单/明细并比对销量 | 复用 `aggregate_orders`、`order_source_breakdown` 和下界判断 | 订单列表可能缺少无负责人店铺的订单，已知订单只能证明下界。权限和时间窗不一致时不能断言全集相等。 |
| 导出轮询、下载与任务匹配 | 复用 `find_new_export_task`、`list_export_tasks` 和现有下载重试 | 任务创建可能产生业务副作用，结果不明时禁止自动重放。按创建人、条件、旧任务集合排除歧义。 |

## 执行顺序与验收

迁移批次依赖如下。每批先确定输入和输出，再通过离线对照决定是否提取。

| 批次 | 前置与候选调用方 | 验收及回退 |
|---|---|---|
| 订单分页 | 1004106 的页面证据与订单状态查询的响应页；先确认 orderNo 的适用范围 | 保留各自的响应解析和状态转换。相同模拟页输入下逐项核对数量、重复、缺键、停止原因。失败时保留旧入口及原判断，暂停该批。 |
| 销量分页 | 订单批次通过后，对照销量维度查询和订单来源扫描 | 由调用方提供键、total 口径、预算和完整性。检验分页结果与旧逻辑一致。角色不可见、快照变化及预算耗尽保留缺口。 |
| 对账与导出 | 分页验证稳定后复用销量领域契约及导出任务关联 | 对比逐键数量、去重订单数、金额精度、组合明细与导出行集。任务创建、轮询和下载分别验证，失败不自动重放。 |
| 跨域抽取 | 至少两个真实调用方证明同一契约，第三处稳定复用后评估扩大 | 抽取范围限纯计算与停止条件。业务规则通过显式参数传入。保留兼容入口，出现差异由调用方继续使用原逻辑。 |

风险优先级依次为来源不完整误判全量、角色范围不一致、订单键与 SKU 键混用、重复计算组合子件、异步任务误关联。前两项须在任何业务结果被判通过前阻断不可信证据。性能收益需要独立测量，当前无真实历史基线。

1. **准备基线**　冻结现有函数、调用方、检查点与证据。先跑下方离线单元测试，记录通过、失败和跳过。对业务脚本仅静态记录断言，真实业务运行基线待授权补充。
2. **订单首批候选**　以 1004106 的 `_verify_page_identity` 和订单状态查询为对照。先用模拟页验证数量、唯一键、重复、缺页与停止原因。保留现有入口；第二个调用方确实可复用才提取最小纯函数。无充分证据时保持现状。
3. **订单迁移验收**　使用模拟响应逐项对照原断言。覆盖 0、1、页大小前后、尾页、重复页、空页、total 变化、缺少唯一键、超时及预算耗尽。检查部分证据不能升级为全量通过。UI 请求监听、认证和环境校验沿用原实现。
4. **销量复用验收**　订单首批通过后才评估销量。覆盖 SKU/店铺/仓库/国家/类目维度、组合 SKU、作废与移除行、重复订单、Decimal、角色不可见、来源不完整及时间窗变化。对同一可比范围比较新旧结果，保留下界语义。
5. **导出及扩展**　对 5000 边界和尾页、任务重名、条件不符、异步失败、下载未发布做离线反例。先复用现有任务和下载契约。第三个稳定调用方出现后再决定跨域抽取。任何创建任务或真实业务验证均需另行授权。
6. **交付门槛**　每次只迁移一类能力，保留旧入口、原断言、退出状态和报告字段。新旧模拟结果逐项一致，故意注入业务错误仍失败，权限不足和证据缺失不能通过。记录变更文件数、重复逻辑增减、覆盖边界与未验证范围。出现不一致暂停受影响迁移并保留证据。

### 本轮离线基线入口

在项目根目录执行以下命令，测试仅使用本地模拟。业务脚本和真实接口不在本轮执行范围。

```powershell
$env:AUTO_TEST_AUTHORIZED = 'true'
$env:TEST_ENV = 'test'
.venv\Scripts\python.exe -m pytest tests/unit/test_pagination_checkpoint_contract.py tests/unit/test_sales_order_quantity_filter.py tests/unit/test_sales_order_delivery_status_regression.py tests/unit/test_export_requirement_1003531.py tests/unit/test_sales_volume_contract.py tests/unit/test_sales_volume_sort_diagnostics.py tests/unit/test_sales_volume_role_sample_window.py -q --tb=short --junitxml=.runtime/reports/phase3a-baseline-20261216.xml
```

后续业务迁移需分别申请对应环境、角色、数据范围和导出动作授权。没有真实基线时不得宣称业务验收或性能改善。现有 Phase 1 执行证据、门禁及 Phase 2 数据授权与有效性约束继续生效。

本轮离线基线 63 项通过，0 失败、0 跳过。见 [JUnit](../.runtime/reports/phase3a-baseline-20261216.xml)。该结果验证现有纯契约和模拟断言，业务脚本的真实运行结果仍待授权。
