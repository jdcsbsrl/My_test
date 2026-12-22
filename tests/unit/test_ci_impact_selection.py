"""Deterministic, offline CI impact planning with synthetic dependency evidence."""

import json
import subprocess
import sys
from pathlib import Path

import pytest


def plan(cases, dependencies, changes):
    from modules.auto_test.core.ci_impact_selection import plan_ci_impact

    return plan_ci_impact(cases, dependencies, changes)


CASES = [
    {"case_id": "A", "script_id": "tests/a.py::test_a", "content": {"优先级": "P1"}},
    {"case_id": "B", "script_id": "tests/b.py::test_b", "content": {"优先级": "P0"}},
    {"case_id": "C", "script_id": "tests/c.py::test_c", "content": {"优先级": "P2"}},
]
DEPS = {
    "tests/a.py": ["src/service.py"],
    "src/service.py": ["src/model.py"],
    "src/model.py": [],
    "tests/b.py": [],
    "tests/c.py": [],
}


def test_transitive_impact_keeps_p0_and_explains_exclusions():
    result = plan(CASES, DEPS, ["src/model.py"])
    assert result["selected"] == {"A": "dependency_changed", "B": "required_p0"}
    assert result["excluded"] == {"C": "no_changed_dependency"}
    assert result["offline_review"] == []


def test_unknown_dependency_expands_offline_review():
    result = plan(CASES, {**DEPS, "src/service.py": ["src/unknown.py"]}, ["src/model.py"])
    assert "A" in result["offline_review"]
    assert result["selected"]["B"] == "required_p0"
    assert "A" not in result["excluded"]


def test_cycles_and_duplicate_case_ids_are_handled():
    result = plan(CASES, {**DEPS, "src/model.py": ["src/service.py"]}, ["src/model.py"])
    assert result["selected"]["A"] == "dependency_changed"
    with pytest.raises(ValueError, match="(?i)duplicate"):
        plan(CASES + [CASES[0]], DEPS, ["src/model.py"])


@pytest.mark.parametrize("path", ["../outside.py", "/absolute.py", "C:\\outside.py"])
def test_paths_must_remain_repository_relative(path):
    with pytest.raises(ValueError, match="path"):
        plan(CASES, DEPS, [path])


def test_missing_priority_or_script_requires_offline_review():
    cases = [
        {"case_id": "X", "script_id": "tests/a.py::test_a", "content": {}},
        {"case_id": "Y", "content": {"优先级": "P0"}},
    ]
    result = plan(cases, DEPS, ["src/model.py"])
    assert result["offline_review"] == ["X", "Y"]
    assert result["selected"] == {"Y": "required_p0"}


def test_cli_is_read_only_and_rejects_invalid_input():
    script = Path(__file__).resolve().parents[2] / "tools" / "ci_impact_plan.py"
    document = {"cases": CASES, "dependencies": DEPS, "changes": ["src/model.py"]}
    result = subprocess.run(
        [sys.executable, str(script)], input=json.dumps(document), capture_output=True, text=True, check=False
    )
    assert result.returncode == 0
    assert json.loads(result.stdout) == plan(CASES, DEPS, ["src/model.py"])
    invalid = subprocess.run([sys.executable, str(script)], input="{}", capture_output=True, text=True, check=False)
    assert invalid.returncode == 2
    assert "Invalid impact input" in invalid.stderr
