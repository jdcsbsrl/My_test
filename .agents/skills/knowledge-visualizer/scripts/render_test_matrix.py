"""Render a validated knowledge map as a Markdown evidence matrix."""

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
    return html.escape(str(value)).replace("|", "&#124;").replace("\n", " ").replace("\r", " ").replace("`", "&#96;")


def render(document):
    """Keep manual confirmations separate from environment-specific executions."""
    errors = load_validator().validate(document)
    if errors:
        raise ValueError("; ".join(errors))
    evidence = {item["id"]: item for item in document["evidence"]}
    results = document.get("test_results", [])
    labels = {"pass": "通过", "fail": "失败", "partial": "部分验证", "not_run": "未执行"}
    lines = [f"地图 {cell(document['map_id'])}", "", "| 断言 | TEST | UAT | 用户确认 |", "|---|---|---|---|"]
    for assertion in document["assertions"]:

        def environment_result(environment):
            matches = [r for r in results if r["assertion_id"] == assertion["id"] and r["environment"] == environment]
            return (
                "、".join(
                    cell(labels[r["result"]] + (f" [{r['evidence_id']}]" if r.get("evidence_id") else ""))
                    for r in matches
                )
                or "未验证"
            )

        manual = [eid for eid in assertion["evidence_ids"] if evidence[eid]["type"] == "user_confirmation"]
        lines.append(
            "| "
            + " | ".join(
                [
                    cell(assertion["id"] + " " + assertion["claim"]),
                    environment_result("test"),
                    environment_result("uat"),
                    cell("、".join(manual)) if manual else "无记录",
                ]
            )
            + " |"
        )
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--map", required=True, type=Path)
    args = parser.parse_args()
    try:
        print(render(json.loads(args.map.read_text(encoding="utf-8-sig"))), end="")
    except (OSError, ValueError, TypeError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
