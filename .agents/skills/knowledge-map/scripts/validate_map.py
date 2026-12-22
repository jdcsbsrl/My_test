"""Validate local map documents and their optional impact report and view."""

import argparse
import json
from pathlib import Path


def validate(document, impact=None, view=None):
    errors = []

    def require(condition, message):
        if not condition:
            errors.append(message)

    def index(rows, name):
        result = {}
        if not isinstance(rows, list):
            errors.append(f"{name} must be a list")
            return result
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"]:
                errors.append(f"{name} requires nonempty string IDs")
                continue
            require(row["id"] not in result, f"duplicate {name} ID {row['id']}")
            result[row["id"]] = row
        return result

    if not isinstance(document, dict):
        return ["map must be an object"]
    require(document.get("schema_version") == "1.0", "unsupported schema_version")
    require(bool(document.get("map_id")), "map_id required")
    require(isinstance(document.get("scope"), dict) and bool(document["scope"].get("topic")), "scope.topic required")
    nodes = index(document.get("nodes"), "nodes")
    assertions = index(document.get("assertions"), "assertions")
    evidence = index(document.get("evidence"), "evidence")

    def refs(values, collection, label):
        if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
            errors.append(f"{label} must be an ID list")
            return []
        for value in values:
            require(value in collection, f"{label}: missing {value}")
        return values

    for key, node in nodes.items():
        require(bool(node.get("type")) and bool(node.get("name")), f"{key}: type and name required")
    types = {"requirement", "user_confirmation", "knowledge_base", "implementation", "test_execution"}
    for key, item in evidence.items():
        require(
            item.get("type") in types and bool(item.get("source_ref")) and bool(item.get("summary")),
            f"{key}: invalid evidence",
        )
    for key, item in assertions.items():
        for field in ("subject", "object"):
            require(isinstance(item.get(field), str) and item[field] in nodes, f"{key}: invalid {field}")
        require(bool(item.get("relation")) and bool(item.get("claim")), f"{key}: relation and claim required")
        require(isinstance(item.get("conditions"), dict), f"{key}: conditions must be an object")
        require(item.get("status") in ("confirmed", "candidate", "unknown", "conflicting"), f"{key}: invalid status")
        ids = refs(item.get("evidence_ids"), evidence, key)
        if item.get("status") == "confirmed":
            require(bool(ids), f"{key}: confirmed requires evidence")
        if item.get("status") == "candidate":
            require(bool(item.get("derivation")), f"{key}: candidate requires derivation")

    for name in ("conflicts", "open_questions", "test_results"):
        rows = document.get(name, [] if name == "test_results" else None)
        if not isinstance(rows, list):
            errors.append(f"{name} must be a list")
            continue
        for row in rows:
            if not isinstance(row, dict):
                errors.append(f"{name}: expected object")
                continue
            if name == "conflicts":
                refs(row.get("assertion_ids"), assertions, name)
                require(bool(row.get("reason")), "conflict reason required")
            elif name == "open_questions":
                require(bool(row.get("question")) and bool(row.get("verification_action")), "incomplete question")
            else:
                aid = row.get("assertion_id")
                require(isinstance(aid, str) and aid in assertions, "test result: invalid assertion")
                require(row.get("environment") in ("test", "uat"), "test result: invalid environment")
                require(row.get("result") in ("pass", "fail", "partial", "not_run"), "test result: invalid result")
                eid = row.get("evidence_id")
                if row.get("result") in ("pass", "fail", "partial"):
                    ev = evidence.get(eid, {}) if isinstance(eid, str) else {}
                    require(
                        ev.get("type") == "test_execution" and ev.get("environment") == row.get("environment"),
                        "test result requires execution evidence in the same environment",
                    )
                elif eid is not None:
                    require(isinstance(eid, str) and eid in evidence, "test result: invalid evidence")

    if impact is not None:
        if not isinstance(impact, dict):
            return errors + ["impact must be an object"]
        require(bool(impact.get("analysis_id")), "analysis_id required")
        require(impact.get("source_map_id") == document.get("map_id"), "impact map mismatch")
        change = impact.get("change")
        change = change if isinstance(change, dict) else {}
        require(
            isinstance(change.get("target"), str)
            and change["target"] in nodes
            and bool(change.get("type"))
            and bool(change.get("description")),
            "invalid change",
        )
        rows = impact.get("impacts")
        if not isinstance(rows, list):
            errors.append("impacts must be a list")
            rows = []
        for row in rows:
            if not isinstance(row, dict):
                errors.append("impact entry must be an object")
                continue
            require(isinstance(row.get("target"), str) and row["target"] in nodes, "invalid impact target")
            status = row.get("status")
            require(
                status
                in (
                    "confirmed_impact",
                    "candidate_impact",
                    "blocked_by_unknown",
                    "conflicting",
                    "not_impact",
                    "unknown",
                ),
                "invalid impact status",
            )
            require(
                bool(row.get("reason")) and isinstance(row.get("conditions"), dict),
                "impact reason and conditions required",
            )
            ids = refs(row.get("evidence_ids"), evidence, "impact evidence")
            path = refs(row.get("path"), assertions, "impact path")
            if status in ("confirmed_impact", "not_impact"):
                require(bool(ids), "confirmed or excluded impact requires evidence")
            if status in ("blocked_by_unknown", "unknown"):
                require(bool(row.get("verification_action")), "unknown impact requires verification_action")
            if status == "confirmed_impact":
                require(
                    all(assertions[p].get("status") == "confirmed" for p in path if p in assertions),
                    "confirmed impact cannot use unconfirmed assertions",
                )
            current = change.get("target")
            for aid in path:
                edge = assertions.get(aid, {})
                a, b = edge.get("subject"), edge.get("object")
                if current == a:
                    current = b
                elif current == b:
                    current = a
                else:
                    errors.append("disconnected impact path")
                    break
            if path:
                require(current == row.get("target"), "impact path does not reach target")

    if view is not None:
        if not isinstance(view, dict):
            return errors + ["view must be an object"]
        require(view.get("source_map_id") == document.get("map_id"), "view map mismatch")
        require(
            view.get("view_type") in ("relationships", "impact_map", "decision_table", "test_matrix"),
            "invalid view_type",
        )
        refs(view.get("focus_nodes"), nodes, "view focus")
        require(isinstance(view.get("show_evidence"), bool), "show_evidence must be boolean")
        if view.get("view_type") == "impact_map":
            require(
                isinstance(impact, dict)
                and view.get("source_analysis_id") == impact.get("analysis_id")
                and bool(view.get("source_analysis_id")),
                "view analysis mismatch",
            )
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--map", required=True, type=Path)
    parser.add_argument("--impact", type=Path)
    parser.add_argument("--view", type=Path)
    args = parser.parse_args()
    try:

        def load(path):
            return json.loads(path.read_text(encoding="utf-8")) if path else None

        errors = validate(load(args.map), load(args.impact), load(args.view))
    except (OSError, ValueError, TypeError) as exc:
        errors = [str(exc)]
    print(json.dumps({"valid": not errors, "errors": errors}, ensure_ascii=False))
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
