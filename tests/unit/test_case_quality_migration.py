import json
import sqlite3

import pytest

from modules.trae_test.utils.case_registry import CaseRegistry
from modules.trae_test.utils.runtime_quality import RuntimeQualitySnapshot, attach_runtime_quality
from modules.trae_test.utils.template_builder import ALL_FIELDS


def test_explicit_audited_legacy_update_creates_one_version(tmp_path):
    registry = CaseRegistry(tmp_path / "cases.sqlite3")
    case = dict.fromkeys(ALL_FIELDS, "")
    case.update({"需求ID": "REQ-1", "用例名称": "query", "质量评分": 100})
    audited = attach_runtime_quality(dict(case), RuntimeQualitySnapshot(final_score=100, final_audit_passed=True))
    case_id, version = registry.save(audited, "REQ-1")
    registry.record_execution(case_id, version, "PASS", "local report")
    # Simulate a historical version stored before runtime quality existed.
    with sqlite3.connect(registry.path) as db:
        db.execute("UPDATE cases SET content=? WHERE case_id=?", (json.dumps(case), case_id))
    with pytest.raises(ValueError, match="reason"):
        registry.save(audited, "REQ-1", case_id=case_id)
    assert registry.save(audited, "REQ-1", case_id=case_id, reason="audited migration") == (case_id, 2)
    assert registry.save(audited, "REQ-1", case_id=case_id, reason="audited migration") == (case_id, 2)
    old, new = registry.list_cases("REQ-1", active_only=False)
    assert old["active"] == 0 and old["last_status"] == "PASS"
    assert "_runtime_quality" not in old["content"]
    assert new["active"] == 1 and new["last_status"] is None
    assert new["content"]["_runtime_quality"]["final_audit_passed"] is True


def test_unaudited_legacy_update_is_rejected(tmp_path):
    registry = CaseRegistry(tmp_path / "cases.sqlite3")
    case = dict.fromkeys(ALL_FIELDS, "")
    case.update({"需求ID": "REQ-1", "用例名称": "query"})
    with pytest.raises(ValueError, match="audited"):
        registry.save(case, "REQ-1", case_id="TC-existing", reason="migration")


def test_cli_migrates_registered_case_with_offline_audit(tmp_path, monkeypatch):
    from fixtures.mock_order_scenario import candidate, REQUIREMENT_ID
    from modules.trae_test.utils import dir_validator
    from tools import case_generator_cli

    monkeypatch.setattr(dir_validator, "_load_module_hierarchy", lambda: {"销售": {"订单处理": ["销售订单"]}})
    registry = CaseRegistry(tmp_path / "cases.sqlite3")
    case = {key: candidate("basic")[key] for key in ALL_FIELDS}
    case.update({"需求ID": REQUIREMENT_ID, "优先级": "P1", "质量评分": 100, "用例状态": "正常"})
    initial = attach_runtime_quality(dict(case), RuntimeQualitySnapshot(final_score=100, final_audit_passed=True))
    case_id, _ = registry.save(initial, REQUIREMENT_ID)
    with sqlite3.connect(registry.path) as db:
        db.execute("UPDATE cases SET content=? WHERE case_id=?", (json.dumps(case), case_id))
    monkeypatch.setattr("modules.trae_test.utils.case_registry.CaseRegistry", lambda: registry)
    monkeypatch.setattr("sys.argv", ["case_generator_cli", "update", case_id, "--from-registry", "--reason", "audit"])
    assert case_generator_cli.main() == 0
    row = registry.list_cases(REQUIREMENT_ID)[0]
    assert row["version"] == 2
    assert row["content"]["_runtime_quality"]["final_audit_passed"] is True
    assert row["content"]["_runtime_quality"]["final_score"] is not None
    assert case_generator_cli.main() == 2


def test_cli_rejects_changed_script_snapshot(tmp_path, monkeypatch):
    from tools import case_generator_cli

    registry = CaseRegistry(tmp_path / "cases.sqlite3")
    case = dict.fromkeys(ALL_FIELDS, "")
    case.update({"需求ID": "REQ-1", "用例名称": "query"})
    initial = attach_runtime_quality(dict(case), RuntimeQualitySnapshot(final_audit_passed=True))
    script = "modules/auto_test/tests/test_registered_query_smoke.py::test_sales_order_query_smoke"
    case_id, _ = registry.save(initial, "REQ-1", script_id=script)
    with sqlite3.connect(registry.path) as db:
        db.execute("UPDATE cases SET content=? WHERE case_id=?", (json.dumps(case), case_id))
    monkeypatch.setattr("modules.trae_test.utils.case_registry.CaseRegistry", lambda: registry)
    monkeypatch.setattr(registry, "script_digest", lambda script_id: "changed")
    monkeypatch.setattr("sys.argv", ["case_generator_cli", "update", case_id, "--from-registry", "--reason", "audit"])
    assert case_generator_cli.main() == 2
    assert registry.list_cases("REQ-1")[0]["version"] == 1
