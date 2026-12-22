"""Pure adapters for stable scenario evidence and execution summaries.

Pytest lifecycle hooks remain in ``fixtures.harness_plugin``. This module owns
the reusable conversion from collected plans and phase reports into structured
results, which keeps filesystem and hook handling out of the reporting rules.
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from _pytest.skipping import xfailed_key

from modules.auto_test.core.execution_models import (
    ExecutionContext,
    ExecutionPlan,
    FailureCode,
    FailureReason,
    ScenarioPlan,
    ScenarioResult,
    ScenarioStatus,
    failure_reason_from_observation,
    legacy_report_status,
    scenario_status_for_observation,
)


def validate_harness_environment(report_root: Path, expected_environment: str, *, allow_legacy: bool = False) -> dict:
    """Require the loaded profile and every Harness report to agree before archiving."""
    try:
        validation = json.loads((report_root / "environment-validation.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        validation = None
    actual = {}
    summary = {}
    for name in ("execution-context.json", "execution-plan.json", "execution-summary.json"):
        try:
            value = json.loads((report_root / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            value = None
        actual[name] = value.get("environment") if isinstance(value, dict) else None
        if name == "execution-summary.json" and isinstance(value, dict):
            summary = value
    if isinstance(validation, dict) and validation.get("status") == "ENVIRONMENT_MISMATCH":
        return validation
    if not isinstance(validation, dict) or validation.get("status") != "VERIFIED":
        return {
            "status": "ENVIRONMENT_UNVERIFIED",
            "expected_environment": expected_environment,
            "actual_environments": actual,
        }
    if any(
        validation.get(key) != expected_environment
        for key in ("expected_environment", "pytest_environment", "process_environment", "config_profile")
    ):
        return {
            "status": "ENVIRONMENT_MISMATCH",
            "expected_environment": expected_environment,
            "config_profile": validation.get("config_profile"),
            "actual_environments": actual,
        }
    if allow_legacy and not any((report_root / name).exists() for name in actual):
        try:
            legacy_context = json.loads((report_root / "test-run.json").read_text(encoding="utf-8"))
            legacy_summary = json.loads((report_root / "test-summary.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            legacy_context, legacy_summary = {}, {}
        if (
            isinstance(legacy_context, dict)
            and isinstance(legacy_summary, dict)
            and legacy_context.get("environment") == expected_environment
            and legacy_context.get("requirement_id") is None
            and legacy_context.get("run_id")
            and legacy_context.get("run_id") == legacy_summary.get("run_id")
            and validation.get("config_profile") == expected_environment
        ):
            return {**validation, "actual_environments": {"test-run.json": expected_environment}, "legacy": True}
    if validation.get("config_profile") != expected_environment or any(
        value != expected_environment for value in actual.values()
    ):
        return {
            "status": "ENVIRONMENT_MISMATCH",
            "expected_environment": expected_environment,
            "config_profile": validation.get("config_profile"),
            "actual_environments": actual,
        }
    try:
        result_file = report_root / "scenario-results.jsonl"
        results = (
            [json.loads(line) for line in result_file.read_text(encoding="utf-8").splitlines() if line.strip()]
            if result_file.exists()
            else []
        )
        summary_results = summary.get("current_scenario_results", [])
        if not isinstance(summary_results, list) or (summary_results and not results):
            raise ValueError("scenario evidence unavailable")
        if any(
            not isinstance(row, dict) or row.get("environment") != expected_environment
            for row in [*results, *summary_results]
        ):
            return {
                "status": "ENVIRONMENT_MISMATCH",
                "expected_environment": expected_environment,
                "actual_environments": {**actual, "scenario-results": "mismatch"},
            }
    except (OSError, ValueError, TypeError):
        return {
            "status": "ENVIRONMENT_UNVERIFIED",
            "expected_environment": expected_environment,
            "actual_environments": {**actual, "scenario-results": "unavailable"},
        }
    return {**validation, "actual_environments": actual}


def failure_observation(report: Any) -> tuple[str | None, str | None, str]:
    """Extract an exception type and safe-to-classify diagnostic from TestReport."""
    longrepr = getattr(report, "longrepr", "")
    crash = getattr(longrepr, "reprcrash", None)
    if isinstance(longrepr, tuple) and len(longrepr) >= 3:
        message = str(longrepr[2])
    else:
        message = str(getattr(crash, "message", None) or longrepr)
    match = re.match(r"\s*([A-Za-z_][\w.]*)\s*:", message)
    exception_type = match.group(1) if match else None
    if exception_type is None and re.match(r"\s*assert\b", message, re.IGNORECASE):
        exception_type = "AssertionError"
    properties = {str(key): str(value) for key, value in getattr(report, "user_properties", ())}
    http_status = properties.get("http_status")
    if http_status and (not http_status.isascii() or not http_status.isdecimal()):
        http_status = None
    return exception_type, http_status, message


def pytest_semantic(phase_reports: list[tuple[str, Any]]) -> str | None:
    """Retain pytest's expected-failure distinctions across worker serialization."""
    for phase, report in phase_reports:
        if phase != "call":
            continue
        properties = {str(key): str(value) for key, value in getattr(report, "user_properties", ())}
        semantic = properties.get("harness_pytest_semantic")
        if semantic in {"XFAIL", "XPASS", "XPASS_STRICT"}:
            return semantic
        if getattr(report, "wasxfail", None):
            if report.skipped:
                return "XFAIL"
            if report.failed:
                return "XPASS_STRICT"
            if report.passed:
                return "XPASS"
        elif report.failed and re.search(r"XPASS\s*\(strict\)", str(getattr(report, "longrepr", "")), re.IGNORECASE):
            return "XPASS_STRICT"
    return None


def pytest_semantic_from_call(item: Any, call: Any, report: Any) -> str | None:
    """Read pytest's active xfail mark before its wrapper finalizes TestReport."""
    if getattr(call, "when", None) != "call" or getattr(item.config.option, "runxfail", False):
        return None
    import pytest

    exception = getattr(getattr(call, "excinfo", None), "value", None)
    if isinstance(exception, pytest.xfail.Exception):
        return "XFAIL"
    xfailed = item.stash.get(xfailed_key, None)
    if xfailed is None or report.skipped:
        return None
    if exception is not None:
        raises = xfailed.raises
        if (
            raises is None
            or (isinstance(raises, (type, tuple)) and isinstance(exception, raises))
            or (hasattr(raises, "matches") and raises.matches(exception))
        ):
            return "XFAIL"
        return None
    if report.passed:
        return "XPASS_STRICT" if xfailed.strict else "XPASS"
    return None


def suppress_pytest_expected_failure(item: Any) -> None:
    """Keep pytest's cached xfail mark from softening a confirmed checkpoint FAIL."""
    item.stash[xfailed_key] = None


def checkpoint_execution_status(checkpoint_ids: tuple[str, ...], rows: list[dict]) -> str:
    """Return one attempt status using failure-first, evidence-complete precedence."""
    if not checkpoint_ids:
        return ScenarioStatus.PARTIAL.value
    by_id = {str(row.get("checkpoint_id")): row for row in rows if row.get("checkpoint_id") is not None}
    statuses = {str(by_id[key].get("status", "ERROR")) for key in checkpoint_ids if key in by_id}
    if any(key not in by_id for key in checkpoint_ids):
        statuses.add("NOT_EXECUTED")
    if not statuses:
        return ScenarioStatus.PARTIAL.value
    if "FAIL" in statuses:
        return ScenarioStatus.FAIL.value
    if "BLOCKED" in statuses:
        return ScenarioStatus.BLOCKED.value
    if "ERROR" in statuses or statuses - {"PASS", "NOT_APPLICABLE", "DATA_NOT_READY", "PARTIAL", "NOT_EXECUTED"}:
        return ScenarioStatus.ERROR.value
    if statuses & {"PARTIAL", "NOT_EXECUTED"}:
        return ScenarioStatus.PARTIAL.value
    if "DATA_NOT_READY" in statuses:
        if statuses & {"PASS", "NOT_APPLICABLE"}:
            return ScenarioStatus.PARTIAL.value
        return ScenarioStatus.DATA_NOT_READY.value
    if statuses == {"NOT_APPLICABLE"}:
        return ScenarioStatus.NOT_APPLICABLE.value
    if "PASS" in statuses and statuses <= {"PASS", "NOT_APPLICABLE"}:
        return ScenarioStatus.PASS.value
    return ScenarioStatus.PARTIAL.value


def scenario_outcome_from_reports(
    checkpoint_ids: tuple[str, ...],
    checkpoint_results: list[dict[str, Any]],
    phase_reports: list[tuple[str, Any]],
) -> tuple[ScenarioStatus, FailureReason | None]:
    """Resolve one attempt with confirmed checkpoint failures ahead of later events."""
    failed_checkpoints = [
        row for row in checkpoint_results if row.get("status") == "FAIL" and row.get("required", True)
    ]
    if failed_checkpoints:
        messages = [str(row.get("reason", "confirmed checkpoint failure")) for row in failed_checkpoints]
        secondary: list[str] = []
        for phase, report in phase_reports:
            properties = {str(key): str(value) for key, value in getattr(report, "user_properties", ())}
            secondary_outcome = properties.get("harness_secondary_outcome")
            secondary_reason = properties.get("harness_secondary_reason")
            if secondary_outcome:
                detail = f"later {phase} {secondary_outcome}"
                if secondary_reason:
                    detail += f": {secondary_reason}"
                secondary.append(detail)
            elif phase != "call" and (report.failed or report.skipped):
                _, _, message = failure_observation(report)
                secondary.append(f"later {phase} {report.outcome}: {message}")
        message = "Confirmed checkpoint failure: " + "; ".join(messages)
        if secondary:
            message += ". Subsequent events retained: " + "; ".join(secondary)
        return ScenarioStatus.FAIL, FailureReason(
            code=FailureCode.ASSERTION,
            phase="checkpoint",
            message=message[:2000],
        )

    semantic = pytest_semantic(phase_reports)
    if semantic == "XPASS_STRICT":
        return ScenarioStatus.FAIL, FailureReason(
            code=FailureCode.XPASS,
            phase="call",
            message="A strict expected failure unexpectedly passed.",
        )

    failed = next(((phase, report) for phase, report in phase_reports if report.failed), None)
    if failed:
        phase, report = failed
        exception_type, http_status, text = failure_observation(report)
        reason = failure_reason_from_observation(
            outcome=report.outcome,
            phase=phase,
            exception_type=exception_type,
            http_status=http_status,
            text=text,
        )
        return scenario_status_for_observation(report.outcome, reason), reason

    if semantic == "XFAIL":
        return ScenarioStatus.XFAIL, FailureReason(
            code=FailureCode.XFAIL,
            phase="call",
            message="The expected failure remains unresolved.",
        )
    if semantic == "XPASS":
        return ScenarioStatus.XPASS, FailureReason(
            code=FailureCode.XPASS,
            phase="call",
            message="An expected failure passed and requires review before closing its defect.",
        )

    for phase, report in phase_reports:
        properties = {str(key): str(value) for key, value in getattr(report, "user_properties", ())}
        harness_outcome = properties.get("harness_checkpoint_outcome")
        longrepr = getattr(report, "longrepr", None)
        if (
            report.skipped
            and harness_outcome
            in {
                ScenarioStatus.DATA_NOT_READY.value,
                ScenarioStatus.PARTIAL.value,
                ScenarioStatus.BLOCKED.value,
                ScenarioStatus.ERROR.value,
                ScenarioStatus.NOT_APPLICABLE.value,
            }
            and isinstance(longrepr, tuple)
            and len(longrepr) >= 3
            and str(longrepr[2]).startswith("Harness ")
        ):
            return _checkpoint_outcome_with_reason(harness_outcome, checkpoint_results)

    observed_rows = [row for row in checkpoint_results if row.get("status") != "NOT_EXECUTED"]
    observed_ids = tuple(
        dict.fromkeys(str(row["checkpoint_id"]) for row in observed_rows if row.get("checkpoint_id") is not None)
    )
    if observed_ids:
        observed_status = checkpoint_execution_status(observed_ids, observed_rows)
        if observed_status not in {ScenarioStatus.PASS.value, ScenarioStatus.PARTIAL.value} or any(
            row.get("status") in {"DATA_NOT_READY", "PARTIAL", "BLOCKED", "ERROR", "NOT_APPLICABLE"}
            for row in observed_rows
        ):
            return _checkpoint_outcome_with_reason(observed_status, observed_rows)
        if any(row.get("status") == "PARTIAL" for row in observed_rows):
            return _checkpoint_outcome_with_reason(ScenarioStatus.PARTIAL.value, observed_rows)

    skipped = next(((phase, report) for phase, report in phase_reports if report.skipped), None)
    if skipped:
        phase, report = skipped
        exception_type, http_status, text = failure_observation(report)
        reason = failure_reason_from_observation(
            outcome=report.outcome,
            phase=phase,
            exception_type=exception_type,
            http_status=http_status,
            text=text,
        )
        return scenario_status_for_observation(report.outcome, reason), reason

    outcome = checkpoint_execution_status(checkpoint_ids, checkpoint_results)
    return _checkpoint_outcome_with_reason(outcome, checkpoint_results)


def _checkpoint_outcome_with_reason(
    outcome: str,
    rows: list[dict[str, Any]],
) -> tuple[ScenarioStatus, FailureReason | None]:
    status = ScenarioStatus(outcome)
    if status == ScenarioStatus.PASS:
        return status, None
    reasons = [
        str(row.get("reason"))
        for row in rows
        if row.get("reason") and row.get("status") not in {"PASS", "NOT_APPLICABLE"}
    ]
    if status == ScenarioStatus.FAIL:
        reason = FailureReason(
            FailureCode.ASSERTION,
            "checkpoint",
            "; ".join(reasons) or "A required checkpoint failed.",
        )
    elif status == ScenarioStatus.DATA_NOT_READY:
        reason = FailureReason(
            FailureCode.DATA_NOT_READY,
            "checkpoint",
            "; ".join(reasons) or "Required sample data is unavailable.",
        )
    elif status == ScenarioStatus.PARTIAL:
        reason = FailureReason(
            FailureCode.SOURCE_INCOMPLETE,
            "checkpoint",
            "; ".join(reasons) or "Required checkpoint evidence is incomplete.",
        )
    elif status == ScenarioStatus.BLOCKED:
        reason = FailureReason(FailureCode.ENVIRONMENT, "checkpoint", "; ".join(reasons) or "Execution is blocked.")
    elif status == ScenarioStatus.NOT_APPLICABLE:
        reason = FailureReason(
            FailureCode.NOT_APPLICABLE,
            "checkpoint",
            "; ".join(reasons) or "No applicable checkpoint produced a business observation.",
        )
    elif status == ScenarioStatus.SKIP:
        reason = failure_reason_from_observation(outcome="skipped", phase="call")
    else:
        reason = FailureReason(
            FailureCode.EVIDENCE,
            "evidence",
            "; ".join(reasons) or "The scenario result could not be fully verified.",
        )
    return status, reason


def scenario_result_from_reports(
    scenario: ScenarioPlan,
    context: ExecutionContext,
    phase_reports: list[tuple[str, Any]],
    attempt: int,
    *,
    worker_id: str | None = None,
    attempt_id: str | None = None,
    attempt_events: tuple[str, ...] = (),
) -> ScenarioResult | None:
    if not phase_reports:
        return None
    checkpoint_results: list[dict[str, Any]] = []
    for _, report in phase_reports:
        properties = {str(key): value for key, value in getattr(report, "user_properties", ())}
        raw_checkpoints = properties.get("harness_checkpoint_results")
        if not isinstance(raw_checkpoints, str):
            continue
        try:
            rows = json.loads(raw_checkpoints)
        except (TypeError, ValueError):
            rows = None
        if isinstance(rows, list):
            checkpoint_results.extend(row for row in rows if isinstance(row, dict))

    by_checkpoint = {str(row.get("checkpoint_id")): row for row in checkpoint_results}
    for checkpoint_id in scenario.checkpoint_ids:
        if checkpoint_id not in by_checkpoint:
            row = {
                "checkpoint_id": checkpoint_id,
                "status": "NOT_EXECUTED",
                "reason": "The declared checkpoint produced no observation.",
                "required": True,
            }
            checkpoint_results.append(row)
            by_checkpoint[checkpoint_id] = row

    semantic = pytest_semantic(phase_reports)
    if semantic is None:
        for _, report in phase_reports:
            properties = {str(key): str(value) for key, value in getattr(report, "user_properties", ())}
            semantic = properties.get("harness_expected_pytest_semantic")
            if semantic in {"XFAIL", "XPASS", "XPASS_STRICT"}:
                break
            semantic = None
    status, reason = scenario_outcome_from_reports(
        scenario.checkpoint_ids,
        checkpoint_results,
        phase_reports,
    )

    starts = [getattr(report, "start", None) for _, report in phase_reports]
    stops = [getattr(report, "stop", None) for _, report in phase_reports]
    starts = [value for value in starts if isinstance(value, (int, float))]
    stops = [value for value in stops if isinstance(value, (int, float))]
    start_time = min(starts) if starts else time.time()
    finish_time = max(stops) if stops else time.time()
    started_at = datetime.fromtimestamp(start_time, timezone.utc).isoformat()
    finished_at = datetime.fromtimestamp(finish_time, timezone.utc).isoformat()
    duration = sum(float(getattr(report, "duration", 0.0) or 0.0) for _, report in phase_reports)
    result_worker_id = worker_id or context.worker_id
    call_event_id = None
    for phase, report in phase_reports:
        if phase == "call":
            properties = {str(key): str(value) for key, value in getattr(report, "user_properties", ())}
            call_event_id = properties.get("attempt_event_id")
            break
    if call_event_id:
        for checkpoint in checkpoint_results:
            checkpoint["attempt_event_id"] = call_event_id
            checkpoint["attempt_evidence"] = f"{result_worker_id}/test-attempts.jsonl#{call_event_id}"
    evidence = tuple(f"{result_worker_id}/test-attempts.jsonl#{event_id}" for event_id in attempt_events)
    if not attempt_events:
        status = ScenarioStatus.ERROR
        reason = failure_reason_from_observation(outcome="failed", phase="evidence", exception_type="EvidenceError")
    return ScenarioResult(
        run_id=context.run_id,
        worker_id=result_worker_id,
        scenario_id=scenario.scenario_id,
        requirement_id=scenario.requirement_id,
        title=scenario.title,
        status=status,
        attempt=attempt,
        started_at=started_at,
        finished_at=finished_at,
        duration_seconds=duration,
        call_observed=any(phase == "call" for phase, _ in phase_reports),
        attempt_id=attempt_id,
        attempt_events=attempt_events,
        evidence=evidence,
        checkpoint_results=tuple(checkpoint_results),
        failure_reason=reason,
        case_id=scenario.case_id,
        case_version=scenario.case_version,
        defect_id=scenario.defect_id,
        pytest_semantic=semantic,
        environment=context.environment,
        erp_build_version=context.erp_build_version or context.build_version,
        automation_git_version=context.automation_git_version or context.code_version or context.commit_sha,
        script_digest=context.script_digest,
        plan_fingerprint=context.plan_fingerprint,
        execution_scope_digest=context.execution_scope_digest,
    )


def aggregate_controller_results(
    plan: ExecutionPlan,
    context: ExecutionContext,
    report_groups: list[dict[str, Any]],
) -> list[dict]:
    """Normalize controller-side xdist reports into one row per attempt."""
    by_nodeid = {scenario.nodeid: scenario for scenario in plan.scenarios}
    rows = []
    for group in report_groups:
        scenario = by_nodeid.get(group.get("nodeid"))
        reports = group.get("reports", {})
        if scenario is None or "teardown" not in reports:
            continue
        phase_reports = [(phase, reports[phase]) for phase in ("setup", "call", "teardown") if phase in reports]
        attempt_events = tuple(dict.fromkeys(group.get("events", ())))
        result = scenario_result_from_reports(
            scenario,
            context,
            phase_reports,
            group["attempt"],
            worker_id=group["worker_id"],
            attempt_id=group["attempt_id"],
            attempt_events=attempt_events,
        )
        if result is not None:
            rows.append(result.to_dict())
    return rows


def evaluate_scenario_quality_gate(
    plan: ExecutionPlan,
    results: list[dict],
    *,
    integrity_error_count: int = 0,
) -> dict:
    """Evaluate normalized scenario results through the existing release gate."""
    from modules.trae_test.orchestrator.release_quality_gate import ReleaseQualityGate
    from tools.report_generator import TestReportGenerator

    report = TestReportGenerator()
    report.planned_count = len(plan.scenarios) + integrity_error_count
    attempts_by_scenario: dict[str, list[dict]] = {}
    for row in results:
        attempts_by_scenario.setdefault(row["scenario_id"], []).append(row)
    for scenario_id, attempts in attempts_by_scenario.items():
        attempts.sort(key=lambda row: int(row.get("attempt", 1)))
        row = attempts[-1]
        status = legacy_report_status(ScenarioStatus(row["status"]))
        if row["status"] == ScenarioStatus.PASS.value and any(
            prior["status"] == ScenarioStatus.FAIL.value for prior in attempts[:-1]
        ):
            status = "SKIP"
        failure = row.get("failure_reason") or {}
        message = failure.get("code", "retry requires review" if status == "SKIP" else "")
        report.add_test_result(scenario_id, status, message, float(row.get("duration_seconds", 0.0)))
    cases = [
        {"_registered_name": scenario.scenario_id, "优先级": scenario.priority or ""} for scenario in plan.scenarios
    ]
    decision = ReleaseQualityGate().evaluate(
        cases=cases,
        regression_report=report,
        release_scope="smoke",
        require_regression=True,
        require_p0=any(scenario.priority == "P0" for scenario in plan.scenarios),
        require_cases=False,
    )
    return decision.to_dict()


def build_execution_summary(
    plan: ExecutionPlan,
    context: ExecutionContext,
    results: list[dict],
    exitstatus: int,
    *,
    scope: str = "global",
    collect_only: bool = False,
    worker_errors: dict[str, str] | None = None,
    evidence_error: str | None = None,
) -> dict:
    completed = {row["scenario_id"] for row in results}
    counts = {status.value: 0 for status in ScenarioStatus}
    for row in results:
        counts[ScenarioStatus(row["status"]).value] += 1
    not_executed = [scenario.scenario_id for scenario in plan.scenarios if scenario.scenario_id not in completed]
    event_ids = [event_id for row in results for event_id in row.get("attempt_events", [])]
    evidence_complete = (
        bool(results)
        and len(event_ids) == len(set(event_ids))
        and all(
            row.get("attempt_id")
            and row.get("attempt_events")
            and row.get("evidence")
            == [f"{row['worker_id']}/test-attempts.jsonl#{event_id}" for event_id in row["attempt_events"]]
            for row in results
        )
    )
    attempts_by_scenario: dict[str, list[dict]] = {}
    for row in results:
        attempts_by_scenario.setdefault(row["scenario_id"], []).append(row)
    final_attempts = {}
    for scenario_id, attempts in attempts_by_scenario.items():
        attempts.sort(key=lambda row: int(row.get("attempt", 1)))
        final_attempts[scenario_id] = attempts[-1]
    retried_after_failure = sorted(
        scenario_id
        for scenario_id, attempts in attempts_by_scenario.items()
        if len(attempts) > 1 and any(row["status"] == ScenarioStatus.FAIL.value for row in attempts[:-1])
    )
    final_counts = {status.value: 0 for status in ScenarioStatus}
    for row in final_attempts.values():
        final_counts[ScenarioStatus(row["status"]).value] += 1
    worker_errors = dict(worker_errors or {})
    summary = {
        "schema_version": 1,
        "scope": scope,
        "run_id": context.run_id,
        "worker_id": context.worker_id,
        "environment": context.environment,
        "build_version": context.erp_build_version or context.build_version,
        "erp_build_version": context.erp_build_version or context.build_version,
        "automation_git_version": context.automation_git_version or context.code_version or context.commit_sha,
        "script_digest": context.script_digest,
        "plan_fingerprint": context.plan_fingerprint,
        "execution_scope_digest": context.execution_scope_digest,
        "completed_scenarios": len(completed),
        "unique_completed_scenarios": len(completed),
        "executed_scenarios": len({row["scenario_id"] for row in results if row.get("call_observed")}),
        "attempt_records": len(results),
        "attempt_count": len(results),
        "retry_initial_failure_scenarios": retried_after_failure,
        "attempt_status_counts": counts,
        "current_scenario_status_counts": final_counts,
        "evidence_complete": evidence_complete,
        "evidence_error": evidence_error,
        "worker_errors": worker_errors,
        "process_exit_code": exitstatus,
        "pytest_exitstatus": exitstatus,
        "plan_path": "execution-plan.json" if scope == "global" else "../master/execution-plan.json",
        "result_path": "scenario-results.jsonl",
        "verification_state": "COLLECT_ONLY" if collect_only else "INCOMPLETE",
    }
    if scope == "global":
        summary["planned_scenarios"] = len(plan.scenarios)
        summary["not_executed_scenarios"] = not_executed
        summary["current_scenario_results"] = [final_attempts[key] for key in sorted(final_attempts)]
        try:
            summary["quality_gate"] = evaluate_scenario_quality_gate(
                plan,
                results,
                integrity_error_count=len(worker_errors) + int(bool(evidence_error or not evidence_complete)),
            )
        except Exception as exc:
            summary["quality_gate_error"] = type(exc).__name__
        statuses_complete = all(
            row["status"] in {ScenarioStatus.PASS.value, ScenarioStatus.FAIL.value} for row in results
        )
        integrity_complete = evidence_complete and not evidence_error and not worker_errors
        if (
            not collect_only
            and not not_executed
            and statuses_complete
            and integrity_complete
            and "quality_gate_error" not in summary
            and exitstatus in {0, 1}
        ):
            summary["verification_state"] = "COMPLETE"
    else:
        summary["collected_scenarios"] = len(plan.scenarios)
        summary["observed_scenarios"] = len(completed)
        summary["not_observed_in_worker"] = [
            scenario.scenario_id for scenario in plan.scenarios if scenario.scenario_id not in completed
        ]
        summary["global_conclusion"] = "DEFERRED_TO_CONTROLLER"
        summary["verification_state"] = "WORKER_LOCAL"
    return summary


def execution_plan_from_dict(data: dict[str, Any]) -> ExecutionPlan:
    scenarios = tuple(
        ScenarioPlan(
            scenario_id=str(row["scenario_id"]),
            requirement_id=str(row["requirement_id"]),
            title=str(row["title"]),
            priority=row.get("priority"),
            case_id=row.get("case_id"),
            case_version=row.get("case_version"),
            defect_id=row.get("defect_id"),
            scenario_signature=row.get("scenario_signature"),
            script_digest=row.get("script_digest"),
            nodeid=row.get("nodeid"),
            checkpoint_ids=tuple(row.get("checkpoint_ids", ())),
            dependencies=tuple(row.get("dependencies", ())),
            selection_reason=row.get("selection_reason"),
            mapping_gaps=tuple(row.get("mapping_gaps", ())),
        )
        for row in data.get("scenarios", [])
    )
    return ExecutionPlan(
        run_id=str(data["run_id"]),
        environment=str(data["environment"]),
        entrypoint=str(data["entrypoint"]),
        scenarios=scenarios,
        collected_test_count=int(data["collected_test_count"]),
        created_at=str(data["created_at"]),
        plan_version=data.get("plan_version"),
        selection_reason=data.get("selection_reason", "Selected by the current pytest invocation."),
        checkpoint_ids=tuple(data.get("checkpoint_ids", ())),
        dependencies=tuple(data.get("dependencies", ())),
        mapping_gaps=tuple(data.get("mapping_gaps", ())),
        erp_build_version=data.get("erp_build_version", data.get("build_version")),
        automation_git_version=data.get("automation_git_version"),
        script_digest=data.get("script_digest"),
        plan_fingerprint=data.get("plan_fingerprint"),
        execution_scope_digest=data.get("execution_scope_digest"),
    )
