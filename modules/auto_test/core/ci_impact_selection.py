"""Read-only CI impact planning from explicitly supplied dependency evidence."""

import json
import re
from collections.abc import Mapping, Sequence
from pathlib import PurePosixPath


def load_impact_json(text: str):
    """Reject duplicate keys at every depth before dependency evidence is interpreted."""

    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Duplicate JSON key: {key}")
            result[key] = value
        return result

    def reject_constant(value):
        raise ValueError(f"Invalid JSON constant: {value}")

    return json.loads(text, object_pairs_hook=unique_object, parse_constant=reject_constant)


def _repository_path(value: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError("Invalid repository path")
    value = value.replace("\\", "/")
    path = PurePosixPath(value)
    if path.is_absolute() or re.match(r"^[A-Za-z]:", value) or ".." in path.parts or str(path) == ".":
        raise ValueError("Invalid repository path")
    return str(path)


def plan_ci_impact(cases: Sequence[Mapping], dependencies: Mapping, changes: Sequence[str]) -> dict:
    """Explain selection without running tests or changing registered cases.

    A missing dependency entry means unknown. An empty list means a known leaf.
    Unknown cases require offline review and cannot be excluded as unaffected.
    """
    changed = {_repository_path(path) for path in changes}
    graph = {}
    for path, children in dependencies.items():
        if not isinstance(children, (list, tuple)):
            raise ValueError("Invalid dependency list")
        normalized = _repository_path(path)
        if normalized in graph:
            raise ValueError("Duplicate dependency path")
        graph[normalized] = {_repository_path(child) for child in children}
    unmodeled_changes = changed - graph.keys()
    selected, excluded, offline, dependency_status = {}, {}, set(), {}
    seen = set()
    for case in cases:
        if not isinstance(case, Mapping) or not isinstance(case.get("content", {}), Mapping):
            raise ValueError("Invalid case record")
        case_id = case.get("case_id")
        if not isinstance(case_id, str) or not case_id.strip():
            raise ValueError("Missing case ID")
        if case_id in seen:
            raise ValueError("Duplicate case ID")
        seen.add(case_id)
        script = case.get("script_id")
        priority = (case.get("content") or {}).get("优先级")
        pending = [_repository_path(script.split("::", 1)[0])] if isinstance(script, str) and script else []
        # A changed file absent from the graph may be a shared fixture or configuration.
        visited, unknown = set(), bool(unmodeled_changes)
        if not pending:
            unknown = True
        while pending:
            path = pending.pop()
            if path in visited:
                continue
            visited.add(path)
            if path not in graph:
                unknown = True
            else:
                pending.extend(graph[path] - visited)
        dependency_status[case_id] = "unknown" if unknown else "complete"
        if changed and unknown:
            offline.add(case_id)
        if not changed:
            excluded[case_id] = "no_changes"
        elif priority == "P0":
            selected[case_id] = "required_p0"
            if unknown:
                offline.add(case_id)
        elif priority not in {"P1", "P2"}:
            offline.add(case_id)
        elif visited & changed:
            selected[case_id] = "dependency_changed"
        elif unknown:
            offline.add(case_id)
        else:
            excluded[case_id] = "no_changed_dependency"
    return {
        "selected": dict(sorted(selected.items())),
        "excluded": dict(sorted(excluded.items())),
        "offline_review": sorted(offline),
        "dependency_status": dict(sorted(dependency_status.items())),
        "unmodeled_changes": sorted(unmodeled_changes),
    }
