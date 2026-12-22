#!/usr/bin/env python3
"""
运行回归测试并生成可视化报告
"""

import argparse
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
HARNESS_ROOT = PROJECT_ROOT
sys.path.insert(0, str(PROJECT_ROOT))

from modules.auto_test.account_manager import ALIASES, scope
from tools.report_generator import run_regression_tests
from tools.requirement_history import legacy_failure_evidence


def _case_ids(value: str) -> list[str]:
    return re.findall(r"[^,，、\s]+", value or "")


def _resolve_erp_build_version(environment: str, explicit: str | None) -> str | None:
    value = (explicit or os.getenv(f"{environment.upper()}_ERP_BUILD_VERSION") or "").strip()
    if value.startswith("local-code:"):
        raise ValueError("automation code digest cannot be used as an ERP build version")
    return value or None


def _build_execution_provenance(
    *,
    environment: str,
    build_version: str | None,
    plan_fingerprint: str,
    scenarios: list[dict],
    cases: list[dict],
    project_root: Path,
) -> dict:
    """Keep ERP deployment identity separate from automation and plan identity."""
    erp_build_version = _resolve_erp_build_version(environment, build_version)
    automation_git_version = os.getenv("GITHUB_SHA", "").strip() or None
    if not automation_git_version:
        try:
            completed = subprocess.run(
                ["git", "rev-parse", "--verify", "HEAD"],
                cwd=project_root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=5,
                check=False,
            )
            if completed.returncode == 0:
                automation_git_version = completed.stdout.strip() or None
        except (OSError, subprocess.TimeoutExpired):
            pass
    script_digests = {
        str(row.get("case_id")): str(row.get("script_digest"))
        for row in cases
        if row.get("case_id") and row.get("script_digest")
    }
    script_digest = (
        hashlib.sha256(json.dumps(script_digests, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
        if script_digests
        else None
    )
    scope = [
        {
            "scenario_id": str(row.get("scenario_id")),
            "case_id": str(row.get("case_id") or ""),
            "case_version": row.get("case_version"),
            "script_digest": row.get("script_digest"),
            "checkpoint_ids": sorted(str(value) for value in row.get("checkpoint_ids", [])),
        }
        for row in scenarios
    ]
    execution_scope_digest = hashlib.sha256(
        json.dumps(scope, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return {
        "erp_build_version": erp_build_version,
        "automation_git_version": automation_git_version,
        "script_digest": script_digest,
        "script_digests": script_digests,
        "plan_fingerprint": plan_fingerprint,
        "execution_scope_digest": execution_scope_digest,
    }


def _resolve_simulation_root(value: str | Path | None) -> Path | None:
    if value is None:
        return None
    sandbox = (PROJECT_ROOT / ".runtime" / "simulations").resolve()
    raw = Path(value)
    candidate = raw if raw.is_absolute() else PROJECT_ROOT / raw
    absolute = Path(os.path.abspath(candidate))
    if not absolute.is_relative_to((PROJECT_ROOT / ".runtime" / "simulations").absolute()):
        raise ValueError("simulation root must stay under .runtime/simulations")
    cursor = PROJECT_ROOT / ".runtime" / "simulations"
    if (PROJECT_ROOT / ".runtime").is_symlink() or cursor.is_symlink():
        raise ValueError("simulation root cannot use a symlinked runtime directory")
    for part in absolute.relative_to((PROJECT_ROOT / ".runtime" / "simulations").absolute()).parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise ValueError("simulation root cannot contain symlinks")
    resolved = absolute.resolve()
    if resolved == sandbox or not resolved.is_relative_to(sandbox):
        raise ValueError("simulation root must be a named directory under .runtime/simulations")
    if (resolved / ".runtime").is_symlink():
        raise ValueError("simulation runtime directory cannot be a symlink")
    return resolved


def _checkpoint_ids(value: str) -> tuple[list[str], list[str]]:
    tokens = [token for token in re.split(r"[,，、;；\s]+", value or "") if token]
    valid = [token for token in tokens if re.fullmatch(r"[A-Z][A-Z0-9_-]*", token, flags=re.ASCII)]
    return valid, [token for token in tokens if token not in valid]


def _script_mapping(case_id: str, case: dict, project_root: Path) -> dict:
    script_id = str(case.get("script", "") or "")
    path_text, separator, node_name = script_id.partition("::")
    script_digest = None
    if not script_id:
        status = "SCRIPT_REFERENCE_MISSING"
        script_file_exists = False
    else:
        script_path = (project_root / path_text).resolve()
        allowed = (project_root / "modules/auto_test/tests").resolve()
        script_file_exists = script_path.is_file()
        if not script_path.is_relative_to(allowed):
            status = "SCRIPT_OUTSIDE_REGISTERED_TEST_ROOT"
        elif not script_file_exists or script_path.suffix != ".py":
            status = "SCRIPT_FILE_MISSING"
        elif not separator or not node_name.strip():
            status = "PYTEST_NODE_REFERENCE_MISSING"
        else:
            status = "REGISTERED_NODE_REFERENCE"
            try:
                script_digest = hashlib.sha256(script_path.read_bytes()).hexdigest()
            except OSError:
                status = "SCRIPT_FILE_UNREADABLE"
    return {
        "case_id": case_id,
        "case_version": case.get("version"),
        "script_digest": script_digest,
        "registered_script_digest": case.get("script_digest"),
        "script_snapshot_matches": bool(
            case.get("script_digest") and script_digest and case.get("script_digest") == script_digest
        ),
        "script_id": script_id or None,
        "mapping_status": status,
        "script_file_exists": script_file_exists,
        "node_collectable": False,
        "stable_identity_match": False,
        "checkpoint_mapping_complete": False,
        "collection_verified": False,
    }


def _coverage_rate(completed: int, planned: int) -> dict:
    return {
        "completed_scenarios": completed,
        "planned_scenarios": planned,
        "rate": round(completed / planned, 4) if planned else None,
        "complete": bool(planned) and completed == planned,
        "status": "MEASURED" if planned else "NOT_APPLICABLE",
    }


def _verify_registered_node(
    mapping: dict,
    scenario_id: str,
    checkpoint_ids: list[str],
    project_root: Path,
    environment: str = "test",
    simulation_root: Path | None = None,
) -> dict:
    """Collect one exact registered node in a local pytest process; never run its body."""
    if mapping.get("mapping_status") != "REGISTERED_NODE_REFERENCE":
        return {
            "node_collectable": False,
            "stable_identity_match": False,
            "checkpoint_mapping_complete": False,
            "checkpoint_mapping_status": "NOT_CHECKED",
            "collection_verified": False,
            "collection_status": mapping.get("mapping_status"),
        }
    script_id = str(mapping["script_id"])
    path_text, _, node_name = script_id.partition("::")
    normalized_path = path_text.replace("\\", "/")
    node_ref = f"{normalized_path}::{node_name}"
    run_id = f"coverage-{uuid.uuid4().hex[:14]}"
    env = os.environ.copy()
    env.pop("AUTO_TEST_AUTHORIZED", None)
    env.pop("AUTHORIZED_BY", None)
    env.pop("AUTHORIZED_AT", None)
    env.pop("AUTO_TEST_SIMULATION", None)
    env.pop("TEST_ERP_SIMULATION_ROOT", None)
    python_path = [str(HARNESS_ROOT), env.get("PYTHONPATH", "")]
    env.update(
        {
            "AUTO_TEST_COLLECT_ONLY": "true",
            "TEST_ENV": environment,
            "TEST_RUN_ID": run_id,
            "PYTEST_ADDOPTS": "",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONPATH": os.pathsep.join(value for value in python_path if value),
        }
    )
    if simulation_root is not None:
        env["AUTO_TEST_SIMULATION"] = "true"
        env["TEST_ERP_SIMULATION_ROOT"] = str(simulation_root)
    command = [
        sys.executable,
        "-m",
        "pytest",
        "-c",
        str(HARNESS_ROOT / "pytest.ini"),
        "--rootdir",
        str(project_root),
        "--env",
        environment,
        "--collect-only",
        "-q",
        node_ref,
    ]
    try:
        completed = subprocess.run(
            command,
            cwd=project_root,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {
            "node_collectable": False,
            "stable_identity_match": False,
            "checkpoint_mapping_complete": False,
            "checkpoint_mapping_status": "NOT_CHECKED",
            "collection_verified": False,
            "collection_status": "COLLECTION_TIMEOUT",
            "collection_run_id": run_id,
        }
    if completed.returncode != 0:
        return {
            "node_collectable": False,
            "stable_identity_match": False,
            "checkpoint_mapping_complete": False,
            "checkpoint_mapping_status": "NOT_CHECKED",
            "collection_verified": False,
            "collection_status": "COLLECTION_FAILED",
            "collection_exit_code": completed.returncode,
            "collection_run_id": run_id,
        }

    reports_root = (
        simulation_root / ".runtime" / "reports" if simulation_root is not None else HARNESS_ROOT / ".runtime/reports"
    )
    reports = reports_root / "runs" / run_id / "master"
    try:
        plan = json.loads((reports / "execution-plan.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {
            "node_collectable": True,
            "stable_identity_match": False,
            "checkpoint_mapping_complete": False,
            "checkpoint_mapping_status": "NOT_CHECKED",
            "collection_verified": False,
            "collection_status": "STABLE_MARKERS_UNAVAILABLE",
            "collection_run_id": run_id,
        }
    collected_test_count = plan.get("collected_test_count")
    if isinstance(collected_test_count, bool) or not isinstance(collected_test_count, int) or collected_test_count < 1:
        return {
            "node_collectable": False,
            "stable_identity_match": False,
            "checkpoint_mapping_complete": False,
            "checkpoint_mapping_status": "NOT_CHECKED",
            "collection_verified": False,
            "collection_status": "PYTEST_NODE_MISMATCH",
            "collection_run_id": run_id,
        }
    matches = [row for row in plan.get("scenarios", []) if row.get("scenario_id") == scenario_id]
    if len(matches) != 1:
        return {
            "node_collectable": True,
            "stable_identity_match": False,
            "checkpoint_mapping_complete": False,
            "checkpoint_mapping_status": "NOT_CHECKED",
            "collection_verified": False,
            "collection_status": "STABLE_SCENARIO_MISMATCH",
            "collection_run_id": run_id,
        }
    collected = matches[0]
    actual_checkpoints = set(collected.get("checkpoint_ids", []))
    missing = sorted(set(checkpoint_ids) - actual_checkpoints)
    node_matches = str(collected.get("nodeid", "")).replace("\\", "/").endswith(node_ref)
    if not node_matches:
        return {
            "node_collectable": True,
            "stable_identity_match": False,
            "checkpoint_mapping_complete": False,
            "checkpoint_mapping_status": "NOT_CHECKED",
            "collection_verified": False,
            "collection_status": "PYTEST_NODE_MISMATCH",
            "collection_run_id": run_id,
        }
    checkpoint_mapping_complete = bool(checkpoint_ids) and not missing
    return {
        "node_collectable": True,
        "stable_identity_match": True,
        "checkpoint_mapping_complete": checkpoint_mapping_complete,
        "checkpoint_mapping_status": "COMPLETE" if checkpoint_mapping_complete else "MISSING_CHECKPOINTS",
        "missing_checkpoint_ids": missing,
        "collection_verified": True,
        "collection_status": "COLLECTED",
        "collection_run_id": run_id,
        "collected_nodeid": collected.get("nodeid"),
        "collected_checkpoint_ids": sorted(actual_checkpoints),
    }


def _normalize_report_name(value: object) -> str:
    return str(value or "").replace("\\", "/").lstrip("./")


def _safe_runtime_report_path(reports_root: Path, reference: object) -> Path | None:
    normalized = str(reference or "").replace("\\", "/")
    parts = [part for part in normalized.split("/") if part]
    if not parts or Path(normalized).is_absolute() or any(part in {".", ".."} for part in parts):
        return None
    base = reports_root.resolve()
    candidate = base.joinpath(*parts)
    cursor = base
    for part in parts:
        cursor = cursor / part
        if cursor.is_symlink():
            return None
    try:
        resolved = candidate.resolve()
    except OSError:
        return None
    if not resolved.is_relative_to(base) or not resolved.is_file():
        return None
    return resolved


def _checkpoint_event_is_current(
    reports_root: Path,
    reference: object,
    *,
    run_id: str,
    attempt_id: str,
    stable_scenario_id: str,
) -> bool:
    text = str(reference or "")
    if "#" not in text:
        return False
    path_text, event_id = text.rsplit("#", 1)
    normalized = path_text.replace("\\", "/")
    if not event_id or not normalized.endswith("/test-attempts.jsonl"):
        return False
    if not normalized.startswith("runs/"):
        normalized = f"runs/{run_id}/{normalized.lstrip('/')}"
    path = _safe_runtime_report_path(reports_root, normalized)
    if path is None:
        return False
    try:
        events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    except (OSError, ValueError):
        return False
    return any(
        event.get("event_id") == event_id
        and event.get("run_id") == run_id
        and event.get("scenario_id") == stable_scenario_id
        and event.get("phase") == "call"
        and event.get("scenario_attempt_id") == attempt_id
        for event in events
    )


def _verified_checkpoint_attempt(
    reports_root: Path,
    references: list,
    *,
    scene: dict,
    checkpoint_ids: list[str],
    archived_status: str,
    changed_reports: set[str],
    missing_reports: set[str],
    current_build_version: str | None = None,
    environment: str | None = None,
) -> tuple[bool | None, str | None]:
    if not checkpoint_ids:
        return None, "stable_required_checkpoints_unavailable"
    normalized_refs = [_normalize_report_name(value) for value in references]
    if not normalized_refs or any(not value for value in normalized_refs):
        return None, "archived_evidence_reference_missing"
    if any(value in changed_reports for value in normalized_refs):
        return None, "archived_evidence_changed_since_review"
    if any(value in missing_reports for value in normalized_refs):
        return None, "archived_evidence_file_missing"

    evidence_row = None
    for reference in normalized_refs:
        path = _safe_runtime_report_path(reports_root, reference)
        if path is None:
            return None, "archived_evidence_path_unavailable"
        try:
            report = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        result_rows = report.get("结果", report.get("results", {})) if isinstance(report, dict) else {}
        candidate = result_rows.get(scene["id"]) if isinstance(result_rows, dict) else None
        if isinstance(candidate, dict):
            evidence_row = candidate
            break
    if evidence_row is None:
        return None, "structured_scenario_evidence_unavailable"

    source_status = str(evidence_row.get("状态", evidence_row.get("status", "")))
    allowed_source_statuses = {
        "通过": {"通过", "PASS"},
        "失败": {"缺陷", "失败", "FAIL"},
    }
    if source_status not in allowed_source_statuses.get(archived_status, set()):
        return None, "archived_result_conflicts_with_source_report"
    manifest = evidence_row.get("检查点证据", evidence_row.get("checkpoint_evidence"))
    if not isinstance(manifest, dict):
        return None, "checkpoint_evidence_manifest_unavailable"
    if environment and manifest.get("environment") != environment:
        return None, "checkpoint_evidence_environment_mismatch"
    if manifest.get("scenario_signature") != scene.get("signature"):
        return None, "checkpoint_evidence_plan_version_mismatch"
    if not current_build_version or current_build_version.startswith("local-code:"):
        return None, "current_erp_build_version_unknown"
    if not manifest.get("build_version") or str(manifest["build_version"]).startswith("local-code:"):
        return None, "archived_erp_build_version_unknown"
    if manifest.get("build_version") != current_build_version:
        return None, "erp_build_version_mismatch"
    mappings = scene.get("script_mappings", [])
    if not isinstance(mappings, list) or len(mappings) != 1:
        return None, "current_script_mapping_unavailable"
    current_mapping = mappings[0]
    current_script_digest = current_mapping.get("script_digest")
    if not current_script_digest:
        return None, "current_script_digest_unavailable"
    if evidence_row.get("script_digest") != current_script_digest:
        return None, "script_digest_mismatch"
    if evidence_row.get("case_id") != current_mapping.get("case_id"):
        return None, "case_mapping_changed"
    if evidence_row.get("case_version") != current_mapping.get("case_version"):
        return None, "case_version_changed"
    run_id = str(manifest.get("run_id", ""))
    attempt_id = str(manifest.get("attempt_id", ""))
    if not run_id or not attempt_id:
        return None, "checkpoint_evidence_attempt_identity_missing"
    raw_checkpoints = manifest.get("checkpoints")
    if not isinstance(raw_checkpoints, list):
        return None, "checkpoint_evidence_rows_unavailable"
    by_id: dict[str, dict] = {}
    for row in raw_checkpoints:
        if not isinstance(row, dict) or not isinstance(row.get("checkpoint_id"), str):
            return None, "checkpoint_evidence_row_invalid"
        checkpoint_id = row["checkpoint_id"]
        if checkpoint_id in by_id:
            return None, "checkpoint_evidence_duplicate_id"
        by_id[checkpoint_id] = row
    if any(checkpoint_id not in by_id for checkpoint_id in checkpoint_ids):
        return False, "required_checkpoint_evidence_incomplete"

    checkpoint_statuses = []
    stable_scenario_id = f"{scene.get('requirement_id', '')}:{scene['id']}"
    for checkpoint_id in checkpoint_ids:
        row = by_id[checkpoint_id]
        status = row.get("status")
        valid_statuses = {
            "PASS",
            "FAIL",
            "NOT_APPLICABLE",
            "PARTIAL",
            "DATA_NOT_READY",
            "BLOCKED",
            "ERROR",
            "NOT_EXECUTED",
        }
        if status not in valid_statuses:
            return None, "checkpoint_evidence_status_invalid"
        if not row.get("evidence"):
            return None, "checkpoint_evidence_reference_missing"
        if status == "FAIL" and not str(row.get("reason", "")).strip():
            return None, "checkpoint_failure_reason_missing"
        if status == "NOT_APPLICABLE" and not row.get("applicability_basis"):
            return None, "checkpoint_applicability_basis_missing"
        if not row.get("attempt_event_id") or not _checkpoint_event_is_current(
            reports_root,
            row.get("attempt_evidence"),
            run_id=run_id,
            attempt_id=attempt_id,
            stable_scenario_id=stable_scenario_id,
        ):
            return None, "checkpoint_attempt_event_unverifiable"
        checkpoint_statuses.append(status)

    complete_statuses = {"PASS", "FAIL", "NOT_APPLICABLE"}
    if not set(checkpoint_statuses) <= complete_statuses:
        return False, "required_checkpoint_evidence_incomplete"
    if archived_status == "通过":
        if "FAIL" in checkpoint_statuses or "PASS" not in checkpoint_statuses:
            return None, "archived_pass_conflicts_with_checkpoint_evidence"
        return True, None
    if "FAIL" not in checkpoint_statuses:
        return None, "archived_failure_conflicts_with_checkpoint_evidence"
    return True, None


def _environment_scene_scope(
    cumulative: object,
    environment: str,
    planned_scene_ids: set[str],
) -> tuple[set[str] | None, str | None]:
    if not isinstance(cumulative, dict):
        return None, "environment_cumulative_history_unavailable"
    summary = cumulative.get(environment)
    if not isinstance(summary, dict):
        return None, "environment_cumulative_history_unavailable"
    scope_count = summary.get("范围")
    passed = summary.get("已通过")
    pending = summary.get("待核")
    if (
        isinstance(scope_count, bool)
        or not isinstance(scope_count, int)
        or not isinstance(passed, list)
        or not isinstance(pending, list)
        or any(not isinstance(value, str) for value in passed + pending)
        or len(set(passed + pending)) != len(passed) + len(pending)
    ):
        return None, "environment_scope_evidence_invalid"
    scene_ids = set(passed + pending)
    if len(scene_ids) != scope_count or not scene_ids <= planned_scene_ids:
        return None, "environment_scope_does_not_match_current_plan"
    if environment == "test" and scene_ids != planned_scene_ids:
        return None, "test_cumulative_scope_is_incomplete"
    return scene_ids, None


def _verification_coverage_metrics(
    *,
    archive: dict,
    scenarios: list[dict],
    environment: str,
    project_root: Path,
    current_build_version: str | None = None,
) -> tuple[dict, dict, set[str] | None]:
    ledger = archive.get("测试档案", {}) if isinstance(archive, dict) else {}
    cumulative = ledger.get("累计") if isinstance(ledger, dict) else None
    planned_ids = {str(scene["id"]) for scene in scenarios}
    scoped_ids, scope_gap = _environment_scene_scope(cumulative, environment, planned_ids)
    if scoped_ids is None:
        metric = {
            "completed_scenarios": None,
            "completed_pass_scenarios": None,
            "completed_failure_scenarios": None,
            "planned_scenarios": None,
            "rate": None,
            "complete": False,
            "status": "NOT_COMPUTABLE",
            "gaps": [scope_gap or "environment_scope_unavailable"],
        }
        return metric, dict(metric, completed_scenarios=None, completed_pass_scenarios=None), None, set(), set()
    if not scoped_ids:
        metric = {
            "completed_scenarios": 0,
            "completed_pass_scenarios": 0,
            "completed_failure_scenarios": 0,
            "planned_scenarios": 0,
            "rate": None,
            "complete": False,
            "status": "NOT_APPLICABLE",
            "gaps": [],
        }
        return metric, dict(metric, completed_scenarios=0, completed_failure_scenarios=None), scoped_ids, set(), set()

    summary = cumulative[environment]
    records = summary.get("场景", {})
    if not isinstance(records, dict):
        metric = {
            "completed_scenarios": None,
            "completed_pass_scenarios": None,
            "completed_failure_scenarios": None,
            "planned_scenarios": len(scoped_ids),
            "rate": None,
            "complete": False,
            "status": "NOT_COMPUTABLE",
            "gaps": ["environment_scenario_records_invalid"],
        }
        return (
            metric,
            dict(metric, completed_scenarios=None, completed_failure_scenarios=None),
            scoped_ids,
            set(),
            set(),
        )

    report_root = project_root / ".runtime" / "reports"
    changed_reports = {_normalize_report_name(value) for value in ledger.get("新增或变更报告", [])}
    missing_reports = {_normalize_report_name(value) for value in ledger.get("原报告缺失", [])}
    scenarios_by_id = {str(scene["id"]): scene for scene in scenarios}
    complete_pass: set[str] = set()
    complete_failure: set[str] = set()
    gaps: list[str] = []
    uncomputable: list[str] = []
    for scene_id in sorted(scoped_ids):
        archived = records.get(scene_id)
        if not isinstance(archived, dict):
            gaps.append(f"{scene_id}: not executed in {environment}")
            continue
        archived_status = str(archived.get("结果", ""))
        if archived_status not in {"通过", "失败"}:
            gaps.append(f"{scene_id}: {archived_status or 'no result'}")
            continue
        scene = scenarios_by_id.get(scene_id)
        if scene is None:
            uncomputable.append(f"{scene_id}: current plan scene unavailable")
            continue
        checkpoint_ids, invalid_ids = _checkpoint_ids(scene.get("fields", {}).get("检查点", ""))
        if invalid_ids:
            uncomputable.append(f"{scene_id}: invalid required checkpoint IDs")
            continue
        complete, reason = _verified_checkpoint_attempt(
            report_root,
            archived.get("依据", []),
            scene=scene,
            checkpoint_ids=checkpoint_ids,
            archived_status=archived_status,
            changed_reports=changed_reports,
            missing_reports=missing_reports,
            current_build_version=current_build_version,
            environment=environment,
        )
        if complete is None:
            uncomputable.append(f"{scene_id}: {reason or 'evidence unavailable'}")
        elif not complete:
            gaps.append(f"{scene_id}: required evidence incomplete ({reason})")
        elif archived_status == "通过":
            complete_pass.add(scene_id)
        else:
            complete_failure.add(scene_id)

    planned = len(scoped_ids)
    if uncomputable:
        completion = {
            "completed_scenarios": None,
            "completed_pass_scenarios": None,
            "completed_failure_scenarios": None,
            "planned_scenarios": planned,
            "rate": None,
            "complete": False,
            "status": "NOT_COMPUTABLE",
            "gaps": sorted(set(gaps + uncomputable)),
        }
        pass_rate = {
            "completed_scenarios": None,
            "completed_pass_scenarios": None,
            "completed_failure_scenarios": None,
            "planned_scenarios": planned,
            "rate": None,
            "complete": False,
            "status": "NOT_COMPUTABLE",
            "gaps": sorted(set(gaps + uncomputable)),
        }
    else:
        completed = len(complete_pass | complete_failure)
        completion = {
            "completed_scenarios": completed,
            "completed_pass_scenarios": len(complete_pass),
            "completed_failure_scenarios": len(complete_failure),
            "planned_scenarios": planned,
            "rate": round(completed / planned, 4),
            "complete": completed == planned,
            "status": "MEASURED",
            "gaps": sorted(gaps),
        }
        pass_rate = {
            "completed_scenarios": len(complete_pass),
            "completed_pass_scenarios": len(complete_pass),
            "completed_failure_scenarios": 0,
            "planned_scenarios": planned,
            "rate": round(len(complete_pass) / planned, 4),
            "complete": len(complete_pass) == planned,
            "status": "MEASURED",
            "gaps": sorted(gaps),
        }
    return completion, pass_rate, scoped_ids, complete_pass, complete_failure


def _build_requirement_view(
    requirement_id: str,
    *,
    coverage: bool,
    environment: str = "test",
    simulation_root: Path | None = None,
    build_version: str | None = None,
) -> dict:
    """Read a formal requirement plan and its registered automation links without writes."""
    from tools.plan_to_html import dossier, parse_plan
    from tools.test_portfolio import registry_index

    root = (simulation_root / "workspace") if simulation_root is not None else PROJECT_ROOT / "workspace"
    archive = dossier(root, requirement_id, personal=False)
    plan_path = Path(archive["最新计划"]) if archive.get("最新计划") else None
    if environment not in {"test", "uat"}:
        raise ValueError("environment must be test or uat")
    build_version = _resolve_erp_build_version(environment, build_version)
    mode = "coverage" if coverage else "plan"
    if plan_path is None:
        return {
            "schema_version": 1,
            "mode": mode,
            "requirement_id": requirement_id,
            "environment": environment,
            "status": "PLAN_UNAVAILABLE",
            "business_acceptance": False,
            "plan": None,
            "scenarios": [],
            "gaps": ["formal_requirement_plan_unavailable"],
        }

    parsed = parse_plan(plan_path.read_text(encoding="utf-8-sig"))
    for scene in parsed["scenes"]:
        scene["requirement_id"] = requirement_id
    registry_path = (
        simulation_root / "data/private/case_registry.sqlite3"
        if simulation_root is not None
        else PROJECT_ROOT / "data/private/case_registry.sqlite3"
    )
    registry = registry_index(registry_path)
    script_root = simulation_root or PROJECT_ROOT
    registered = registry.get(requirement_id, {})
    referenced_cases: set[str] = set()
    scenarios = []
    for scene in parsed["scenes"]:
        fields = scene.get("fields", {})
        linked_case_ids = _case_ids(fields.get("关联用例", ""))
        referenced_cases.update(linked_case_ids)
        mappings = [
            _script_mapping(case_id, registered[case_id], script_root)
            for case_id in linked_case_ids
            if case_id in registered
        ]
        missing_cases = [case_id for case_id in linked_case_ids if case_id not in registered]
        if not linked_case_ids:
            mapping_gaps = ["registered_case_not_linked"]
        else:
            mapping_gaps = []
        if missing_cases:
            mapping_gaps.append("linked_case_not_registered_for_requirement")
        if any(row["mapping_status"] != "REGISTERED_NODE_REFERENCE" for row in mappings):
            mapping_gaps.append("script_or_node_reference_incomplete")
        if any(row.get("script_snapshot_matches") is not True for row in mappings):
            mapping_gaps.append("registered_script_snapshot_changed")
        mapping_gaps.append("pytest_collection_not_verified")
        checkpoint_ids, invalid_checkpoint_ids = _checkpoint_ids(fields.get("检查点", ""))
        if not checkpoint_ids:
            mapping_gaps.append("stable_checkpoint_ids_not_defined")
        if invalid_checkpoint_ids:
            mapping_gaps.append("invalid_stable_checkpoint_ids")
        if coverage:
            stable_id = f"{requirement_id}:{scene['id']}"
            for mapping in mappings:
                mapping.update(
                    _verify_registered_node(
                        mapping,
                        stable_id,
                        checkpoint_ids,
                        script_root,
                        environment=environment,
                        simulation_root=simulation_root,
                    )
                )
            mapping_gaps = [gap for gap in mapping_gaps if gap != "pytest_collection_not_verified"]

        checkpoint_definition_complete = bool(checkpoint_ids) and not invalid_checkpoint_ids
        case_association_complete = (
            bool(linked_case_ids) and not missing_cases and len(mappings) == len(linked_case_ids)
        )
        script_registered = case_association_complete and all(
            mapping["mapping_status"] == "REGISTERED_NODE_REFERENCE" for mapping in mappings
        )
        script_file_exists = bool(mappings) and all(mapping.get("script_file_exists") is True for mapping in mappings)
        node_collectable = script_registered and all(mapping.get("node_collectable") is True for mapping in mappings)
        stable_identity_match = script_registered and all(
            mapping.get("stable_identity_match") is True for mapping in mappings
        )
        script_executable = (
            script_registered
            and node_collectable
            and stable_identity_match
            and all(mapping.get("script_snapshot_matches") is True for mapping in mappings)
        )
        checkpoint_mapping_complete = (
            checkpoint_definition_complete
            and script_registered
            and all(mapping.get("checkpoint_mapping_complete") is True for mapping in mappings)
        )
        automated_covered = script_executable and checkpoint_mapping_complete
        if coverage and script_registered and not node_collectable:
            mapping_gaps.append("registered_pytest_node_not_collectable")
        if coverage and script_registered and node_collectable and not stable_identity_match:
            mapping_gaps.append("stable_scenario_identity_mismatch")
        if coverage and script_registered and not checkpoint_mapping_complete:
            mapping_gaps.append("required_checkpoint_mapping_incomplete")
        if coverage and not automated_covered:
            mapping_gaps.append("automated_checkpoint_mapping_incomplete")

        scenario_view = {
            "scenario_id": scene["id"],
            "scenario_signature": scene.get("signature"),
            "title": scene["title"],
            "wave": scene.get("wave"),
            "plan_status": scene.get("status"),
            "priority": scene.get("priority"),
            "selection_reason": "Included from the formal plan; no scenario was filtered.",
            "role_scope": fields.get("角色") or fields.get("账号") or None,
            "authorization_scope": fields.get("授权") or fields.get("权限") or None,
            "preconditions": fields.get("前置") or None,
            "data_prerequisite": fields.get("数据") or fields.get("数据准备") or None,
            "validation_steps": fields.get("步骤", []),
            "expected_result": fields.get("通过标准") or None,
            "dependencies": _case_ids(fields.get("依赖场景", "") or fields.get("前置场景", "")),
            "pending_questions": fields.get("待确认") or None,
            "rule_ids": _case_ids(fields.get("规则编号", "")),
            "checkpoint_ids": checkpoint_ids,
            "invalid_checkpoint_ids": invalid_checkpoint_ids,
            "linked_case_ids": linked_case_ids,
            "script_mappings": mappings,
            "unregistered_case_ids": missing_cases,
            "mapping_gaps": mapping_gaps,
            "checkpoint_definition_complete": checkpoint_definition_complete,
            "case_association_complete": case_association_complete,
            "script_registered": script_registered,
            "script_file_exists": script_file_exists,
            "node_collectable": node_collectable,
            "stable_scenario_identity_match": stable_identity_match,
            "script_executable": script_executable,
            "checkpoint_mapping_complete": checkpoint_mapping_complete,
            "automated_coverage_complete": automated_covered,
        }
        scenarios.append(scenario_view)
    unreferenced_cases = sorted(set(registered) - referenced_cases)
    result = {
        "schema_version": 1,
        "mode": mode,
        "requirement_id": requirement_id,
        "environment": environment,
        "simulation": simulation_root is not None,
        "status": "PLAN_AVAILABLE",
        "business_acceptance": False,
        "execution_authorization": {
            "required": True,
            "checked": False,
            "environment": environment,
            "scope": "requirement-scoped pytest execution",
        },
        "plan": {
            "file": plan_path.name,
            "revision": parsed.get("revision") or None,
            "plan_signature": hashlib.sha256(
                json.dumps(
                    [scene.get("signature") for scene in parsed["scenes"]],
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest(),
            "stage": parsed.get("stage"),
            "scope": parsed.get("scope", {}),
            "pending_items": parsed.get("pending", {}).get("rows", []),
        },
        "scenarios": scenarios,
        "unreferenced_registered_case_ids": unreferenced_cases,
        "gaps": sorted({gap for scenario in scenarios for gap in scenario["mapping_gaps"]}),
    }
    if coverage:
        planned = len(scenarios)
        definitions = sum(scenario["checkpoint_definition_complete"] for scenario in scenarios)
        associated = sum(scenario["case_association_complete"] for scenario in scenarios)
        script_registered = sum(scenario["script_registered"] for scenario in scenarios)
        script_file_exists = sum(scenario["script_file_exists"] for scenario in scenarios)
        node_collectable = sum(scenario["node_collectable"] for scenario in scenarios)
        stable_identity_match = sum(scenario["stable_scenario_identity_match"] for scenario in scenarios)
        script_executable = sum(scenario["script_executable"] for scenario in scenarios)
        checkpoint_mapped = sum(scenario["checkpoint_mapping_complete"] for scenario in scenarios)
        automated = sum(scenario["automated_coverage_complete"] for scenario in scenarios)
        verification_scenes = [
            {
                "id": str(scenario["scenario_id"]),
                "requirement_id": requirement_id,
                "signature": scenario.get("scenario_signature"),
                "fields": {"检查点": ",".join(scenario.get("checkpoint_ids", []))},
                "script_mappings": scenario.get("script_mappings", []),
            }
            for scenario in scenarios
        ]
        actual_verification, requirement_pass, scoped_ids, verified_pass_ids, verified_failure_ids = (
            _verification_coverage_metrics(
                archive=archive,
                scenarios=verification_scenes,
                environment=environment,
                project_root=simulation_root or PROJECT_ROOT,
                current_build_version=build_version,
            )
        )
        for scenario in scenarios:
            scenario["in_environment_scope"] = (
                None if scoped_ids is None else str(scenario["scenario_id"]) in scoped_ids
            )
            scenario["historically_verified_status"] = (
                "通过"
                if scenario["scenario_id"] in verified_pass_ids
                else "失败" if scenario["scenario_id"] in verified_failure_ids else None
            )
        result["coverage"] = {
            "planned_scenarios": planned,
            "environment_scope_scenarios": actual_verification["planned_scenarios"],
            "checkpoint_definition_rate": _coverage_rate(definitions, planned),
            "case_association_rate": _coverage_rate(associated, planned),
            "script_registration_rate": _coverage_rate(script_registered, planned),
            "script_file_existence_rate": _coverage_rate(script_file_exists, planned),
            "node_collectability_rate": _coverage_rate(node_collectable, planned),
            "stable_scenario_identity_rate": _coverage_rate(stable_identity_match, planned),
            "script_executability_rate": _coverage_rate(script_executable, planned),
            "checkpoint_mapping_rate": _coverage_rate(checkpoint_mapped, planned),
            "automation_coverage_rate": _coverage_rate(automated, planned),
            "actual_verification_completion_rate": actual_verification,
            "requirement_pass_rate": requirement_pass,
            "scenarios_with_registered_node_reference": script_registered,
            "scenarios_without_registered_node_reference": planned - script_registered,
            "checkpoint_mapping_complete": bool(planned) and checkpoint_mapped == planned,
            "collection_verified": bool(planned) and script_executable == planned,
            "collection_processes": sum(
                mapping.get("collection_status")
                in {
                    "COLLECTED",
                    "COLLECTION_FAILED",
                    "COLLECTION_TIMEOUT",
                    "STABLE_MARKERS_UNAVAILABLE",
                    "STABLE_SCENARIO_MISMATCH",
                    "PYTEST_NODE_MISMATCH",
                }
                for scenario in scenarios
                for mapping in scenario["script_mappings"]
            ),
            "actual_verification_source": (
                f"cumulative {environment.upper()} dossier with current plan signature, "
                "complete required checkpoints and exact attempt evidence"
            ),
        }
    return result


def _requirement_view_exit_code(view: dict) -> int:
    print(json.dumps(view, ensure_ascii=False, indent=2))
    return 2 if view.get("status") != "PLAN_AVAILABLE" else 0


def _local_scenario_id(value: object) -> str:
    text = str(value or "")
    return text.partition(":")[2] if ":" in text else text


def _requirement_history_state(archive: dict, environment: str) -> tuple[dict, dict[str, dict], dict[str, str]]:
    ledger = archive.get("测试档案", {}) if isinstance(archive, dict) else {}
    cumulative = ledger.get("累计", {}) if isinstance(ledger, dict) else {}
    env_state = cumulative.get(environment, {}) if isinstance(cumulative, dict) else {}
    records = env_state.get("场景", {}) if isinstance(env_state, dict) else {}
    records = records if isinstance(records, dict) else {}
    open_defects = {
        str(row.get("场景")): str(row.get("缺陷"))
        for row in (ledger.get("缺陷", []) if isinstance(ledger, dict) else [])
        if isinstance(row, dict)
        and row.get("环境") == environment
        and row.get("状态") == "未关闭"
        and row.get("场景")
        and row.get("缺陷")
    }
    return ledger, records, open_defects


def _historical_failure_evidence(
    history: dict,
    scenario_id: str,
    *,
    project_root: Path,
) -> bool:
    if history.get("结果") == "失败":
        return True
    return legacy_failure_evidence(history, scenario_id, project_root / ".runtime" / "reports")


def _select_requirement_scenarios(
    view: dict,
    archive: dict,
    environment: str,
    retest: str | None,
    *,
    project_root: Path = PROJECT_ROOT,
) -> list[dict]:
    ledger, records, open_defects = _requirement_history_state(archive, environment)
    issues = ledger.get("未解决失败")
    issues = issues if isinstance(issues, list) else None
    in_scope = [row for row in view.get("scenarios", []) if row.get("in_environment_scope") is not False]
    selected = []
    for scenario in in_scope:
        scenario_id = str(scenario["scenario_id"])
        local_id = _local_scenario_id(scenario_id)
        history = records.get(local_id)
        status = history.get("结果") if isinstance(history, dict) else None
        scenario_issues = [
            issue for issue in issues or [] if issue["环境"] == environment and issue["场景"] == local_id
        ]
        pending_issues = [
            issue for issue in scenario_issues if issue["状态"] == "待关联" or issue.get("最近执行结果") != "通过"
        ]
        confirmed_failure = (
            bool(pending_issues)
            if issues is not None
            else (
                isinstance(history, dict) and _historical_failure_evidence(history, local_id, project_root=project_root)
            )
        )
        linked_ids = sorted({issue["缺陷"] for issue in scenario_issues if issue.get("缺陷")})
        closed_ids = sorted(
            {
                row["缺陷"]
                for row in ledger.get("缺陷", [])
                if row.get("环境") == environment
                and row.get("场景") == local_id
                and row.get("状态") == "已关闭"
                and row.get("缺陷")
            }
        )
        has_unlinked = any(issue["状态"] == "待关联" for issue in scenario_issues)
        defect_id = (
            (linked_ids[0] if len(linked_ids) == 1 and not has_unlinked else None)
            if issues is not None
            else (
                open_defects.get(local_id)
                or (history.get("缺陷") if confirmed_failure and isinstance(history, dict) else None)
            )
        )
        if retest == "failed":
            if not confirmed_failure:
                continue
            defect_registration_status = "LINKED" if defect_id else "UNLINKED"
            reason = f"confirmed failure with {defect_registration_status.lower()} formal defect in {environment.upper()} history"
        elif retest == "incomplete":
            if scenario.get("historically_verified_status") in {"通过", "失败"}:
                continue
            defect_registration_status = "LINKED" if defect_id else ("UNLINKED" if confirmed_failure else None)
            reason = f"scenario evidence is incomplete or invalid for the current plan/build in {environment.upper()} history"
        else:
            defect_registration_status = "LINKED" if defect_id else ("UNLINKED" if confirmed_failure else None)
            reason = f"included in the {environment.upper()} requirement scope"
        selected.append(
            {
                **scenario,
                "selection_reason": reason,
                "history_status": status,
                "defect_id": defect_id,
                "business_failure_confirmed": confirmed_failure,
                "defect_registration_status": defect_registration_status,
                "retest_candidate": bool(confirmed_failure),
                "unresolved_defect_ids": linked_ids,
                "closed_defect_ids": closed_ids,
                "has_unlinked_failure": has_unlinked,
                "unlinked_failure_count": sum(issue["状态"] == "待关联" for issue in scenario_issues),
            }
        )
    return selected


def _parse_defect_assignments(values: list[str] | None, requirement_id: str) -> dict[str, str]:
    assignments = {}
    for value in values or []:
        scenario, separator, defect_id = value.partition("=")
        if not separator or not scenario or not re.fullmatch(r"[A-Za-z0-9_.:-]+", defect_id, flags=re.ASCII):
            raise ValueError("--defect-id must use SCENARIO=DEFECT_ID with a safe defect identifier")
        if scenario.startswith(requirement_id + ":"):
            scenario = scenario.partition(":")[2]
        if not re.fullmatch(r"S[0-9A-Za-z_-]+", scenario, flags=re.ASCII):
            raise ValueError("--defect-id scenario must match a stable S-number from the requirement plan")
        if scenario in assignments and assignments[scenario] != defect_id:
            raise ValueError(f"conflicting defect IDs were supplied for {scenario}")
        assignments[scenario] = defect_id
    return assignments


def _scenario_result_rows(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
    temporary.replace(path)


def _harness_environment_validation(report_root: Path, expected_environment: str) -> dict:
    from modules.auto_test.core.execution_reporting import validate_harness_environment

    return validate_harness_environment(report_root, expected_environment)


def _cumulative_requirement_gate(
    view: dict,
    archive: dict,
    environment: str,
    project_root: Path,
    current_build_version: str | None,
) -> tuple[dict, dict, dict]:
    from modules.trae_test.orchestrator.release_quality_gate import ReleaseQualityGate
    from tools.report_generator import TestReportGenerator

    parsed_scenes = [
        {
            "id": row["scenario_id"],
            "requirement_id": view["requirement_id"],
            "signature": row.get("scenario_signature"),
            "fields": {"检查点": ",".join(row.get("checkpoint_ids", []))},
            "script_mappings": row.get("script_mappings", []),
        }
        for row in view.get("scenarios", [])
    ]
    completion, pass_rate, scoped_ids, verified_pass, verified_failure = _verification_coverage_metrics(
        archive=archive,
        scenarios=parsed_scenes,
        environment=environment,
        project_root=project_root,
        current_build_version=current_build_version,
    )
    candidates = [row for row in view.get("scenarios", []) if row.get("in_environment_scope") is not False]
    if scoped_ids is not None:
        candidates = [row for row in candidates if row["scenario_id"] in scoped_ids]
    report = TestReportGenerator()
    report.planned_count = len(candidates)
    priorities = {}
    for scenario in candidates:
        scenario_id = str(scenario["scenario_id"])
        priority = scenario.get("priority") or ""
        priorities[scenario_id] = priority
        if scenario_id in verified_pass:
            status = "PASS"
        elif scenario_id in verified_failure:
            status = "FAIL"
        else:
            status = "BLOCKED"
        report.add_test_result(scenario_id, status, "" if status == "PASS" else completion.get("status", "incomplete"))
    gate = (
        ReleaseQualityGate()
        .evaluate(
            cases=[
                {"_registered_name": scenario_id, "优先级": priority} for scenario_id, priority in priorities.items()
            ],
            regression_report=report,
            release_scope="smoke",
            require_regression=True,
            require_p0=any(priority == "P0" for priority in priorities.values()),
            require_cases=False,
        )
        .to_dict()
    )
    ledger = archive.get("测试档案", {})
    unresolved = [
        issue
        for issue in ledger.get("未解决失败", [])
        if issue["环境"] == environment or (environment == "uat" and issue["环境"] == "test")
    ]
    if unresolved:
        gate = {
            **gate,
            "can_deliver": False,
            "status": "BLOCKED",
            "blocking_issues": gate.get("blocking_issues", [])
            + [
                {
                    "code": "UNRESOLVED_FAILURES",
                    "message": f"{len(unresolved)} confirmed failure(s) require association or formal closure",
                    "issues": unresolved,
                }
            ],
        }
    return gate, completion, pass_rate


def _archive_scenario_state(
    result_status: str,
    required: list[str],
    by_checkpoint: dict,
    checkpoint_complete: bool,
    retried_after_failure: bool,
    defect_id: str | None,
) -> tuple[str, str]:
    """Classify execution evidence without treating a retest as formal defect closure."""
    if (
        result_status == "PASS"
        and not retried_after_failure
        and checkpoint_complete
        and all(by_checkpoint[key].get("status") in {"PASS", "NOT_APPLICABLE"} for key in required)
        and any(by_checkpoint[key].get("status") == "PASS" for key in required)
    ):
        return "通过", "复测已通过，等待正式缺陷关闭确认" if defect_id else ""
    if (
        result_status == "FAIL"
        and checkpoint_complete
        and any(by_checkpoint[key].get("status") == "FAIL" for key in required)
    ):
        return "失败", "" if defect_id else "关联真实缺陷编号后按 --retest failed 复测"
    states = {
        "DATA_NOT_READY": ("数据不足", "补足计划所需样本后使用 --retest incomplete"),
        "PARTIAL": ("部分验证", "补齐必要检查点证据后使用 --retest incomplete"),
        "BLOCKED": ("阻断", "解除权限、环境或依赖阻碍后使用 --retest incomplete"),
        "SKIP": ("跳过", "确认跳过原因及场景适用性后补测"),
        "XFAIL": ("待确认", "复核 XFAIL/XPASS 语义和历史缺陷，不自动关闭缺陷"),
        "XPASS": ("待确认", "复核 XFAIL/XPASS 语义和历史缺陷，不自动关闭缺陷"),
        "NOT_APPLICABLE": ("待确认", "全部检查点不适用不能构成有效业务验证"),
        "PASS": ("部分验证", "首次失败后重试通过需复核波动并补充独立验证"),
    }
    return states.get(result_status, ("部分验证", "核对执行和证据完整性后补测"))


def _requirement_execution_exit_code(pytest_exit_code, decision, final_results, archive_error, refresh_warnings):
    if archive_error or refresh_warnings:
        return 2
    if pytest_exit_code == 1 or (
        decision.get("status") == "BLOCKED" and any(row.get("status") == "FAIL" for row in final_results.values())
    ):
        return 1
    if pytest_exit_code != 0 or not decision.get("can_deliver"):
        return 2
    return 0


def _execute_requirement_view(
    requirement_id: str,
    view: dict,
    selected_scenarios: list[dict],
    *,
    environment: str,
    simulation_root: Path | None,
    defect_assignments: dict[str, str],
    build_version: str | None,
) -> int:
    from modules.auto_test.core.execution_auth import ExecutionAuthorizationError, check_authorization
    from modules.auto_test.core.config_manager import get_environment
    from modules.auto_test.core.registered_regression import plan_registered_cases
    from modules.trae_test.orchestrator.release_quality_gate import ReleaseQualityGate
    from modules.trae_test.utils.case_registry import CaseRegistry
    from tools.plan_to_html import dossier, refresh
    from tools.report_generator import TestReportGenerator

    root = simulation_root / "workspace" if simulation_root is not None else PROJECT_ROOT / "workspace"
    report_root = (
        simulation_root / ".runtime" / "reports"
        if simulation_root is not None
        else PROJECT_ROOT / ".runtime" / "reports"
    )
    run_id = uuid.uuid4().hex
    run_dir = report_root / "runs" / run_id / "master"
    requirement_plan_path = run_dir / "requirement-execution-plan.json"
    selected_local_ids = {_local_scenario_id(row["scenario_id"]) for row in selected_scenarios}
    if set(defect_assignments) - selected_local_ids:
        raise ValueError("defect assignments must belong to the selected requirement scenarios")
    if not selected_scenarios:
        open_defects_waiting_for_closure = view.get("open_defects_waiting_for_closure", [])
        print(
            json.dumps(
                {
                    "status": (
                        "OPEN_DEFECTS_REQUIRE_CLOSURE" if open_defects_waiting_for_closure else "NO_RETEST_CANDIDATES"
                    ),
                    "requirement_id": requirement_id,
                    "environment": environment,
                    "simulation": simulation_root is not None,
                    "scenarios": [],
                    "open_defects_waiting_for_closure": open_defects_waiting_for_closure,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 2 if open_defects_waiting_for_closure else 0

    registry_path = (
        simulation_root / "data/private/case_registry.sqlite3"
        if simulation_root is not None
        else PROJECT_ROOT / "data/private/case_registry.sqlite3"
    )
    execution_candidates = []
    excluded = []
    for scenario in selected_scenarios:
        local_id = _local_scenario_id(scenario["scenario_id"])
        mappings = scenario.get("script_mappings", [])
        if not scenario.get("automated_coverage_complete") or len(mappings) != 1 or not scenario.get("checkpoint_ids"):
            excluded.append(
                {
                    "scenario_id": scenario["scenario_id"],
                    "reason": "scenario is not fully mapped to one registered case, script node, and required checkpoints",
                }
            )
            continue
        mapping = mappings[0]
        if not mapping.get("collection_verified") or mapping.get("collection_status") != "COLLECTED":
            excluded.append(
                {"scenario_id": scenario["scenario_id"], "reason": "registered node collection is not verified"}
            )
            continue
        defect_id = defect_assignments.get(local_id) or scenario.get("defect_id")
        if defect_assignments.get(local_id) in scenario.get("closed_defect_ids", []):
            raise ValueError(
                f"{local_id}: defect {defect_id} is closed; confirm reopening or provide a new real defect ID"
            )
        linked_ids = scenario.get("unresolved_defect_ids", [])
        if len(linked_ids) > 1 and not defect_assignments.get(local_id):
            raise ValueError(f"{local_id} has multiple open defects; select one with --defect-id")
        if defect_assignments.get(local_id) and scenario.get("unlinked_failure_count", 0) > 1:
            raise ValueError(
                f"{local_id} has multiple unlinked failures; record the association with 关联失败时间 first"
            )
        if (
            defect_assignments.get(local_id)
            and linked_ids
            and (
                (not scenario.get("has_unlinked_failure") and defect_id not in linked_ids)
                or (scenario.get("has_unlinked_failure") and defect_id in linked_ids)
            )
        ):
            raise ValueError(f"{local_id} defect assignment is ambiguous or conflicts with open historical defects")
        if (
            defect_assignments.get(local_id)
            and scenario.get("defect_id")
            and defect_assignments[local_id] != scenario["defect_id"]
        ):
            raise ValueError(f"supplied defect ID conflicts with the open historical defect for {local_id}")
        execution_candidates.append(
            {
                **scenario,
                "case_id": mapping["case_id"],
                "case_version": mapping["case_version"],
                "script_id": mapping["script_id"],
                "defect_id": defect_id,
            }
        )

    selected_case_ids = [scenario["case_id"] for scenario in execution_candidates]
    selected_cases = []
    registry_error = None
    if selected_case_ids:
        if not registry_path.is_file():
            registry_error = "case_registry_unavailable"
            excluded.extend(
                {"scenario_id": row["scenario_id"], "reason": registry_error} for row in execution_candidates
            )
            execution_candidates = []
        else:
            registry = CaseRegistry(registry_path)
            try:
                selected_cases = plan_registered_cases(
                    registry,
                    selected_case_ids,
                    include_related_p0=False,
                    root=simulation_root or PROJECT_ROOT,
                )
            except ValueError as exc:
                registry_error = f"case_registry_preflight_failed:{type(exc).__name__}"
                excluded.extend(
                    {"scenario_id": row["scenario_id"], "reason": registry_error} for row in execution_candidates
                )
                execution_candidates = []
                selected_cases = []
            by_case = {row["case_id"]: row for row in selected_cases}
            for scenario in execution_candidates:
                case = by_case.get(scenario["case_id"])
                if (
                    case is None
                    or case["requirement_id"] != requirement_id
                    or case["version"] != scenario["case_version"]
                    or case["script_id"] != scenario["script_id"]
                    or not case.get("script_digest")
                ):
                    registry_error = "case_registry_version_or_script_mismatch"
                    excluded.append({"scenario_id": scenario["scenario_id"], "reason": registry_error})
                else:
                    scenario["script_digest"] = case["script_digest"]
            if registry_error:
                execution_candidates = []
                selected_cases = []

    plan_revision = view.get("plan", {}).get("revision") or ""
    plan_signature = view.get("plan", {}).get("plan_signature") or ""
    plan_version = plan_revision or f"sha256:{plan_signature}"
    selected_ids = {row["scenario_id"] for row in execution_candidates}
    case_snapshot_by_id = {row["case_id"]: row for row in selected_cases}
    expected_scope = []
    for scenario in selected_scenarios:
        mapping = scenario.get("script_mappings", [{}])
        case_id = mapping[0].get("case_id") if mapping else None
        case_version = mapping[0].get("case_version") if mapping else None
        local_id = _local_scenario_id(scenario["scenario_id"])
        defect_id = defect_assignments.get(local_id) or scenario.get("defect_id")
        expected_scope.append(
            {
                "scenario_id": f"{requirement_id}:{scenario['scenario_id']}",
                "checkpoint_ids": scenario.get("checkpoint_ids", []),
                "case_id": case_id,
                "case_version": case_version,
                "script_digest": (case_snapshot_by_id.get(case_id) or {}).get("script_digest"),
                "defect_id": defect_id,
                "selection_reason": scenario["selection_reason"],
                "scenario_signature": scenario.get("scenario_signature"),
                "status": "SELECTED" if scenario["scenario_id"] in selected_ids else "NOT_EXECUTABLE",
            }
        )

    script_ids = [scenario["script_id"] for scenario in execution_candidates]
    if len(script_ids) != len(set(script_ids)):
        raise ValueError("more than one stable requirement scenario maps to the same pytest node")
    provenance_scope = [
        {
            "scenario_id": f"{requirement_id}:{row['scenario_id']}",
            "case_id": row.get("case_id"),
            "case_version": row.get("case_version"),
            "script_digest": row.get("script_digest"),
            "checkpoint_ids": row.get("checkpoint_ids", []),
        }
        for row in execution_candidates
    ]
    provenance = _build_execution_provenance(
        environment=environment,
        build_version=build_version,
        plan_fingerprint=plan_signature,
        scenarios=provenance_scope,
        cases=selected_cases,
        project_root=PROJECT_ROOT,
    )
    configured_build = provenance["erp_build_version"]
    plan_document = {
        "schema_version": 1,
        "requirement_id": requirement_id,
        "environment": environment,
        "simulation": simulation_root is not None,
        "run_id": run_id,
        "plan_version": plan_version,
        "plan_signature": plan_signature,
        "build_version": configured_build,
        **provenance,
        "selection_reason": (
            "full requirement scope"
            if all(row.get("history_status") is None for row in selected_scenarios)
            else "selected from environment-specific cumulative history"
        ),
        "planned_scenarios": [f"{requirement_id}:{row['scenario_id']}" for row in selected_scenarios],
        "executable_scenarios": [f"{requirement_id}:{row['scenario_id']}" for row in execution_candidates],
        "not_executable": excluded,
        "scenario_scope": expected_scope,
        "authorization_required": True,
    }
    try:
        _write_json(requirement_plan_path, plan_document)
    except OSError as exc:
        print(
            json.dumps(
                {"status": "PLAN_WRITE_FAILED", "error": type(exc).__name__, "report": str(requirement_plan_path)},
                ensure_ascii=False,
            )
        )
        return 2

    if not execution_candidates:
        report = TestReportGenerator()
        report.planned_count = len(selected_scenarios)
        gate = (
            ReleaseQualityGate()
            .evaluate(
                cases=[
                    {"_registered_name": row["scenario_id"], "优先级": row.get("priority") or ""}
                    for row in selected_scenarios
                ],
                regression_report=report,
                release_scope="smoke",
                require_regression=True,
                require_p0=any(row.get("priority") == "P0" for row in selected_scenarios),
                require_cases=False,
            )
            .to_dict()
        )
        output = {
            "status": "PREFLIGHT_BLOCKED",
            "requirement_id": requirement_id,
            "quality_gate": gate,
            "execution_plan": str(requirement_plan_path),
        }
        _write_json(run_dir / "requirement-run-summary.json", output)
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return 1

    try:
        check_authorization()
        get_environment(environment)
    except ExecutionAuthorizationError:
        outcome = {
            "status": "AUTHORIZATION_REQUIRED",
            "requirement_id": requirement_id,
            "environment": environment,
            "execution_started": False,
            "execution_plan": str(requirement_plan_path),
        }
        _write_json(run_dir / "requirement-run-summary.json", outcome)
        print(json.dumps(outcome, ensure_ascii=False, indent=2))
        return 2
    except Exception as exc:
        outcome = {
            "status": "EXECUTION_PREFLIGHT_FAILED",
            "requirement_id": requirement_id,
            "environment": environment,
            "execution_started": False,
            "error": type(exc).__name__,
            "execution_plan": str(requirement_plan_path),
        }
        _write_json(run_dir / "requirement-run-summary.json", outcome)
        print(json.dumps(outcome, ensure_ascii=False, indent=2))
        return 2
    context = {
        "schema_version": 1,
        "requirement_id": requirement_id,
        "plan_version": plan_version,
        "plan_signature": plan_signature,
        "build_version": configured_build,
        "environment": environment,
        **provenance,
        "simulation": simulation_root is not None,
        "scenario_scope": {
            f"{requirement_id}:{row['scenario_id']}": {
                "case_id": row["case_id"],
                "case_version": row["case_version"],
                "script_digest": row["script_digest"],
                "checkpoint_ids": row["checkpoint_ids"],
                "defect_id": row.get("defect_id"),
                "scenario_signature": row.get("scenario_signature"),
                "selection_reason": row["selection_reason"],
                "mapping_gaps": row.get("mapping_gaps", []),
            }
            for row in execution_candidates
        },
    }
    run_dir.mkdir(parents=True, exist_ok=True)
    _write_json(run_dir / "requirement-execution-context.json", context)
    junit_path = run_dir / "junit.xml"
    command = [
        sys.executable,
        "-m",
        "pytest",
        "-c",
        str(HARNESS_ROOT / "pytest.ini"),
        "--rootdir",
        str(simulation_root or PROJECT_ROOT),
        "--env",
        environment,
        *script_ids,
        "--junitxml",
        str(junit_path),
        "--tb=short",
        "-q",
    ]
    env = os.environ.copy()
    env.update(
        {
            "TEST_ENV": environment,
            "TEST_RUN_ID": run_id,
            "TEST_ENTRYPOINT": "run_regression:requirement",
            "AUTO_TEST_REQUIREMENT_CONTEXT": json.dumps(context, ensure_ascii=False, separators=(",", ":")),
            "PYTEST_ADDOPTS": "",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONPATH": os.pathsep.join(value for value in [str(HARNESS_ROOT), env.get("PYTHONPATH", "")] if value),
        }
    )
    if simulation_root is None:
        env.pop("AUTO_TEST_SIMULATION", None)
        env.pop("TEST_ERP_SIMULATION_ROOT", None)
    else:
        env["AUTO_TEST_SIMULATION"] = "true"
        env["TEST_ERP_SIMULATION_ROOT"] = str(simulation_root)
    started = datetime.now(timezone.utc).isoformat()
    process_error = None
    try:
        completed = subprocess.run(
            command,
            cwd=simulation_root or PROJECT_ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
            check=False,
        )
        pytest_exit_code = completed.returncode
    except subprocess.TimeoutExpired:
        completed = None
        pytest_exit_code = 2
        process_error = "PYTEST_TIMEOUT"
    except OSError as exc:
        completed = None
        pytest_exit_code = 2
        process_error = f"PYTEST_START_FAILED:{type(exc).__name__}"

    if completed is not None:
        try:
            from modules.auto_test.core.logger import redact_sensitive_data

            process_log = redact_sensitive_data("STDOUT\n" + completed.stdout + "\nSTDERR\n" + completed.stderr)
            (run_dir / "pytest-process.log").write_text(
                process_log,
                encoding="utf-8",
            )
        except OSError:
            process_error = "PYTEST_LOG_WRITE_FAILED"

    harness_root = run_dir
    structured_summary_path = harness_root / "execution-summary.json"
    legacy_summary_path = harness_root / "test-summary.json"
    environment_validation = _harness_environment_validation(harness_root, environment)
    if environment_validation.get("status") != "VERIFIED":
        call_scenarios = {
            row.get("scenario_id")
            for row in _scenario_result_rows(harness_root / "test-attempts.jsonl")
            if row.get("phase") == "call" and row.get("scenario_id")
        }
        outcome = {
            "status": environment_validation.get("status", "ENVIRONMENT_UNVERIFIED"),
            "requirement_id": requirement_id,
            "environment": environment,
            "simulation": simulation_root is not None,
            "run_id": run_id,
            "pytest_exit_code": pytest_exit_code,
            "execution_started": bool(call_scenarios),
            "environment_validation": environment_validation,
            "planned_scenarios": len(selected_scenarios),
            "executed_scenarios": len(call_scenarios),
            "archive_saved": False,
            "quality_gate": {"status": "INCOMPLETE", "can_deliver": False},
            "execution_plan": str(requirement_plan_path),
            "build_version": configured_build,
            **provenance,
        }
        _write_json(harness_root / "requirement-run-summary.json", outcome)
        print(json.dumps(outcome, ensure_ascii=False, indent=2))
        return 2
    structured_summary = {}
    legacy_summary = {}
    for path, target in ((structured_summary_path, structured_summary), (legacy_summary_path, legacy_summary)):
        try:
            target.update(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
    attempts = _scenario_result_rows(harness_root / "scenario-results.jsonl")
    attempts_by_scenario = {}
    for row in attempts:
        stable_id = str(row.get("scenario_id", ""))
        local_id = stable_id.partition(":")[2] if ":" in stable_id else stable_id
        attempts_by_scenario.setdefault(local_id, []).append(row)
    final_results = {}
    retried_after_failure = {
        str(value).partition(":")[2] if ":" in str(value) else str(value)
        for value in structured_summary.get("retry_initial_failure_scenarios", [])
    }
    for scenario_id, rows in attempts_by_scenario.items():
        rows.sort(key=lambda row: int(row.get("attempt", 1)))
        final_results[scenario_id] = rows[-1]
        if any(row.get("status") == "FAIL" for row in rows[:-1]):
            retried_after_failure.add(scenario_id)

    report = TestReportGenerator()
    environment_scope_count = (view.get("coverage") or {}).get("environment_scope_scenarios")
    report.planned_count = (
        environment_scope_count
        if isinstance(environment_scope_count, int) and environment_scope_count >= 0
        else sum(row.get("in_environment_scope") is not False for row in view.get("scenarios", []))
    )
    priority_by_id = {row["scenario_id"]: row.get("priority") or "" for row in selected_scenarios}
    for scenario in selected_scenarios:
        sid = scenario["scenario_id"]
        result = final_results.get(sid)
        status = str(result.get("status")) if result else "NOT_EXECUTED"
        effective = (
            "PASS"
            if status == "PASS"
            else "FAIL" if status == "FAIL" else "SKIP" if status in {"SKIP", "XFAIL", "XPASS"} else "BLOCKED"
        )
        if sid in retried_after_failure and status == "PASS":
            effective = "SKIP"
        detail = "" if effective == "PASS" else f"{status}: {scenario.get('selection_reason', '')}"
        report.add_test_result(sid, effective, detail)
    parent_gate = (
        ReleaseQualityGate()
        .evaluate(
            cases=[{"_registered_name": sid, "优先级": priority} for sid, priority in priority_by_id.items()],
            regression_report=report,
            release_scope="smoke",
            require_regression=True,
            require_p0=any(value == "P0" for value in priority_by_id.values()),
            require_cases=False,
        )
        .to_dict()
    )

    evidence_path = report_root / f"requirement_{requirement_id}_execution_{run_id}.json"
    evidence_rows = {}
    batch_rows = []
    registry_sync_errors = []
    case_by_id = {row["case_id"]: row for row in selected_cases}
    for scenario in selected_scenarios:
        sid = scenario["scenario_id"]
        local_id = _local_scenario_id(sid)
        result = final_results.get(sid)
        if result is None:
            continue
        result_status = str(result.get("status", "ERROR"))
        checkpoint_rows = result.get("checkpoint_results", [])
        by_checkpoint = {
            str(row.get("checkpoint_id")): row
            for row in checkpoint_rows
            if isinstance(row, dict) and row.get("checkpoint_id")
        }
        required = list(scenario.get("checkpoint_ids", []))
        checkpoint_complete = bool(required) and all(
            checkpoint_id in by_checkpoint
            and by_checkpoint[checkpoint_id].get("status") in {"PASS", "FAIL", "NOT_APPLICABLE"}
            and by_checkpoint[checkpoint_id].get("evidence")
            and by_checkpoint[checkpoint_id].get("attempt_event_id")
            and by_checkpoint[checkpoint_id].get("attempt_evidence")
            for checkpoint_id in required
        )
        defect_id = result.get("defect_id") or scenario.get("defect_id") or defect_assignments.get(local_id)
        scenario_script_digest = scenario.get("script_digest") or next(
            (
                mapping.get("script_digest")
                for mapping in scenario.get("script_mappings", [])
                if mapping.get("case_id") == result.get("case_id")
            ),
            None,
        )
        archived_status, next_step = _archive_scenario_state(
            result_status, required, by_checkpoint, checkpoint_complete, sid in retried_after_failure, defect_id
        )
        if (
            defect_assignments.get(local_id)
            and archived_status != "失败"
            and not scenario.get("business_failure_confirmed")
        ):
            registry_sync_errors.append(f"{local_id}:defect_assignment_without_confirmed_failure")
            defect_id = None
        pending_unlinked_failure = (
            archived_status == "通过" and scenario.get("business_failure_confirmed") and not defect_id
        )
        if pending_unlinked_failure:
            next_step = "场景复测已通过，关联真实缺陷编号并确认正式关闭"
        summary = (
            f"{result_status}; checkpoints={len(by_checkpoint)}/{len(required)}; " f"run={run_id}; plan={plan_version}"
        )
        evidence_rows[local_id] = {
            "场景": sid,
            "status": result_status,
            "状态": archived_status,
            "摘要": summary,
            "scenario_signature": scenario.get("scenario_signature"),
            "case_id": result.get("case_id"),
            "case_version": result.get("case_version"),
            "script_digest": scenario_script_digest,
            "defect_id": defect_id,
            "provenance": provenance,
            "defect_tracking": {
                "business_failure_confirmed": archived_status == "失败",
                "formal_defect_id": defect_id,
                "defect_registration_status": (
                    "LINKED" if defect_id else ("UNLINKED" if archived_status == "失败" else "NOT_APPLICABLE")
                ),
                "retest_candidate": archived_status == "失败",
                "formal_defect_closed": False,
            },
            "attempt": result.get("attempt"),
            "attempt_id": result.get("attempt_id"),
            "attempt_events": result.get("attempt_events", []),
            "attempt_evidence": result.get("evidence", []),
            "checkpoint_evidence": {
                "run_id": run_id,
                "attempt_id": result.get("attempt_id"),
                "scenario_signature": scenario.get("scenario_signature"),
                "plan_version": plan_version,
                "plan_signature": plan_signature,
                "build_version": configured_build,
                "environment": environment,
                "checkpoints": [by_checkpoint[key] for key in required if key in by_checkpoint],
            },
            "next_step": next_step,
        }
        if pending_unlinked_failure:
            evidence_rows[local_id]["defect_tracking"].update(
                defect_registration_status="UNLINKED",
                retest_candidate=True,
                unlinked_historical_failure_pending=True,
            )
        if not result.get("attempt_events") or not result.get("attempt_id"):
            continue
        archive_row = {
            "场景": local_id,
            "结果": archived_status,
            "摘要": summary,
            "方式": "自动化",
            "依据": [evidence_path.name],
        }
        if defect_id and archived_status in {"失败", "通过"}:
            archive_row["缺陷"] = str(defect_id)
            archive_row["缺陷登记状态"] = "已关联"
            if (
                archived_status in {"通过", "失败"}
                and scenario.get("business_failure_confirmed")
                and scenario.get("defect_registration_status") == "UNLINKED"
                and defect_assignments.get(local_id) == str(defect_id)
            ):
                archive_row["关联历史失败"] = "是"
        elif archived_status == "失败" or pending_unlinked_failure:
            archive_row["缺陷登记状态"] = "待关联"
        if next_step:
            archive_row["下一步"] = next_step
        batch_rows.append(archive_row)
        case_id = result.get("case_id")
        case_version = result.get("case_version")
        if case_id and case_version:
            case = case_by_id.get(case_id)
            if case is None or case["version"] != case_version:
                registry_sync_errors.append(f"{local_id}:case_version_not_in_preflight_snapshot")
            else:
                case_status = (
                    "PASS"
                    if result_status == "PASS"
                    else "FAIL" if result_status == "FAIL" else "SKIP" if result_status == "SKIP" else "BLOCKED"
                )
                try:
                    registry.record_execution(
                        case_id, case_version, case_status, f"{run_id}/{local_id}#{result.get('attempt_id')}"
                    )
                except (OSError, ValueError, sqlite3.Error) as exc:
                    registry_sync_errors.append(f"{local_id}:{type(exc).__name__}")

    unlinked_failures = [
        scenario_id
        for scenario_id, row in evidence_rows.items()
        if (
            row.get("defect_tracking", {}).get("business_failure_confirmed")
            or row.get("defect_tracking", {}).get("unlinked_historical_failure_pending")
        )
        and row.get("defect_tracking", {}).get("defect_registration_status") == "UNLINKED"
    ]
    evidence_document = {
        "schema_version": 1,
        "requirement_id": requirement_id,
        "environment": environment,
        "simulation": simulation_root is not None,
        "run_id": run_id,
        "plan_version": plan_version,
        "plan_signature": plan_signature,
        "build_version": configured_build,
        **provenance,
        "unlinked_failures": unlinked_failures,
        "started_at": started,
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "pytest_exit_code": pytest_exit_code,
        "process_error": process_error,
        "execution_plan": str(requirement_plan_path.relative_to(report_root).as_posix()),
        "structured_summary": str(structured_summary_path.relative_to(report_root).as_posix()),
        "legacy_summary": str(legacy_summary_path.relative_to(report_root).as_posix()),
        "junit": str(junit_path.relative_to(report_root).as_posix()),
        "quality_gate": parent_gate,
        "registry_sync_errors": registry_sync_errors,
        "not_executed": excluded
        + [
            {"scenario_id": row["scenario_id"], "reason": "selected for this retest mode only"}
            for row in view.get("scenarios", [])
            if row["scenario_id"] not in {scene["scenario_id"] for scene in selected_scenarios}
        ],
        "结果": evidence_rows,
    }
    try:
        _write_json(evidence_path, evidence_document)
    except OSError as exc:
        outcome = {
            "status": "EVIDENCE_WRITE_FAILED",
            "error": type(exc).__name__,
            "quality_gate": parent_gate,
            "report": str(requirement_plan_path),
        }
        _write_json(run_dir / "requirement-run-summary.json", outcome)
        print(json.dumps(outcome, ensure_ascii=False, indent=2))
        return 2

    archive_error = None
    refresh_warnings = []
    archive_result = None
    if batch_rows and not registry_sync_errors:
        now = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")
        batch = {
            "需求": requirement_id,
            "环境": environment,
            "时间": now,
            "轮次": f"自动化-{run_id}",
            "构建版本": configured_build or "",
            "明细": batch_rows,
        }
        try:
            archive_result = dossier(root, requirement_id, batch=batch, personal=False)
            if simulation_root is not None:
                refresh_warnings = refresh(root, requirement_id)
            else:
                refresh_warnings = archive_result.get("工作台待刷新", [])
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
            archive_error = f"{type(exc).__name__}: {str(exc)[:240]}"
    elif registry_sync_errors:
        archive_error = "case_registry_execution_record_incomplete"

    decision = parent_gate
    cumulative_completion = None
    cumulative_pass_rate = None
    if archive_result is not None:
        decision, cumulative_completion, cumulative_pass_rate = _cumulative_requirement_gate(
            view,
            archive_result,
            environment,
            simulation_root or PROJECT_ROOT,
            configured_build,
        )
    if archive_error:
        decision = {
            **decision,
            "can_deliver": False,
            "status": "INCOMPLETE",
            "blocking_issues": decision.get("blocking_issues", [])
            + [{"code": "ARCHIVE_INCOMPLETE", "message": archive_error}],
        }
    if excluded:
        decision = {
            **decision,
            "can_deliver": False,
            "status": "INCOMPLETE",
            "blocking_issues": decision.get("blocking_issues", [])
            + [
                {
                    "code": "SCENARIOS_NOT_EXECUTABLE",
                    "message": f"{len(excluded)} selected requirement scenario(s) were not executable from the current mapping",
                }
            ],
        }
    refresh_status = "REFRESHED" if not refresh_warnings else "REFRESH_FAILED"
    cumulative_advice = (
        (archive_result.get("测试档案") or {}).get("发布建议")
        if isinstance(archive_result, dict) and isinstance(archive_result.get("测试档案"), dict)
        else None
    )
    outcome = {
        "status": "ARCHIVED" if archive_result is not None else "EXECUTED_NOT_ARCHIVED",
        "requirement_id": requirement_id,
        "environment": environment,
        "simulation": simulation_root is not None,
        "run_id": run_id,
        "pytest_exit_code": pytest_exit_code,
        "process_error": process_error,
        "plan_version": plan_version,
        "build_version": configured_build,
        **provenance,
        "planned_scenarios": len(selected_scenarios),
        "executed_scenarios": len(final_results),
        "not_executable": excluded,
        "scenario_results": evidence_rows,
        "unlinked_failures": unlinked_failures,
        "quality_gate": decision,
        "actual_verification_completion_rate": cumulative_completion,
        "requirement_pass_rate": cumulative_pass_rate,
        "archive_saved": archive_result is not None,
        "archive_error": archive_error,
        "evidence_file": str(evidence_path),
        "structured_summary": str(structured_summary_path),
        "legacy_summary": str(legacy_summary_path),
        "junit": str(junit_path),
        "refresh_status": refresh_status,
        "refresh_warnings": [str(value) for value in refresh_warnings],
        "release_advice": cumulative_advice or "档案未更新，不能生成累计质量建议。",
        "automation_advice": (
            "自动化证据完整，可进入人工验收；此结果不构成发布授权。"
            if decision.get("can_deliver") and archive_result is not None
            else "存在失败、未验证、证据或归档缺口，暂不建议通过。"
        ),
    }
    try:
        _write_json(run_dir / "requirement-run-summary.json", outcome)
    except OSError:
        pass
    print(json.dumps(outcome, ensure_ascii=False, indent=2))
    return _requirement_execution_exit_code(pytest_exit_code, decision, final_results, archive_error, refresh_warnings)


def main() -> int:
    parser = argparse.ArgumentParser(description="预览或执行 TEST/UAT 回归测试并生成报告")
    parser.add_argument("--env", choices=("test", "uat"), default="test")
    parser.add_argument("--scope", choices=("smoke", "module", "release"))
    parser.add_argument("--case-id", action="append", help="登记表中的活动用例ID，可重复")
    parser.add_argument("--requirement-id", help="需求档案或规则影响范围的数字需求 ID")
    parser.add_argument("--impact-query", help="通过KnowledgeRetriever检索完整规则并选择受影响用例")
    parser.add_argument("--ci-impact-input", type=Path, help="仓库相对路径的 CI 影响证据 JSON，仅离线预览")
    parser.add_argument("--ci-impact-base", help="可选本地 Git 比较基准，须与 --ci-impact-input 一起使用")
    parser.add_argument("--simulation-root", type=Path, help="隔离本地模拟需求根目录，必须位于 .runtime/simulations 下")
    parser.add_argument("--retest", choices=("failed", "incomplete"), help="从当前环境的累计档案选择失败或未完成场景")
    parser.add_argument(
        "--defect-id", action="append", metavar="SCENARIO=ID", help="绑定已确认缺陷，例如 S01=BUG-123；可重复"
    )
    parser.add_argument(
        "--build-version",
        "--erp-build-version",
        dest="build_version",
        help="本轮 ERP 实际部署版本；未知时留空。GITHUB_SHA 仅作为自动化 Git 版本",
    )
    requirement_mode = parser.add_mutually_exclusive_group()
    requirement_mode.add_argument("--plan", action="store_true", help="只读查看需求正式计划")
    requirement_mode.add_argument("--coverage", action="store_true", help="只读查看场景到登记脚本的映射及缺口")
    parser.add_argument("--execute", action="store_true", help="执行所选回归；默认只预览计划")
    parser.add_argument("--role", choices=tuple(ALIASES))
    args = parser.parse_args()
    if args.ci_impact_input is not None:
        if args.role is not None or args.scope is not None:
            parser.error("--ci-impact-input cannot be combined with --role or --scope")
        return _run(args, parser)
    if args.scope is None:
        args.scope = "module"
    old = {k: os.environ[k] for k in ("TEST_ENV", "ERP_ACCOUNT_ROLE") if k in os.environ}
    try:
        os.environ["TEST_ENV"] = args.env
        if args.role:
            os.environ["ERP_ACCOUNT_ROLE"] = args.role
        try:
            _, role, implicit = scope(args.env)
        except ValueError as exc:
            parser.error(str(exc))
        if not implicit:
            print(f"目标环境 {args.env}，指定角色 {role}，身份待登录核验", file=sys.stderr)
        return _run(args, parser)
    finally:
        for key in ("TEST_ENV", "ERP_ACCOUNT_ROLE"):
            if key in old:
                os.environ[key] = old[key]
            else:
                os.environ.pop(key, None)


def _run(args, parser):
    if args.ci_impact_base is not None and args.ci_impact_input is None:
        parser.error("--ci-impact-base requires --ci-impact-input")
    if args.ci_impact_input is not None:
        if any(
            (
                args.execute,
                args.case_id,
                args.requirement_id,
                args.impact_query,
                args.simulation_root,
                args.retest,
                args.defect_id,
                args.build_version,
                args.plan,
                args.coverage,
            )
        ):
            parser.error("--ci-impact-input is preview-only and cannot be combined with execution or other selectors")
        path = args.ci_impact_input
        if path.is_absolute() or path.drive or ".." in path.parts:
            parser.error("--ci-impact-input must be a repository-relative path")
        path = (PROJECT_ROOT / path).resolve()
        if not path.is_relative_to(PROJECT_ROOT.resolve()):
            parser.error("--ci-impact-input must remain inside the repository")
        try:
            from modules.auto_test.core.ci_impact_selection import load_impact_json, plan_ci_impact
            from tools.ci_impact_plan import git_changed_paths

            document = load_impact_json(path.read_text(encoding="utf-8-sig"))
            if (
                not isinstance(document, dict)
                or not isinstance(document.get("cases"), list)
                or not isinstance(document.get("dependencies"), dict)
            ):
                raise ValueError("Expected cases and dependencies")
            if args.ci_impact_base is not None:
                if "changes" in document:
                    raise ValueError("Provide changes or --ci-impact-base, not both")
                changes = git_changed_paths(PROJECT_ROOT, args.ci_impact_base)
            else:
                changes = document.get("changes")
                if not isinstance(changes, list):
                    raise ValueError("Expected changes or --ci-impact-base")
            impact = plan_ci_impact(document["cases"], document["dependencies"], changes)
        except (OSError, ValueError, TypeError) as exc:
            parser.error(f"Invalid CI impact input: {exc}")
        print(
            json.dumps(
                {
                    "mode": "ci_impact_preview",
                    "requested_environment": args.env,
                    "role_applied": False,
                    "scope_applied": False,
                    "selection_applied": False,
                    "actual_execution_case_ids": [],
                    "impact": impact,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    try:
        simulation_root = _resolve_simulation_root(args.simulation_root)
        defect_assignments = (
            _parse_defect_assignments(args.defect_id, args.requirement_id) if args.requirement_id else {}
        )
    except ValueError as exc:
        parser.error(str(exc))
    if (args.retest or args.defect_id or args.build_version) and not args.requirement_id:
        parser.error("--retest/--defect-id/--build-version require --requirement-id")
    if args.requirement_id and args.case_id:
        parser.error("--case-id cannot be combined with --requirement-id; use requirement scope or --impact-query")
    if args.retest and (args.case_id or args.impact_query or args.plan or args.coverage):
        parser.error("--retest only applies to requirement execution planning")
    if simulation_root is not None and args.impact_query:
        parser.error("--simulation-root cannot resolve impact queries against the live knowledge base")
    if simulation_root is not None and not (args.requirement_id or args.case_id or args.impact_query):
        parser.error("--simulation-root requires --requirement-id or registered --case-id execution")
    if args.plan or args.coverage:
        if not args.requirement_id:
            parser.error("--plan/--coverage requires --requirement-id")
        if args.case_id or args.impact_query or args.execute:
            parser.error("--plan/--coverage cannot be combined with --case-id, --impact-query, or --execute")
        if not re.fullmatch(r"[0-9]+", args.requirement_id):
            parser.error("--requirement-id must be a numeric string")
        try:
            view = _build_requirement_view(
                args.requirement_id,
                coverage=args.coverage,
                environment=args.env,
                simulation_root=simulation_root,
                build_version=args.build_version,
            )
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
            return _requirement_view_exit_code(
                {
                    "schema_version": 1,
                    "mode": "coverage" if args.coverage else "plan",
                    "requirement_id": args.requirement_id,
                    "status": "PLAN_INVALID",
                    "business_acceptance": False,
                    "plan": None,
                    "scenarios": [],
                    "gaps": [f"formal_plan_requires_review:{type(exc).__name__}"],
                }
            )
        return _requirement_view_exit_code(view)
    if args.requirement_id and not args.impact_query and not args.case_id:
        if not re.fullmatch(r"[0-9]+", args.requirement_id):
            parser.error("--requirement-id must be a numeric string")
        try:
            view = _build_requirement_view(
                args.requirement_id,
                coverage=True,
                environment=args.env,
                simulation_root=simulation_root,
                build_version=args.build_version,
            )
            if view.get("status") != "PLAN_AVAILABLE":
                return _requirement_view_exit_code(view)
            from tools.plan_to_html import dossier

            workspace_root = (
                simulation_root / "workspace" if simulation_root is not None else PROJECT_ROOT / "workspace"
            )
            archive = dossier(workspace_root, args.requirement_id, personal=False)
            selected = _select_requirement_scenarios(
                view,
                archive,
                args.env,
                args.retest,
                project_root=simulation_root or PROJECT_ROOT,
            )
            ledger, _, _ = _requirement_history_state(archive, args.env)
            unresolved = [issue for issue in ledger.get("未解决失败", []) if issue["环境"] == args.env]
            view["unresolved_failures"] = unresolved
            view["open_defects_waiting_for_closure"] = [
                {
                    "scenario_id": f"{args.requirement_id}:{issue['场景']}",
                    "defect_id": issue["缺陷"],
                    "formal_defect_closed": False,
                    "retest_candidate": any(
                        _local_scenario_id(row["scenario_id"]) == issue["场景"]
                        and row.get("business_failure_confirmed")
                        for row in selected
                    ),
                }
                for issue in unresolved
                if issue["状态"] == "未关闭"
            ]
            view["mode"] = "requirement_execution_plan"
            view["retest"] = args.retest
            view["selected_scenarios"] = [
                {
                    "scenario_id": row["scenario_id"],
                    "selection_reason": row["selection_reason"],
                    "historical_status": row.get("history_status"),
                    "defect_id": defect_assignments.get(_local_scenario_id(row["scenario_id"])) or row.get("defect_id"),
                    "business_failure_confirmed": row.get("business_failure_confirmed", False),
                    "defect_registration_status": row.get("defect_registration_status"),
                    "retest_candidate": row.get("retest_candidate", False),
                    "unresolved_defect_ids": row.get("unresolved_defect_ids", []),
                    "unlinked_failure_count": row.get("unlinked_failure_count", 0),
                    "formal_defect_closed": False,
                    "executable": row.get("automated_coverage_complete") is True
                    and len(row.get("script_mappings", [])) == 1
                    and row["script_mappings"][0].get("collection_status") == "COLLECTED",
                    "checkpoint_ids": row.get("checkpoint_ids", []),
                }
                for row in selected
            ]
            if not args.execute:
                return _requirement_view_exit_code(view)
            return _execute_requirement_view(
                args.requirement_id,
                view,
                selected,
                environment=args.env,
                simulation_root=simulation_root,
                defect_assignments=defect_assignments,
                build_version=args.build_version,
            )
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
            return _requirement_view_exit_code(
                {
                    "schema_version": 1,
                    "mode": "requirement_execution_plan",
                    "requirement_id": args.requirement_id,
                    "environment": args.env,
                    "simulation": simulation_root is not None,
                    "status": "PLAN_INVALID",
                    "business_acceptance": False,
                    "plan": None,
                    "scenarios": [],
                    "gaps": [f"requirement_execution_preflight_failed:{type(exc).__name__}"],
                }
            )
    if args.case_id or args.impact_query:
        from modules.trae_test.utils.case_registry import CaseRegistry
        from modules.auto_test.core.registered_regression import plan_registered_cases, run_registered_cases
        from modules.auto_test.core.execution_auth import ExecutionAuthorizationError

        registry_path = simulation_root / "data/private/case_registry.sqlite3" if simulation_root is not None else None
        registry = CaseRegistry(registry_path)
        selected_ids = args.case_id or []
        if args.impact_query:
            if not args.requirement_id:
                parser.error("--impact-query requires --requirement-id")
            from modules.trae_test.utils.knowledge_retriever import KnowledgeRetriever
            from modules.trae_test.utils.rule_contracts import impact_plan

            impact = impact_plan(
                registry,
                KnowledgeRetriever().retrieve(args.impact_query, mode="hybrid"),
                args.requirement_id,
            )
            selected_ids.extend(impact["selected_case_ids"])
            print(json.dumps(impact, ensure_ascii=False, indent=2))
        if not selected_ids:
            print("没有受影响的活动用例")
            return 0
        if args.requirement_id:
            by_id = {row["case_id"]: row for row in registry.list_cases()}
            mismatched = [
                case_id
                for case_id in selected_ids
                if case_id not in by_id or by_id[case_id].get("requirement_id") != args.requirement_id
            ]
            if mismatched:
                parser.error("--impact-query selected cases outside --requirement-id: " + ",".join(mismatched))
        selected = plan_registered_cases(registry, selected_ids, root=simulation_root or PROJECT_ROOT)
        scope = {
            "mode": "registered_case_execution_plan",
            "environment": args.env,
            "requirement_id": args.requirement_id,
            "requested_case_ids": list(dict.fromkeys(selected_ids)),
            "planned_case_ids": [row["case_id"] for row in selected],
            "auto_added_p0_case_ids": [row["case_id"] for row in selected if row["case_id"] not in set(selected_ids)],
            "execution_case_ids_if_authorized": [row["case_id"] for row in selected],
            "actual_execution_case_ids": [],
            "authorization_required": bool(args.execute),
        }
        print(json.dumps(scope, ensure_ascii=False, indent=2))
        if not args.execute:
            return 0
        try:
            return run_registered_cases(
                registry,
                selected,
                args.env,
                simulation_root=simulation_root,
                requested_case_ids=selected_ids,
            )
        except ExecutionAuthorizationError:
            print(
                json.dumps(
                    {
                        "status": "AUTHORIZATION_REQUIRED",
                        "environment": args.env,
                        "planned_case_ids": scope["planned_case_ids"],
                        "auto_added_p0_case_ids": scope["auto_added_p0_case_ids"],
                        "actual_execution_case_ids": [],
                        "execution_started": False,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 2
    if args.build_version or args.defect_id:
        parser.error("--build-version/--defect-id require requirement-scoped execution or preview")
    if simulation_root is not None:
        parser.error("--simulation-root cannot be used with module-wide regression")
    if not args.execute:
        from modules.auto_test.core.regression_checks import planned_scenario_count

        print(
            f"回归计划：环境={args.env}，范围={args.scope}，场景数={planned_scenario_count(args.scope)}。"
            "本次未执行查询；确认当前任务已获执行授权后，添加 --execute 再运行。"
        )
        return 0
    report = run_regression_tests(env_name=args.env, scope=args.scope)
    return (
        1 if report.release_decision["status"] == "BLOCKED" else 2 if not report.release_decision["can_deliver"] else 0
    )


if __name__ == "__main__":
    sys.exit(main())
