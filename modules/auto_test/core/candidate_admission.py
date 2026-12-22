"""Read-only preflight for candidate registration using existing case contracts."""

from collections.abc import Mapping
from contextlib import redirect_stdout
from io import StringIO

from modules.auto_test.core.registered_regression import validate_script_node
from modules.trae_test.orchestrator.audit_agent_enhanced import AuditAgent
from modules.trae_test.utils.case_registry import CaseRegistry
from modules.trae_test.utils.runtime_quality import read_runtime_quality
from modules.trae_test.utils.runtime_paths import project_root
from modules.trae_test.utils.template_builder import validate_case_fields

EVIDENCE_STAGES = ("business_basis", "authorization_review", "offline_tests", "authorized_validation")


class OfflineAuditAgent(AuditAgent):
    """Use the project auditors without opening the persistent audit logger."""

    def _log_audit(self, audit_type, result, context=None):
        return None


def assess_candidate(document: Mapping, *, root=None) -> dict:
    """Report readiness for human registration review. Evidence is caller-attested.

    This function never executes the candidate, grants authorization, or opens a registry.
    """
    if not isinstance(document, Mapping) or not isinstance(document.get("case"), Mapping):
        raise ValueError("A candidate case is required")
    case = document["case"]
    validate_case_fields(case)
    if not case.get("需求ID", "").strip():
        raise ValueError("A requirement ID is required")
    script = document.get("script_id")
    if not isinstance(script, str):
        raise ValueError("A pytest script node is required")
    # Static function lookup cannot prove an individual pytest parameter ID exists.
    # Reject bracketed nodes until exact collection evidence is available.
    if any(char in script.partition("::")[2] for char in "[]"):
        raise ValueError("Parameterized pytest node existence is unverified")
    root = root or project_root()
    validate_script_node(script, root=root)
    case_digest = CaseRegistry.fingerprint(case)
    script_digest = CaseRegistry.script_digest(script, root=root)
    if not script_digest:
        raise ValueError("Candidate script digest is unavailable")

    evidence = document.get("evidence", {})
    if not isinstance(evidence, Mapping):
        raise ValueError("Evidence must be an object")
    sources = document.get("knowledge_sources", [])
    if not isinstance(sources, list):
        raise ValueError("Knowledge sources must be a list")
    stages = {}
    for stage in EVIDENCE_STAGES:
        item = evidence.get(stage)
        valid = (
            isinstance(item, Mapping)
            and item.get("confirmed") is True
            and isinstance(item.get("reference"), str)
            and bool(item["reference"].strip())
            and item.get("case_digest") == case_digest
            and item.get("script_digest") == script_digest
            and item.get("script_id") == script
        )
        if stage == "authorized_validation":
            valid = valid and item.get("environment") in ("test", "uat") and item.get("authorized") is True
        stages[stage] = "attested" if valid else "pending"

    quality = read_runtime_quality(case)
    stages["case_quality"] = "passed" if quality.final_audit_passed and not quality.needs_human_review else "pending"
    with redirect_stdout(StringIO()):
        auditor = OfflineAuditAgent()
        code = auditor.audit_code(str((root / script.split("::", 1)[0]).resolve()))
        case_audit = auditor.audit_test_cases([dict(case)], {"knowledge_sources": sources})
    audits = {
        name: {"errors": len(result.errors), "warnings": len(result.warnings), "passed": result.passed}
        for name, result in (("code", code), ("case", case_audit))
    }
    stages["audit"] = (
        "passed" if all(x["passed"] and not x["errors"] and not x["warnings"] for x in audits.values()) else "review"
    )
    return {
        "case_digest": case_digest,
        "script_digest": script_digest,
        "stages": stages,
        "audits": audits,
        "ready_for_registration_review": all(v in ("attested", "passed") for v in stages.values()),
        "registration": "not_performed",
        "evidence_verified": False,
    }
