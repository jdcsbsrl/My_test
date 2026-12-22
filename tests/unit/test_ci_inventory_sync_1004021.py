from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW_PATH = ROOT / ".github" / "workflows" / "ci-cd.yml"


def _workflow() -> dict:
    return yaml.load(WORKFLOW_PATH.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


def test_requirement_1004021_is_excluded_from_ci() -> None:
    workflow = _workflow()
    inventory_job = workflow["jobs"]["inventory-tests"]

    assert inventory_job["env"]["TEST_USERNAME"] == "${{ secrets.LEADER_USERNAME }}"
    assert inventory_job["env"]["TEST_PASSWORD"] == "${{ secrets.LEADER_PASSWORD }}"
    assert all("1004021" not in entry["test_files"] for entry in inventory_job["strategy"]["matrix"]["include"])


def test_order_matrix_preflight_and_business_unit_tests_are_excluded() -> None:
    workflow = _workflow()
    dispatch_inputs = workflow["on"]["workflow_dispatch"]["inputs"]
    inventory_steps = workflow["jobs"]["inventory-tests"]["steps"]
    assert "run_inventory_sync_1004021_order_matrix" not in dispatch_inputs
    assert all("test_inventory_sync_order_matrix_1004021.py" not in step.get("run", "") for step in inventory_steps)
    unit_steps = workflow["jobs"]["unit-tests"]["steps"]
    unit = next(step["run"] for step in unit_steps if step.get("name") == "Run unit tests")
    assert "--ignore=tests/unit/test_inventory_sync_calculator_1004021.py" in unit
    assert "--ignore=tests/unit/test_inventory_sync_order_api_1004021.py" in unit
