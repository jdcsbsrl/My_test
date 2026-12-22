"""Offline candidate preflight tests. No candidate is executed or registered."""

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from fixtures.mock_order_scenario import MockKnowledgeAPI, REQUIREMENT_ID, RULES, candidate
from modules.auto_test.core import candidate_admission as admission
from modules.trae_test.utils import dir_validator
from modules.trae_test.utils.case_generation_service import CaseGenerationService
from modules.trae_test.utils.case_registry import CaseRegistry
from modules.trae_test.utils.runtime_quality import attach_runtime_quality
from modules.trae_test.utils.template_builder import ALL_FIELDS


@pytest.fixture
def candidate_document(tmp_path):
    script = tmp_path / "modules/auto_test/tests/test_local.py"
    script.parent.mkdir(parents=True)
    script.write_text(
        '"""Local sample."""\n\ndef test_local():\n    actual = 1\n    assert actual == 1\n'
        "\ndef test_other():\n    actual = 2\n    assert actual == 2\n",
        encoding="utf-8",
    )
    raw = candidate("status")
    case = {field: raw[field] for field in ALL_FIELDS}
    case["需求ID"] = "990610"
    case["质量评分"] = 95
    attach_runtime_quality(case, {"final_audit_passed": True, "needs_human_review": False})
    node = "modules/auto_test/tests/test_local.py::test_local"
    digest = CaseRegistry.fingerprint(case)
    script_digest = CaseRegistry.script_digest(node, root=tmp_path)
    evidence = {
        stage: {
            "confirmed": True,
            "reference": "local-review",
            "case_digest": digest,
            "script_digest": script_digest,
            "script_id": node,
        }
        for stage in admission.EVIDENCE_STAGES
    }
    evidence["authorized_validation"].update(environment="test", authorized=True)
    return {"case": case, "script_id": node, "evidence": evidence}, tmp_path, script


@pytest.fixture
def clean_auditor(monkeypatch):
    class Auditor:
        def audit_code(self, _path):
            return SimpleNamespace(errors=[], warnings=[], passed=True)

        def audit_test_cases(self, _cases, _context):
            return SimpleNamespace(errors=[], warnings=[], passed=True)

    monkeypatch.setattr(admission, "OfflineAuditAgent", Auditor)


def test_ready_is_only_a_manual_review_and_does_not_register(candidate_document, clean_auditor):
    document, root, _ = candidate_document
    result = admission.assess_candidate(document, root=root)
    assert result["ready_for_registration_review"] is True
    assert result["registration"] == "not_performed"
    assert result["evidence_verified"] is False
    assert not list(root.rglob("*.sqlite3"))


@pytest.mark.parametrize(
    "fault", ["missing", "changed_script", "changed_node", "changed_case", "unauthorized", "production", "truthy"]
)
def test_missing_or_stale_evidence_cannot_be_ready(candidate_document, clean_auditor, fault):
    document, root, script = candidate_document
    if fault == "missing":
        document["evidence"].pop("offline_tests")
    elif fault == "changed_script":
        script.write_text("def test_local():\n    assert 2 == 2\n", encoding="utf-8")
    elif fault == "changed_node":
        document["script_id"] = document["script_id"].replace("::test_local", "::test_other")
    elif fault == "changed_case":
        document["case"]["预期结果"] += "\n3. 新增本地预期"
    elif fault == "unauthorized":
        document["evidence"]["authorized_validation"]["authorized"] = False
    elif fault == "production":
        document["evidence"]["authorized_validation"]["environment"] = "prod"
    else:
        document["evidence"]["business_basis"]["confirmed"] = "true"
    assert not admission.assess_candidate(document, root=root)["ready_for_registration_review"]


def test_audit_warnings_require_review(candidate_document, clean_auditor, monkeypatch):
    document, root, _ = candidate_document
    monkeypatch.setattr(
        admission.OfflineAuditAgent, "audit_code", lambda *_: SimpleNamespace(errors=[], warnings=[1], passed=True)
    )
    result = admission.assess_candidate(document, root=root)
    assert result["stages"]["audit"] == "review"
    assert not result["ready_for_registration_review"]


def test_real_audit_and_invalid_node(candidate_document):
    document, root, _ = candidate_document
    result = admission.assess_candidate(document, root=root)
    assert set(result["audits"]) == {"code", "case"}
    document["script_id"] = "../outside.py::test_local"
    with pytest.raises(ValueError, match="pytest node"):
        admission.assess_candidate(document, root=root)


def test_generated_case_can_reach_real_manual_review(candidate_document, monkeypatch):
    from modules.trae_test.orchestrator import audit_logger
    from modules.trae_test.orchestrator.audit_engine import AuditEngine
    from modules.trae_test.orchestrator.config import AuditType

    def deny_persistent_logger():
        raise AssertionError("Offline preflight must not open persistent audit logging")

    monkeypatch.setattr(audit_logger, "AuditLogger", deny_persistent_logger)
    document, root, _ = candidate_document
    monkeypatch.setattr(dir_validator, "_load_module_hierarchy", lambda: {"销售": {"订单处理": ["销售订单"]}})

    class LocalGateway:
        def audit(self, target, _kind, context):
            return AuditEngine().audit(target, AuditType.TEST_CASE, context)

    service = CaseGenerationService(retriever=MockKnowledgeAPI(), gateway=LocalGateway())
    generated = service.generate(RULES["status"], REQUIREMENT_ID, candidate=candidate("status"))
    assert generated["status"] == "ready"
    document["case"] = generated["cases"][0]
    document["knowledge_sources"] = MockKnowledgeAPI().retrieve("all")
    digest = CaseRegistry.fingerprint(document["case"])
    for evidence in document["evidence"].values():
        evidence["case_digest"] = digest
    result = admission.assess_candidate(document, root=root)
    assert result["ready_for_registration_review"], result
    assert result["registration"] == "not_performed"


def test_cli_rejects_invalid_input():
    tool = Path(__file__).resolve().parents[2] / "tools/candidate_admission.py"
    result = subprocess.run([sys.executable, str(tool)], input=json.dumps({}), capture_output=True, text=True)
    assert result.returncode == 2
    assert "Invalid candidate" in result.stderr


@pytest.mark.parametrize("suffix", ["[missing]", "[", "]", "[x]trailing", "[x][y]"])
def test_unverified_parameter_nodes_are_rejected(candidate_document, clean_auditor, suffix):
    document, root, _ = candidate_document
    document["script_id"] += suffix
    for evidence in document["evidence"].values():
        evidence["script_id"] = document["script_id"]
    with pytest.raises(ValueError, match="parameter|pytest node"):
        admission.assess_candidate(document, root=root)
