"""Check evidence matrix rendering against local synthetic documents."""

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".agents/skills/knowledge-visualizer/scripts/render_test_matrix.py"
spec = importlib.util.spec_from_file_location("knowledge_matrix_renderer", SCRIPT)
renderer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(renderer)


def load_map(name):
    return json.loads((ROOT / "fixtures/knowledge_map" / f"{name}.json").read_text(encoding="utf-8"))


def test_manual_confirmation_does_not_become_environment_pass():
    document = load_map("subaccount_permission")
    output = renderer.render(document)
    assert "e.rule" in output
    assert "未验证" in output and "未执行" in output
    assert "通过" not in output


def test_matrix_preserves_environment_and_rejects_invalid_evidence():
    document = load_map("subaccount_permission")
    document["evidence"].append(
        {
            "id": "e.test",
            "type": "test_execution",
            "environment": "test",
            "source_ref": "synthetic",
            "summary": "模拟执行",
        }
    )
    document["test_results"].append(
        {"assertion_id": "a.permission", "environment": "test", "result": "pass", "evidence_id": "e.test"}
    )
    output = renderer.render(document)
    assert "通过 [e.test]" in output and "未执行" in output
    document["test_results"][-1]["environment"] = "uat"
    with pytest.raises(ValueError):
        renderer.render(document)


def test_matrix_escapes_table_content():
    document = load_map("sales_order_attribute")
    document["assertions"][0]["claim"] = "<script>|换行\n内容"
    output = renderer.render(document)
    assert "&lt;script&gt;&#124;换行 内容" in output
