"""Offline contract checks for the project knowledge skills."""

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "fixtures" / "knowledge_map"
VALIDATOR = ROOT / ".agents" / "skills" / "knowledge-map" / "scripts" / "validate_map.py"
spec = importlib.util.spec_from_file_location("knowledge_map_validator", VALIDATOR)
validator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(validator)


def load(name):
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "name",
    [
        "sales_order_attribute",
        "purchase_replenishment",
        "subaccount_permission",
        "conflicting_evidence",
    ],
)
def test_simulated_maps_are_valid(name):
    assert validator.validate(load(name)) == []


def test_sales_impact_and_view_share_source():
    assert validator.validate(load("sales_order_attribute"), load("sales_order_impact"), load("sales_order_view")) == []


def test_confirmed_assertion_requires_real_evidence_reference():
    document = load("sales_order_attribute")
    document["assertions"][0]["evidence_ids"] = ["missing"]
    assert any("missing missing" in error for error in validator.validate(document))
    document["assertions"][0]["evidence_ids"] = []
    assert any("confirmed requires evidence" in error for error in validator.validate(document))


def test_candidate_path_cannot_be_confirmed_impact():
    impact = load("sales_order_impact")
    impact["impacts"][1]["status"] = "confirmed_impact"
    impact["impacts"][1]["evidence_ids"] = ["e.req"]
    errors = validator.validate(load("sales_order_attribute"), impact)
    assert any("unconfirmed assertions" in error for error in errors)


def test_plan_or_other_environment_cannot_prove_pass():
    document = load("subaccount_permission")
    document["test_results"][0].update(result="pass", evidence_id="e.rule")
    assert any("execution evidence" in error for error in validator.validate(document))
    document["evidence"].append(
        {
            "id": "e.test",
            "type": "test_execution",
            "environment": "test",
            "source_ref": "模拟执行",
            "summary": "TEST 通过",
        }
    )
    document["test_results"][0]["evidence_id"] = "e.test"
    assert any("same environment" in error for error in validator.validate(document))
    document["test_results"][0]["environment"] = "test"
    assert validator.validate(document) == []


def test_view_rejects_mismatched_analysis_and_unknown_focus():
    view = load("sales_order_view")
    view.update(source_analysis_id="other", focus_nodes=["missing"])
    errors = validator.validate(load("sales_order_attribute"), load("sales_order_impact"), view)
    assert any("view analysis mismatch" in error for error in errors)
    assert any("view focus" in error for error in errors)


def test_disconnected_impact_path_is_rejected():
    impact = load("sales_order_impact")
    impact["impacts"][0]["path"] = ["a.detail", "a.export", "a.detail"]
    errors = validator.validate(load("sales_order_attribute"), impact)
    assert any("disconnected" in error for error in errors)
