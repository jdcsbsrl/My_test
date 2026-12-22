"""Render an impact report and ViewSpec as a traceable Mermaid view."""

import argparse
import html
import importlib.util
import json
from pathlib import Path


def load_validator():
    path = Path(__file__).resolve().parents[2] / "knowledge-map" / "scripts" / "validate_map.py"
    spec = importlib.util.spec_from_file_location("knowledge_map_validator", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def cell(value):
    return (
        html.escape(str(value), quote=True)
        .replace("|", "&#124;")
        .replace("`", "&#96;")
        .replace("\n", " ")
        .replace("\r", " ")
    )


def render(document, impact, view):
    errors = load_validator().validate(document, impact, view)
    if errors:
        raise ValueError("; ".join(errors))
    if view.get("view_type") != "impact_map":
        raise ValueError("impact_map view required")
    filters = view.get("filters", {})
    if not isinstance(filters, dict) or set(filters) - {"status"}:
        raise ValueError("unsupported impact view filters")
    statuses = filters.get("status")
    allowed = {"confirmed_impact", "candidate_impact", "blocked_by_unknown", "conflicting", "not_impact", "unknown"}
    if statuses is not None and (not isinstance(statuses, list) or not all(s in allowed for s in statuses)):
        raise ValueError("invalid status filter")
    depth = view.get("depth")
    if depth is not None and (type(depth) is not int or depth < 1):
        raise ValueError("depth must be a positive integer")
    nodes = {n["id"]: n["name"] for n in document["nodes"]}
    assertions = {a["id"]: a for a in document["assertions"]}
    source = impact["change"]["target"]
    focus = set(view["focus_nodes"])
    rows = []
    for row in impact["impacts"]:
        path_nodes = {source, row["target"]}
        for aid in row["path"]:
            path_nodes.update((assertions[aid]["subject"], assertions[aid]["object"]))
        if (
            (focus and not focus.intersection(path_nodes))
            or (statuses is not None and row["status"] not in statuses)
            or (depth is not None and len(row["path"]) > depth)
        ):
            continue
        rows.append(row)
    ids = {source: "n0"}
    for row in rows:
        if row["target"] not in ids:
            ids[row["target"]] = "n" + str(len(ids))
    fence = chr(96) * 3
    lines = [fence + "mermaid", "flowchart LR"]
    lines += [f'    {nid}["{cell(nodes[key])}"]' for key, nid in ids.items()]
    for row in rows:
        arrow = "-->" if row["status"] == "confirmed_impact" else "-.->"
        lines.append(f'    n0 {arrow}|{row["status"]}| {ids[row["target"]]}')
    lines += [
        fence,
        "",
        "箭头表示本次影响结论，路径见下表。",
        f"地图 {cell(document['map_id'])}，分析 {cell(impact['analysis_id'])}，"
        f"隐藏 {len(impact['impacts']) - len(rows)} 项。",
        "",
        "| 目标 | 状态 | 路径 | 条件 | 原因 | 依据 |",
        "|---|---|---|---|---|---|",
    ]
    for row in rows:
        evidence = ", ".join(row["evidence_ids"]) if view["show_evidence"] else "已隐藏"
        condition = json.dumps(row["conditions"], ensure_ascii=False, sort_keys=True)
        values = [
            nodes[row["target"]],
            row["status"],
            ", ".join(row["path"]) or "无路径",
            condition,
            row["reason"],
            evidence or "无",
        ]
        lines.append("| " + " | ".join(cell(v) for v in values) + " |")
        if row.get("verification_action"):
            lines.append("| 查证动作 | | | | " + cell(row["verification_action"]) + " | |")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("map", "impact", "view"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    try:

        def load(path):
            return json.loads(path.read_text(encoding="utf-8-sig"))

        print(render(load(args.map), load(args.impact), load(args.view)), end="")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
