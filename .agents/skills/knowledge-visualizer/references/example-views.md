# 模拟视图示例

来源为 `fixtures/knowledge_map/sales_order_attribute.json`、
`sales_order_impact.json` 和 `sales_order_view.json`。内容仅用于离线演示。

## 此次变更影响

```mermaid
flowchart LR
    F[商品属性展示变更] -->|确认影响 a.detail| D[订单详情]
    F -.->|待查映射 a.export| E[订单导出]
```

| 对象 | 结论 | 依据或后续动作 |
|---|---|---|
| 订单详情 | 确认影响 | e.req 明确指定详情展示 |
| 订单导出 | 待核实 | a.export 为候选，检查导出模板 |

箭头表示此次影响调查方向，断言方向见原地图。

## 测试证据矩阵

来源为 `subaccount_permission.json`。只有 UAT 未执行记录，TEST 没有执行记录。

| 断言 | TEST | UAT |
|---|---|---|
| a.permission | 未验证 | 未执行 |
