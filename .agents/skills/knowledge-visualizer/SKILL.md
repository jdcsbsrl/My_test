---
name: knowledge-visualizer
description: >-
  将 test_erp 的知识地图、影响报告和验证证据转换为问题驱动的关系图、
  影响图、规则决策表或测试矩阵。用户要求把已有影响范围画出来、展示规则
  条件或对比 TEST/UAT 证据时使用。
---

# ERP 知识可视化

根据用户要理解的问题选择视图，确保展示内容可回溯到已有断言和证据。
遵守根 AGENTS.md。使用 [共享契约](../knowledge-map/references/map-contract.md)。

## 工作方式

1. 读取已有 MapDocument，影响视图另需 ImpactReport。根据问题自动形成
   ViewSpec，无需用户手工填写。缺少业务依据时交由知识地图调查。
2. 按 [视图选择](references/view-selection.md) 确定图表，按
   [展示规则](references/rendering-rules.md) 处理状态、条件与来源。
3. 输出 Mermaid 或 Markdown 表格，附来源 ID 和必要限制。结构化交接时
   使用知识地图 Skill 的校验器核对引用及视图输入。
4. 对照来源复核每条展示关系、状态和过滤结果。校验通过仍需检查表达含义。

需要示范输出时参考 [模拟视图](references/example-views.md)。

测试证据矩阵可用 `scripts/render_test_matrix.py --map 地图文件` 从当前地图
重新生成 Markdown。地图变化后重新运行，保留输出的来源标识。用户确认与环境实测分列。

影响视图可用 `scripts/render_impact_view.py --map 地图文件 --impact 分析文件 --view 视图文件`
直接生成 Mermaid 和依据表。脚本校验三个输入的关联，支持关注节点、深度和状态筛选，
对不支持的筛选明确报错。箭头表示影响结论，表中保留原始路径、条件及查证动作。
其他视图按视图选择与展示规则生成。

## 边界

- 不新增业务断言，不改变影响结论或提升证据状态。
- 过滤和聚合保留来源，提示隐藏的待确认项。缺少执行记录显示未验证。
- 当前版本输出对话图表和表格。离线 HTML 如后续需要，须安全转义文本，
  并保持只读快照。
