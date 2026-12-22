"""Stable execution contracts shared by the pytest harness and adapters."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
import re
from typing import Any


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def is_scenario_id(value: object, requirement_id: str | None = None) -> bool:
    """Use the execution model's original scenario-number contract."""
    if not isinstance(value, str):
        return False
    prefix, separator, number = value.partition(":")
    return bool(
        re.fullmatch(r"[0-9]+", prefix, flags=re.ASCII)
        and separator
        and number
        and not re.search(r"\s", number)
        and (requirement_id is None or prefix == requirement_id)
    )


class ScenarioStatus(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    DATA_NOT_READY = "DATA_NOT_READY"
    PARTIAL = "PARTIAL"
    BLOCKED = "BLOCKED"
    ERROR = "ERROR"
    SKIP = "SKIP"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    XFAIL = "XFAIL"
    XPASS = "XPASS"


class FailureCode(str, Enum):
    DATA_NOT_READY = "DATA_NOT_READY"
    SOURCE_INCOMPLETE = "SOURCE_INCOMPLETE"
    AUTHENTICATION = "AUTHENTICATION"
    ENVIRONMENT = "ENVIRONMENT"
    ASSERTION = "ASSERTION"
    TIMEOUT = "TIMEOUT"
    AUTOMATION_ERROR = "AUTOMATION_ERROR"
    SKIPPED = "SKIPPED"
    EVIDENCE = "EVIDENCE"
    UNKNOWN = "UNKNOWN"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    XFAIL = "XFAIL"
    XPASS = "XPASS"


_FAILURE_MESSAGES = {
    FailureCode.DATA_NOT_READY: "Required test data was unavailable.",
    FailureCode.SOURCE_INCOMPLETE: "A required source was incomplete.",
    FailureCode.AUTHENTICATION: "Authentication or authorization failed.",
    FailureCode.ENVIRONMENT: "The test environment could not provide reliable evidence.",
    FailureCode.ASSERTION: "A test assertion failed.",
    FailureCode.TIMEOUT: "The test timed out.",
    FailureCode.AUTOMATION_ERROR: "The test automation raised an error.",
    FailureCode.SKIPPED: "The test was skipped.",
    FailureCode.EVIDENCE: "The test result could not be linked to complete evidence.",
    FailureCode.UNKNOWN: "The failure could not be classified.",
    FailureCode.NOT_APPLICABLE: "No applicable checkpoint produced a business observation.",
    FailureCode.XFAIL: "The expected failure remains unresolved.",
    FailureCode.XPASS: "An expected failure passed and requires review before closing its defect.",
}


@dataclass(frozen=True)
class ScenarioPlan:
    scenario_id: str
    requirement_id: str
    title: str
    priority: str | None = None
    case_id: str | None = None
    case_version: int | None = None
    defect_id: str | None = None
    scenario_signature: str | None = None
    script_digest: str | None = None
    nodeid: str | None = None
    checkpoint_ids: tuple[str, ...] = ()
    dependencies: tuple[str, ...] = ()
    selection_reason: str | None = None
    mapping_gaps: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for name in ("scenario_id", "requirement_id", "title"):
            if not getattr(self, name).strip():
                raise ValueError(f"{name} must not be empty")
        if not re.fullmatch(r"[0-9]+", self.requirement_id, flags=re.ASCII):
            raise ValueError("requirement_id must be a numeric string")
        prefix = self.scenario_id.partition(":")[0]
        if not is_scenario_id(self.scenario_id):
            raise ValueError("scenario_id must include a non-empty original scenario number")
        if prefix != self.requirement_id:
            raise ValueError("scenario_id prefix must match requirement_id")
        if self.priority is not None and self.priority.upper() not in {"P0", "P1", "P2"}:
            raise ValueError("priority must be P0, P1, P2, or None")
        if self.case_version is not None and self.case_version < 1:
            raise ValueError("case_version must be positive")
        if self.defect_id is not None and not self.defect_id.strip():
            raise ValueError("defect_id must not be empty when provided")
        if self.script_digest is not None and not re.fullmatch(r"[0-9a-f]{64}", self.script_digest, flags=re.ASCII):
            raise ValueError("script_digest must be a lowercase SHA-256 digest")
        if len(self.checkpoint_ids) != len(set(self.checkpoint_ids)) or any(
            not isinstance(checkpoint_id, str) or not re.fullmatch(r"[A-Z][A-Z0-9_-]*", checkpoint_id, flags=re.ASCII)
            for checkpoint_id in self.checkpoint_ids
        ):
            raise ValueError("checkpoint IDs must be unique stable identifiers")

    def to_dict(self) -> dict:
        return {
            key: value
            for key, value in {
                "scenario_id": self.scenario_id,
                "requirement_id": self.requirement_id,
                "title": self.title,
                "priority": self.priority.upper() if self.priority else None,
                "case_id": self.case_id,
                "case_version": self.case_version,
                "defect_id": self.defect_id,
                "scenario_signature": self.scenario_signature,
                "script_digest": self.script_digest,
                "nodeid": self.nodeid,
                "checkpoint_ids": list(self.checkpoint_ids),
                "dependencies": list(self.dependencies),
                "selection_reason": self.selection_reason,
                "mapping_gaps": list(self.mapping_gaps),
            }.items()
            if value is not None
        }


@dataclass(frozen=True)
class ExecutionPlan:
    run_id: str
    environment: str
    entrypoint: str
    scenarios: tuple[ScenarioPlan, ...]
    collected_test_count: int
    created_at: str = field(default_factory=_utc_now)
    plan_version: str | None = None
    selection_reason: str = "Selected by the current pytest invocation."
    checkpoint_ids: tuple[str, ...] = ()
    dependencies: tuple[str, ...] = ()
    mapping_gaps: tuple[str, ...] = ()
    erp_build_version: str | None = None
    automation_git_version: str | None = None
    script_digest: str | None = None
    plan_fingerprint: str | None = None
    execution_scope_digest: str | None = None

    def __post_init__(self) -> None:
        if not self.run_id.strip() or not self.environment.strip() or not self.entrypoint.strip():
            raise ValueError("run_id, environment, and entrypoint are required")
        if not self.selection_reason.strip():
            raise ValueError("selection_reason must not be empty")
        if self.collected_test_count < len(self.scenarios):
            raise ValueError("collected_test_count cannot be smaller than the mapped scenario count")
        scenario_ids = [scenario.scenario_id for scenario in self.scenarios]
        if len(scenario_ids) != len(set(scenario_ids)):
            raise ValueError("scenario_id values must be unique within an execution plan")

    @property
    def unmapped_test_count(self) -> int:
        return self.collected_test_count - len(self.scenarios)

    def to_dict(self) -> dict:
        return {
            "schema_version": 1,
            "run_id": self.run_id,
            "environment": self.environment,
            "entrypoint": self.entrypoint,
            "created_at": self.created_at,
            "collected_test_count": self.collected_test_count,
            "mapped_scenario_count": len(self.scenarios),
            "unmapped_test_count": self.unmapped_test_count,
            "plan_version": self.plan_version,
            "selection_reason": self.selection_reason,
            "checkpoint_ids": list(self.checkpoint_ids),
            "dependencies": list(self.dependencies),
            "mapping_gaps": list(self.mapping_gaps),
            "erp_build_version": self.erp_build_version,
            "automation_git_version": self.automation_git_version,
            "script_digest": self.script_digest,
            "plan_fingerprint": self.plan_fingerprint,
            "execution_scope_digest": self.execution_scope_digest,
            "scenarios": [scenario.to_dict() for scenario in self.scenarios],
        }


@dataclass(frozen=True)
class ExecutionContext:
    run_id: str
    worker_id: str
    environment: str
    entrypoint: str
    browser: str
    commit_sha: str
    created_at: str = field(default_factory=_utc_now)
    role_scope: str | None = None
    build_version: str | None = None
    code_version: str | None = None
    erp_build_version: str | None = None
    automation_git_version: str | None = None
    script_digest: str | None = None
    plan_fingerprint: str | None = None
    execution_scope_digest: str | None = None
    operation_scope: tuple[str, ...] = ()
    requirement_id: str | None = None
    plan_version: str | None = None
    simulation: bool = False

    def __post_init__(self) -> None:
        for name in ("run_id", "worker_id", "environment", "entrypoint", "browser", "commit_sha"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must not be empty")
        if self.requirement_id is not None and not re.fullmatch(r"[0-9]+", self.requirement_id, flags=re.ASCII):
            raise ValueError("requirement_id must be a numeric string")
        if self.plan_version is not None and not self.plan_version.strip():
            raise ValueError("plan_version must not be empty")

    def to_dict(self) -> dict:
        return {
            "schema_version": 1,
            "run_id": self.run_id,
            "worker_id": self.worker_id,
            "environment": self.environment,
            "entrypoint": self.entrypoint,
            "browser": self.browser,
            "commit_sha": self.commit_sha,
            "role_scope": self.role_scope,
            "build_version": self.build_version,
            "code_version": self.code_version or self.commit_sha,
            "erp_build_version": self.erp_build_version or self.build_version,
            "automation_git_version": self.automation_git_version or self.code_version or self.commit_sha,
            "script_digest": self.script_digest,
            "plan_fingerprint": self.plan_fingerprint,
            "execution_scope_digest": self.execution_scope_digest,
            "operation_scope": list(self.operation_scope),
            "requirement_id": self.requirement_id,
            "plan_version": self.plan_version,
            "simulation": self.simulation,
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class FailureReason:
    code: FailureCode
    phase: str
    message: str

    def __post_init__(self) -> None:
        if not self.phase.strip():
            raise ValueError("failure phase must not be empty")
        if not self.message.strip():
            raise ValueError("failure message must not be empty")

    def to_dict(self) -> dict:
        return {"code": self.code.value, "phase": self.phase, "message": self.message}


@dataclass(frozen=True)
class ScenarioResult:
    run_id: str
    worker_id: str
    scenario_id: str
    requirement_id: str
    title: str
    status: ScenarioStatus
    attempt: int
    started_at: str
    finished_at: str
    duration_seconds: float
    call_observed: bool = False
    attempt_id: str | None = None
    attempt_events: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()
    checkpoint_results: tuple[dict[str, Any], ...] = ()
    failure_reason: FailureReason | None = None
    case_id: str | None = None
    case_version: int | None = None
    defect_id: str | None = None
    pytest_semantic: str | None = None
    environment: str | None = None
    erp_build_version: str | None = None
    automation_git_version: str | None = None
    script_digest: str | None = None
    plan_fingerprint: str | None = None
    execution_scope_digest: str | None = None

    def __post_init__(self) -> None:
        if any(not value.strip() for value in (self.run_id, self.worker_id, self.scenario_id, self.requirement_id)):
            raise ValueError("run, worker, scenario, and requirement IDs are required")
        if not re.fullmatch(r"[0-9]+", self.requirement_id, flags=re.ASCII):
            raise ValueError("requirement_id must be a numeric string")
        prefix = self.scenario_id.partition(":")[0]
        if prefix != self.requirement_id:
            raise ValueError("scenario_id prefix must match requirement_id")
        if not is_scenario_id(self.scenario_id, self.requirement_id):
            raise ValueError("scenario_id must include a non-empty original scenario number")
        if self.attempt < 1:
            raise ValueError("attempt must be positive")
        if self.duration_seconds < 0:
            raise ValueError("duration_seconds cannot be negative")
        if self.pytest_semantic not in {None, "XFAIL", "XPASS", "XPASS_STRICT"}:
            raise ValueError("pytest_semantic must be XFAIL, XPASS, XPASS_STRICT, or None")
        if self.status == ScenarioStatus.PASS and self.failure_reason is not None:
            raise ValueError("a passing result cannot have a failure reason")
        if self.status != ScenarioStatus.PASS and self.failure_reason is None:
            raise ValueError("a non-passing result must include a structured failure reason")

    def to_dict(self) -> dict:
        result = {
            "schema_version": 1,
            "run_id": self.run_id,
            "worker_id": self.worker_id,
            "scenario_id": self.scenario_id,
            "requirement_id": self.requirement_id,
            "title": self.title,
            "status": self.status.value,
            "attempt": self.attempt,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration_seconds": round(self.duration_seconds, 6),
            "call_observed": self.call_observed,
            "attempt_id": self.attempt_id,
            "attempt_events": list(self.attempt_events),
            "evidence": list(self.evidence),
            "checkpoint_results": list(self.checkpoint_results),
            "failure_reason": self.failure_reason.to_dict() if self.failure_reason else None,
            "environment": self.environment,
            "erp_build_version": self.erp_build_version,
            "automation_git_version": self.automation_git_version,
            "script_digest": self.script_digest,
            "plan_fingerprint": self.plan_fingerprint,
            "execution_scope_digest": self.execution_scope_digest,
        }
        if self.pytest_semantic is not None:
            result["pytest_semantic"] = self.pytest_semantic
        for key, value in (
            ("case_id", self.case_id),
            ("case_version", self.case_version),
            ("defect_id", self.defect_id),
        ):
            if value is not None:
                result[key] = value
        return result


def failure_reason_from_observation(
    *,
    outcome: str,
    phase: str,
    exception_type: str | None = None,
    http_status: int | str | None = None,
    text: str = "",
) -> FailureReason:
    """Classify structured failure details before checking a small set of explicit messages."""
    import re

    normalized = text.lower()
    exception = (exception_type or "").rsplit(".", 1)[-1].lower()
    status = str(http_status).strip() if http_status is not None else ""
    if not status:
        explicit_patterns = (
            r"\bhttp(?:/\d(?:\.\d)?)?\s+(401|403|502|503|504)\b",
            r"\bstatus(?:_code)?\s*[=:]\s*(401|403|502|503|504)\b",
            r"\b(401|403)\s+client error\b",
            r"\b(502|503|504)\s+server error\b",
        )
        for pattern in explicit_patterns:
            status_match = re.search(pattern, text, re.IGNORECASE)
            if status_match:
                status = status_match.group(1)
                break

    if any(token in normalized for token in ("[source incomplete]", "source incomplete", "来源不完整")):
        code = FailureCode.SOURCE_INCOMPLETE
    elif (
        "[test data issue]" in normalized
        or "data not ready" in normalized
        or "no sample" in normalized
        or "无样本" in normalized
        or "数据不足" in normalized
    ):
        code = FailureCode.DATA_NOT_READY
    elif exception == "evidenceerror":
        code = FailureCode.EVIDENCE
    elif (
        status in {"401", "403"}
        or exception
        in {
            "authenticationerror",
            "unauthorizederror",
            "forbiddenerror",
            "executionauthorizationerror",
            "sensitiveoperationerror",
        }
        or any(
            token in normalized
            for token in (
                "authentication failed",
                "unauthorized",
                "forbidden",
                "permission denied",
                "login failed",
                "未经授权",
                "无权限",
            )
        )
    ):
        code = FailureCode.AUTHENTICATION
    elif status in {"502", "503", "504"} or exception in {
        "connectionerror",
        "connecterror",
        "connecttimeout",
        "readtimeout",
        "sslerror",
    }:
        code = FailureCode.ENVIRONMENT
    elif exception in {"timeout", "timeouterror", "playwrighttimeouterror", "connecttimeout", "readtimeout"} or any(
        token in normalized for token in ("timed out", "timeout exceeded", "timeouterror")
    ):
        code = FailureCode.TIMEOUT
    elif exception in {"assertionerror", "assertionfailed"} or re.match(r"\s*(?:e\s+)?assert\b", text, re.IGNORECASE):
        code = FailureCode.ASSERTION
    elif outcome == "skipped":
        code = FailureCode.SKIPPED
    elif outcome == "failed":
        code = FailureCode.AUTOMATION_ERROR
    else:
        code = FailureCode.UNKNOWN
    return FailureReason(code=code, phase=phase, message=_FAILURE_MESSAGES[code])


def scenario_status_for_observation(outcome: str, reason: FailureReason | None) -> ScenarioStatus:
    if outcome == "passed":
        return ScenarioStatus.PASS
    if reason is None:
        return ScenarioStatus.ERROR
    if reason.code == FailureCode.DATA_NOT_READY:
        return ScenarioStatus.DATA_NOT_READY
    if reason.code == FailureCode.SOURCE_INCOMPLETE:
        return ScenarioStatus.PARTIAL
    if reason.code in {FailureCode.AUTHENTICATION, FailureCode.ENVIRONMENT}:
        return ScenarioStatus.BLOCKED
    if outcome == "skipped":
        return ScenarioStatus.SKIP
    if reason.code == FailureCode.ASSERTION:
        return ScenarioStatus.FAIL
    return ScenarioStatus.ERROR


def legacy_report_status(status: ScenarioStatus) -> str:
    """Map the richer result into the existing TestReportGenerator contract."""
    if status in {ScenarioStatus.PASS, ScenarioStatus.FAIL, ScenarioStatus.SKIP, ScenarioStatus.BLOCKED}:
        return status.value
    if status in {ScenarioStatus.NOT_APPLICABLE, ScenarioStatus.XFAIL, ScenarioStatus.XPASS}:
        return "SKIP"
    return "BLOCKED"
