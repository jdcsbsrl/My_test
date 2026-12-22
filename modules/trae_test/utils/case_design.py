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


def impact_queries(text):
    """只产生调查方向，不把推测当成业务规则。"""
    groups = [
        ("设置|配置|开关|启用|禁用", ["默认值 存量数据", "配置变更日志", "配置导出", "生效时间 店铺隔离"]),
        ("店铺", ["销售店铺操作日志", "销售店铺导出"]),
        ("拉取|同步|获取|Shopify|平台订单", ["平台订单拉取", "重新同步 覆盖 幂等", "来源字段 特殊值"]),
        ("属性|SKU|商品匹配", ["销售订单 SKU 属性", "订单详情", "销售订单导出", "商品匹配 单SKU 多SKU"]),
        ("POD", ["POD 属性", "销售订单导出 POD 属性1至4", "POD 按钮 平台备注", "POD 单SKU 多SKU 属性分配"]),
        ("字段|列表|报表", ["筛选 排序 空值", "导出 字段权限"]),
        ("金额|费用|价格", ["汇率 精度 舍入", "退款 报表 对账"]),
        ("库存|占用", ["可用库存 释放", "库存流水 出入库"]),
        ("状态|审批", ["状态流转 撤销", "操作权限 批量 关联单据"]),
    ]
    return list(dict.fromkeys(q for pattern, queries in groups if re.search(pattern, text, re.I) for q in queries))


def design_prompt(query: str) -> str:
    pool = design_scenarios(query)
    lines = [
        "先设计场景再写用例。以下为待核实的设计方向，不是已知业务规则。",
        "合并同操作可同时验证的样本，独立结果分开，前置条件仅写必要依赖，无则留空。",
        "至少一个明确操作和一个可观察预期，不按分点数量凑字。",
        "另附 _runtime_method_evidence 对象，以实际采用的方法名为键，以步骤或预期中的原文片段为值。",
    ]
    probes_to_check = impact_queries(query)
    if probes_to_check:
        lines.append("关联调查方向（先核实数据来源与消费方，禁止直接当成预期）：" + "、".join(probes_to_check))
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


def investigate(text, retriever):
    """限定两轮，只回传可追溯线索，匹配本身不代表规则适用。"""
    topics = impact_queries(text)
    numbers = re.findall(r"(?<!\d)\d{7}(?!\d)", text)
    objects = re.findall(
        r"POD|Shopify|销售店铺|订单属性|库存|金额|审批|SKU|商品销量报表|销售报表|销售订单|采购单|供应商|采购补货",
        text,
        re.I,
    )
    if "销售与商品销量报表" in text:
        objects.append("销售报表")
    if not objects:
        objects = [
            word.strip()
            for word in re.split(r"新增|增加|调整|修改|支持|设置|优化|[，。、\s\d]+", text)
            if len(word.strip()) >= 2
        ]
    seeds = list(dict.fromkeys(numbers[:1] + objects))[:5] or [text[:40]]
    found, counts, triggers = {}, {}, {}
    tags = "导出 日志 按钮 平台备注 匹配 分配 同步 流水 退款 WMS POD 审批 库存 金额 SKU 拉取 属性 配置 开关 列表 平台订单 状态 价格 费用 Shopify 获取 启用 设置 字段 店铺 报表 占用 禁用".split()

    def search(term, expand=False):
        if term in found:
            return
        hits = retriever.search_business_rules(term)
        candidates = []
        for r in hits:
            status = r.get("lifecycle_status", "unknown")
            meta = {
                k: r[k]
                for k in (
                    "rule_id",
                    "id",
                    "file",
                    "file_id",
                    "file_title",
                    "module",
                    "source_file",
                    "revision",
                    "lifecycle_status",
                    "status_source",
                    "title",
                    "name",
                )
                if k in r
            }
            body = " ".join(str(x) for k, x in r.items() if k not in meta and k != "status") or str(
                r.get("title") or r.get("name") or ""
            )
            source = " ".join((str(r.get("title", "")), str(r.get("name", "")), body))
            signals = [k for k in tags if k.lower() in source.lower()]
            usable = status in ("active", "legacy", "unknown")
            if expand and usable:
                for k in signals:
                    triggers.setdefault(k, []).append([term, meta.get("file_id"), meta.get("rule_id", meta.get("id"))])
            pos = body.find(term)
            if pos < 0:
                pos = next((body.find(k) for k in signals if k in body), 0)
            start = max(0, pos - 60)
            meta.update(
                规则摘要=("…" if start else "") + body[start : start + 220] + ("…" if len(body) > start + 220 else ""),
                关联词=signals,
                用途="核实适用性" if status == "active" else "仅调查，不作验收依据" if usable else "历史参考，不扩展",
            )
            candidates.append((meta, set(signals), status))
        chosen = []
        seen = set()
        while candidates and len(chosen) < 8:
            best = max(
                range(len(candidates)),
                key=lambda i: (
                    candidates[i][2] in ("active", "legacy", "unknown"),
                    len(candidates[i][1] - seen),
                    candidates[i][2] == "active",
                ),
            )
            meta, signals, _ = candidates.pop(best)
            chosen.append(meta)
            seen.update(signals)
        counts[term] = dict(
            命中=len(hits), 现行=sum(x.get("lifecycle_status") == "active" for x in hits), 展示=len(chosen)
        )
        found[term] = chosen

    for term in seeds:
        search(term, True)
    directions = list(dict.fromkeys(topics + impact_queries(" ".join(triggers))))
    for term in ("导出", "日志", "按钮", "平台备注", "匹配", "分配", "同步", "流水", "退款", "WMS", "POD"):
        if term in triggers or any(term in x for x in directions):
            search(term)
    return {
        "调查方向": directions,
        "检索线索": found,
        "统计": counts,
        "扩展依据": {k: v[:4] for k, v in triggers.items()},
        "首轮状态": "存在现行规则，需核实适用范围" if any(counts[k]["现行"] for k in seeds) else "未发现现行规则",
        "提示": "非现行规则仅用于追查。展示为节选，缺少证据不判通过。",
    }
