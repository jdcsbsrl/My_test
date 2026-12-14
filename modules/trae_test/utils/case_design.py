"""生成前的场景池和运行时追踪。设计提示不构成业务预期。"""

import re

METHODS = (
    ("等价类", "输入|查询|筛选|导入|必填|格式|整数", "有效类、无效类、空值分别如何处理"),
    ("边界值", "区间|上下限|最[大小]|长度|范围|大于|小于|非负|阈值", "取界内、等于边界、界外，检查端点包含关系"),
    ("判定表", "同时|或者|满足|优先|配置|条件|且|否则", "列出可行条件组合、冲突和各自结果"),
    ("状态迁移", "状态|审批|审核|取消|撤回|作废|回滚", "逐条检查起点、动作、终点、禁止迁移与重复操作"),
    ("权限矩阵", "角色|权限|可见|隔离", "按角色、操作和数据归属交叉检查"),
    ("两两组合", "多条件|组合查询|多因素|联动", "排除无效组合后覆盖因素对，单独保留高风险组合"),
    ("数据对账", "金额|销量|库存|报表|统计|导出|补货|计算", "按相同口径对照独立来源、明细、汇总与导出"),
    ("错误推测", "重复|并发|批量|导入|重试|异常|修复", "核查重复、部分失败与已知缺陷触发条件"),
)


def design_scenarios(requirement: str) -> list[dict]:
    """按原始编号或独立分句提取规则，保留来源，不拆小数和行内数据。"""
    chunks = re.split(r"\n(?=[ \t]*\d+(?:[、）)]|[.．](?!\d)))", requirement.strip())
    chunks = [s.strip() for s in chunks if s.strip()]
    if len(chunks) > 1 and chunks[0].endswith(("：", ":")):
        chunks.pop(0)
    if len(chunks) == 1:
        chunks = [s.strip() for s in re.split(r"[；;。\n]+", chunks[0]) if s.strip()]
    pool = []
    for index, text in enumerate(dict.fromkeys(chunks or [requirement]), 1):
        methods = {"场景法": "验证明确的操作及其业务结果"}
        methods.update({name: probe for name, pattern, probe in METHODS if re.search(pattern, text)})
        probes = []
        if "边界值" in methods and re.search("区间|上下限|最小.*最大", text):
            probes.extend(["仅下限", "仅上限", "上下限相等", "下限大于上限", "两端点及相邻值"])
        if "非负整数" in text:
            probes.extend(["零", "正整数", "负数", "小数", "非数字"])
        if "状态迁移" in methods:
            probes.extend(["允许的状态变更", "禁止的状态变更", "同一动作重复执行"])
        if "数据对账" in methods:
            probes.append("相同筛选范围下核对独立来源")
        pool.append({"id": f"R{index}", "source": text, "methods": methods, "probes": probes})
    return pool


def design_prompt(query: str) -> str:
    pool = design_scenarios(query)
    lines = [
        "先设计场景再写用例。以下为待核实的设计方向，不是已知业务规则。",
        "合并同操作可同时验证的样本，独立结果分开，前置条件仅写必要依赖，无则留空。",
        "至少一个明确操作和一个可观察预期，不按分点数量凑字。",
        "另附 _runtime_method_evidence 对象，以实际采用的方法名为键，以步骤或预期中的原文片段为值。",
    ]
    if len(pool) > 1:
        lines.append("每项另附 _runtime_scenario_ids 字符串数组，列出该用例实际验证的规则编号。")
    for rule in pool:
        probes = "；".join(f"{k}：{v}" for k, v in rule["methods"].items())
        lines.append(f"{rule['id']} {rule['source']} → {probes}。待核实样本：{'、'.join(rule['probes'])}")
    return "\n".join(lines)


def _normalized(text):
    # 保留负号、小数点、比较符和标识符，避免改变业务值。
    # 数字之间的分隔符不能删除，例如 1、2 不能合成 12。
    parts = re.split(r'([“”‘’「」『』"\s]+)', str(text))
    for i in range(1, len(parts), 2):
        neighbors = parts[i - 1][-1:] + parts[i + 1][:1]
        keep = len(neighbors) == 2 and neighbors.isascii() and neighbors.isalnum()
        if not keep:
            parts[i] = ""
    return "".join(parts)


def _legacy_links(pool, draft):
    """仅接受完整规则或可直接拆成动作和结果的原文。"""
    step, expected = (_normalized(draft.get(k, "")) for k in ("用例步骤", "预期结果"))
    if not step or not expected:
        return []
    step = re.sub(r"^(?:[（(]\d+[）)]|\d+[.、)）])", "", step)
    action = step.removeprefix("点击").removesuffix("按钮")
    actions = {value for value in (step, action) if len(value) >= 2}
    outcomes = {expected}
    for verb in ("清空", "恢复", "关闭", "隐藏", "显示"):
        if expected.endswith(verb) and not expected[: -len(verb)].endswith(("不", "未", "禁止", "无法")):
            outcomes.add(verb + expected[: -len(verb)])
    phrases = {a + b for a in actions for b in outcomes if len(b) >= 2}
    matches = []
    for rule in pool:
        source = re.sub(r"^\s*\d+[.、)）]\s*", "", rule["source"])
        if _normalized(source) in phrases:
            matches.append(rule["id"])
    return matches if len(matches) == 1 else []


def trace_design(pool: list[dict], drafts: list[dict]) -> dict:
    """先修复确定的格式差异，再独立核对规则覆盖与方法证据。"""
    links = {rule["id"]: [] for rule in pool}
    errors, reviews, evidence, warnings = [], [], [], []
    for index, draft in enumerate(drafts, 1):
        ids = draft.get("_runtime_scenario_ids")
        if not ids:
            ids = list(links) if len(pool) == 1 else _legacy_links(pool, draft)
            if len(pool) == 1:
                warnings.append(f"第{index}条按单规则默认关联 {ids[0]}，请核对操作和预期")
            if len(pool) > 1 and ids:
                warnings.append(f"第{index}条按操作和预期补齐 {ids[0]}，请复核")
        if isinstance(ids, str):
            ids = [ids]
        if isinstance(ids, list):
            ids = [i.strip().upper() if isinstance(i, str) else "" for i in ids]
        if not isinstance(ids, list) or not ids or any(i not in links for i in ids):
            options = "；".join(f"{r['id']} {r['source'][:50]}" for r in pool)
            warnings.append(f"第{index}条规则映射未确认，不计覆盖，请按场景池补齐 _runtime_scenario_ids：{options}")
        else:
            for rule_id in dict.fromkeys(ids):
                links[rule_id].append(index)
        claimed = draft.get("_runtime_method_evidence", {})
        if not isinstance(claimed, dict):
            warnings.append(f"第{index}条设计方法证据格式无效，未计入")
            continue
        sources = [str(draft.get(k, "")) for k in ("用例步骤", "预期结果")]
        normalized = [(_normalized(raw), raw) for raw in sources]
        for method, quote in claimed.items():
            needle = _normalized(quote) if isinstance(quote, str) else ""
            match = None
            for text, raw in normalized:
                if needle and re.search(r"(?<![0-9.<>+=-])" + re.escape(needle) + r"(?![0-9.])", text):
                    match = raw
                    break
            if not match:
                warnings.append(f"第{index}条{method}佐证未核实，不计入方法覆盖")
                continue
            evidence.append(
                {
                    "case": index,
                    "method": method,
                    "quote": quote,
                    "matched": quote if quote in match else match,
                    "normalized": quote not in match,
                }
            )
    for rule in pool:
        indices = links[rule["id"]]
        if not indices:
            errors.append(f"{rule['id']} 未覆盖：{rule['source']}")
        elif len(indices) <= 2 and len(rule["methods"]) >= 3:
            reviews.append(f"{rule['id']} 仅关联{len(indices)}条，请复核适用方法及合并样本，不按数量补写")
    return {
        "pool": pool,
        "case_indices": links,
        "method_evidence": evidence,
        "gaps": errors,
        "review": reviews,
        "warnings": warnings,
        "missing_ids": [key for key, indices in links.items() if not indices],
    }
