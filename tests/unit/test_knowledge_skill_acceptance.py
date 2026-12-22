"""Offline acceptance contracts for the two project knowledge skills."""

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "fixtures/knowledge_map"


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


validator = load_module("map_validator", ROOT / ".agents/skills/knowledge-map/scripts/validate_map.py")
renderer = load_module("impact_renderer", ROOT / ".agents/skills/knowledge-visualizer/scripts/render_impact_view.py")
matrix = load_module("matrix_renderer", ROOT / ".agents/skills/knowledge-visualizer/scripts/render_test_matrix.py")


def case(name):
    return json.loads((FIXTURES / (name + "_acceptance.json")).read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", ["dot_mapping", "sales_report", "bulk_notes"])
def test_map_to_impact_view_handoff(name):
    data = case(name)
    assert validator.validate(data["map"], data["impact"], data["view"]) == []
    output = renderer.render(data["map"], data["impact"], data["view"])
    assert "flowchart LR" in output and data["impact"]["analysis_id"] in output
    for row in data["impact"]["impacts"]:
        assert row["status"] in output
        for aid in row["path"]:
            assert aid in output
    assert "TEST" in matrix.render(data["map"])


def test_user_confirmation_stays_separate_from_execution():
    data = case("dot_mapping")
    output = matrix.render(data["map"])
    pending = next(line for line in output.splitlines() if "a.pending" in line)
    assert "未验证" in pending and "e.user" in pending and "通过" not in pending


def test_manager_and_api_uncertainty_survive_handoff():
    for name in ("sales_report", "bulk_notes"):
        data = case(name)
        output = renderer.render(data["map"], data["impact"], data["view"])
        assert "blocked_by_unknown" in output and "查证动作" in output


def test_impact_filters_and_escape():
    data = case("dot_mapping")
    data["view"]["filters"] = {"status": ["confirmed_impact"]}
    data["map"]["nodes"][0]["name"] = '<script>|"'
    output = renderer.render(data["map"], data["impact"], data["view"])
    assert "隐藏 1 项" in output and "&lt;script&gt;" in output and "<script>" not in output
    data["view"]["filters"] = {"unsupported": ["x"]}
    with pytest.raises(ValueError, match="unsupported"):
        renderer.render(data["map"], data["impact"], data["view"])


def test_mismatched_analysis_and_unconfirmed_path_are_rejected():
    data = case("sales_report")
    data["view"]["source_analysis_id"] = "wrong"
    with pytest.raises(ValueError, match="analysis mismatch"):
        renderer.render(data["map"], data["impact"], data["view"])
    data = case("sales_report")
    data["impact"]["impacts"][1]["status"] = "confirmed_impact"
    with pytest.raises(ValueError, match="unconfirmed assertions"):
        renderer.render(data["map"], data["impact"], data["view"])


def test_bulk_note_ui_and_api_are_separate():
    data = case("bulk_notes")
    assertions = {a["id"]: a for a in data["map"]["assertions"]}
    assert assertions["a.clear"]["status"] == "confirmed"
    assert assertions["a.binding"]["status"] == "candidate"
    results = {(r["environment"], r["result"]) for r in data["map"]["test_results"]}
    assert results == {("test", "pass"), ("uat", "partial")}
