---
title: 业务组周报需求1003838自动化回归
purpose: 周报需求追踪、自动化范围与安全边界
version: 1.1.0
updated: 2026-12-14
---

# 业务组周报需求1003838自动化回归

## 执行入口

CI 使用 `modules/auto_test/tests/test_weekly_business_report_1003838.py`。全组金额核对由管理员账号在 TEST 环境执行；业务经理/组长和业务员分别使用独立测试进程、浏览器上下文执行只读权限回归。测试只读当前最新周报，金额来源按每份快照自己的周报截止日查询账单。

GitHub Actions 在每次 push、PR 和每晚北京时间 00:00 自动运行源账单对账；也可在 `workflow_dispatch` 额外手动复跑。该检查只读 TEST 数据，不更新周报或账单。源账单对账等待管理员、组长和业务员的 UI 回归结束后再运行，减少并发访问 TEST 环境。

本地执行管理员全组核对：

```powershell
$env:TEST_ENV = 'test'
$env:AUTO_TEST_AUTHORIZED = 'true'
$env:WEEKLY_REPORT_ROLE = 'admin'
pytest modules/auto_test/tests/test_weekly_business_report_1003838.py -m 'not slow'
```

本地全量源账单金额对账属于慢速只读检查：

```powershell
$env:TEST_ENV = 'test'
$env:AUTO_TEST_AUTHORIZED = 'true'
$env:WEEKLY_REPORT_ROLE = 'admin'
pytest modules/auto_test/tests/test_weekly_business_report_1003838.py::test_latest_week_admin_reports_match_source_receivable_bills -m slow
```

只核对六组时，设置 `WEEKLY_REPORT_GROUP_SCOPE=sixth`；默认值 `all` 保持 CI 全组核对：

```powershell
$env:TEST_ENV = 'test'
$env:AUTO_TEST_AUTHORIZED = 'true'
$env:WEEKLY_REPORT_ROLE = 'admin'
$env:WEEKLY_REPORT_GROUP_SCOPE = 'sixth'
pytest modules/auto_test/tests/test_weekly_business_report_1003838.py::test_latest_week_admin_reports_match_source_receivable_bills -m slow
```

工作流在每次 push、PR 和夜间定时任务自动执行同一核对；`workflow_dispatch` 的 `run_weekly_report_source_audit` 仅用于额外手动复跑。源账单接口只返回当前可查询状态，不能按历史报告生成时点还原账单；因此用例只在周报周期等于上海时区最近一个完整周时进行金额对账。如果最新周报尚未生成或接口仍只返回更早周期，测试会以 `SOURCE_AUDIT_INCOMPLETE` 跳过，避免把旧快照和当前账单误判为计算缺陷。该周期门禁不能重建账单历史版本；若最新周期对账仍有差异，仍需结合账单变更记录判断，不能只据差异断言产品计算错误。

## 已覆盖检查

| 需求范围 | 自动化检查 |
|---|---|
| Tab 和搜索 | 六个正式 Tab、无“全部”；五个客户板块均有客户名和客户编号搜索；对有数据的板块分别执行客户编号和客户名过滤，并逐行比对周报源记录；店长、款期类型、国家过滤分别和源记录集合核对。最新六组样本中，主要客户与付款异常有客户记录，其余三板块标记为无样本 |
| 主要客户 | 上周或上上周日均单量至少一周大于 0；按上周日均单量降序 |
| 销量下降 | 上上周大于 0、上周低于上上周、下降比例严格大于 15% |
| 新增与回访判断 | 单元规则验证合作开始日期边界、老客户新店铺条件和上上周回访只看合作开始日期 |
| 付款异常候选账单 | 账单类型 0；状态 0、1、3；应收日期不晚于周报截止日；空应收日期保留；客户编号和客户 ID 与周报行一致 |
| 账单来源核对 | 对最新周报中每组每个付款异常客户读取源账单；同币种客户逐账核对已付未到账、实际未付、应收货款、款期内外、已发货和未发货金额及待付款日期。源应收、已收、已付未到账、平账字段齐全时，按当前公式独立重算实际未付，并检查发货金额边界及金额闭合 |
| 多币种 | 周报同一客户仍为一行；每张账单先按账单币种换算到客户报表币种再汇总。只有取得逐账历史汇率及足够精度时才做金额断言；周报内部金额等式仍独立检查 |
| 配齐比例 | 按已提供的源 SQL，以 `order_status IN ('0','1','2','5','7','8','10')` 选择订单，不按 `deliveryStatus=0`；存在任一 `quantity > COALESCE(lock_stock_qty, 0)` 明细即算缺货；按完整订单数/纳入订单数计算。自动化使用订单列表的 `outStockMark`（`0`=未缺货、`1`=缺货）核对；空值或未知值报告 `SOURCE_INCOMPLETE`。明细级 `deficitFlag` 与订单级缺货判断不等价 |
| 工作计划权限 | 管理员和业务经理/组长可切换填写人并发起对应计划查询；业务员只能选择自己。组长慢速用例保留本人默认填写人，不切换为组员，验证可编辑、真实写接口成功、重载回显、Ctrl+F 命中、管理员查看和恢复原文 |
| 多角色页面回归 | 管理员、业务经理/组长、业务员均检查正式 Tab、客户搜索控件、付款异常金额列、Ctrl+F；角色权限用对应独立凭证验证 |
| Ctrl+F | 普通角色回归用真实快捷键抽查各有数据板块的客户编号；独立慢速管理员回归遍历最新六组周报的全部源客户编号，并检索当前页已渲染的客户文本值；如果当前填写人的计划文本非空，也将其纳入搜索，完整来源客户号核验已纳入定时源账单审计 CI |
| 数字搜索条件 | 慢速手动用例点击搜索后重载页面验证数字回显，并恢复原阈值 |
| 更新按钮 | 慢速手动用例验证“更新周报”和“更新付款异常客户信息”分别使用预期 PUT 接口；付款异常更新后，断言非付款异常客户集合保持不变；若共享周报不在服务端允许刷新周期，会记录为跳过且不判定成功写入 |
| 数据安全 | 普通 CI 只读共享周报；慢速手动用例需单独授权。工作计划和数字条件用例恢复原值；刷新按钮在服务端允许的周期内会更新 TEST 六组共享周报，不进入普通 CI |
| API 客户端 | 单元测试覆盖源账单多页读取、周报截止日参数、分页上限、无效 ID 和错误响应脱敏 |

## 覆盖边界

- CI 只读共享周报；目前没有归本次 `run_id` 所有且可安全清理的周报/客户/账单夹具。共享数据写入只在单独授权的慢速 TEST 回归中执行。
- 最新周期缺少样本时报告 `NO_SAMPLE`，不据空表判筛选通过。历史周期样本只验证搜索行为，不能替代最新周期的业务数据。
- 付款信用相邻周相同值不新增日志是已确认规则；值发生改变时的同步链路是独立断言，不能用同值结果代替。
- 多币种金额只在取得足够精度的历史汇率后逐账核对；缺少汇率时保留为未验证，不以内部金额等式代替源账单核对。

## 手工复算口径

按同一客户、期间和筛选范围逐单计算后汇总。当前 weekly_business_report_checks.py 的 actual_unpaid_amount 使用
actualUnpaid = max(receivableAmount - receivedAmount - paidButNotReceive - balanceAmount, 0)。
应收 100、已收 60、已付未到账 10、余额 5 时实际未收 25。若余额为 40，该单按 0 计。原始字段缺失或空时函数回退到 unpaid，此时不能声称已独立重算。
未发货订单配齐比例按百分数用 Decimal 的 ROUND_HALF_UP 取整，12.5% 对应 13%。没有未发货订单时应为空，不能当成 0%。参见 test_weekly_business_report_1003838.py。需求调整时先确认口径再修改断言。
