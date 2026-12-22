"""Single pytest entry point for the auto-test harness.

This module owns the hooks and shared fixtures for every test path.  In
particular, browser contexts/pages and HTTP clients are deliberately function
scoped; only the browser process and immutable authentication state are
session scoped inside one pytest worker.
"""

from __future__ import annotations

import json
import hashlib
import math
import os
import re
import socket
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

import pytest
import requests
from modules.auto_test.account_manager import load_local
from playwright.sync_api import Browser, BrowserContext, Page, TimeoutError as PlaywrightTimeoutError

from modules.auto_test.core.agent_feedback import append_auto_failure_record
from modules.auto_test.core.agent_loader import bootstrap_agent_workspace
from modules.auto_test.core.agent_phases import resolve_agent_phase
from modules.auto_test.core.agent_specialization import resolve_agent_domain
from modules.auto_test.core.api_client import APIClient
from modules.auto_test.core.config_manager import ConfigManager, get_config
from modules.auto_test.core.execution_auth import (
    AUTHORIZATION_ENV_VAR,
    ExecutionAuthManager,
    check_authorization,
    get_auth_manager,
    report_sensitive_operation,
)
from modules.auto_test.core.execution_models import (
    ExecutionContext,
    ExecutionPlan,
    FailureCode,
    ScenarioPlan,
    ScenarioResult,
    ScenarioStatus,
    failure_reason_from_observation,
)
from modules.auto_test.core.execution_reporting import (
    aggregate_controller_results,
    build_execution_summary,
    execution_plan_from_dict,
    failure_observation,
    pytest_semantic as _report_pytest_semantic,
    pytest_semantic_from_call as _pytest_semantic_from_call,
    suppress_pytest_expected_failure as _suppress_pytest_expected_failure,
    scenario_outcome_from_reports,
    scenario_result_from_reports,
)
from modules.auto_test.core.logger import redact_sensitive_data
from modules.auto_test.core.harness_metrics import HarnessMetricsRecorder, metrics_enabled
from modules.auto_test.core.secret_provider import get_secret
from modules.auto_test.core.test_data_factory import (
    DatabaseDataGenerator,
    EnhancedTestDataFactory,
    SchemaBasedFactory,
)
from modules.auto_test.core.test_data_lifecycle import TestDataLifecycleManager
from modules.auto_test.core.token_manager import TokenManager, get_token_manager
from modules.auto_test.drivers.browser_driver import BrowserDriver
from modules.auto_test.pages.login_page import LoginPage
from modules.trae_test.utils.runtime_paths import runtime_dir

_PROCESS_CONFIG: pytest.Config | None = None


def _blocked_collect_network_call(*args, **kwargs):
    raise RuntimeError("network access is disabled during local pytest collection")


def _blocked_simulation_network_call(*args, **kwargs):
    raise RuntimeError("network access is disabled during local requirement simulation")


def _install_network_guard(blocked_call: Callable[..., Any]) -> None:
    socket.create_connection = blocked_call
    socket.getaddrinfo = blocked_call
    socket.socket.connect = blocked_call
    socket.socket.connect_ex = blocked_call


def _requirement_execution_context() -> dict[str, Any] | None:
    raw = os.getenv("AUTO_TEST_REQUIREMENT_CONTEXT", "").strip()
    if not raw:
        return None
    try:
        context = json.loads(raw)
    except ValueError as exc:
        raise pytest.UsageError("AUTO_TEST_REQUIREMENT_CONTEXT is invalid JSON") from exc
    if not isinstance(context, dict) or context.get("schema_version") != 1:
        raise pytest.UsageError("AUTO_TEST_REQUIREMENT_CONTEXT has an unsupported schema")
    requirement_id = context.get("requirement_id")
    plan_version = context.get("plan_version")
    build_version = context.get("erp_build_version", context.get("build_version"))
    context_environment = context.get("environment")
    scenarios = context.get("scenario_scope")
    if (
        not isinstance(requirement_id, str)
        or not re.fullmatch(r"[0-9]+", requirement_id, flags=re.ASCII)
        or not isinstance(plan_version, str)
        or not plan_version.strip()
        or (context_environment is not None and context_environment not in {"test", "uat"})
        or (build_version is not None and (not isinstance(build_version, str) or not build_version.strip()))
        or not isinstance(scenarios, dict)
        or not scenarios
    ):
        raise pytest.UsageError("AUTO_TEST_REQUIREMENT_CONTEXT is incomplete")
    for scenario_id, mapping in scenarios.items():
        if (
            not isinstance(scenario_id, str)
            or not scenario_id.startswith(requirement_id + ":")
            or not isinstance(mapping, dict)
            or not isinstance(mapping.get("case_id"), str)
            or not isinstance(mapping.get("case_version"), int)
            or isinstance(mapping.get("case_version"), bool)
            or mapping["case_version"] < 1
            or not isinstance(mapping.get("checkpoint_ids"), list)
            or any(not isinstance(value, str) for value in mapping["checkpoint_ids"])
            or (
                mapping.get("script_digest") is not None
                and not re.fullmatch(r"[0-9a-f]{64}", str(mapping.get("script_digest")), flags=re.ASCII)
            )
        ):
            raise pytest.UsageError("AUTO_TEST_REQUIREMENT_CONTEXT has an invalid scenario mapping")
    return context


def _record_environment_validation(run_id: str, validation: dict[str, Any]) -> None:
    try:
        path = (
            runtime_dir("reports") / "runs" / _safe_runtime_component(run_id) / "master" / "environment-validation.json"
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(validation, ensure_ascii=False, indent=2), encoding="utf-8")
    except (OSError, ValueError):
        return


def _environment_validation(config: pytest.Config, requirement_context: dict[str, Any] | None) -> dict[str, Any]:
    pytest_environment = str(config.getoption("--env", default="test")).strip().lower()
    process_environment = os.getenv("TEST_ENV", "").strip().lower() or pytest_environment
    expected_environment = (
        str(requirement_context.get("environment", "")).strip().lower() if requirement_context else process_environment
    ) or pytest_environment
    mismatches = {
        "expected_environment": expected_environment,
        "pytest_environment": pytest_environment,
        "process_environment": process_environment,
    }
    if pytest_environment != expected_environment or process_environment != expected_environment:
        return {"status": "ENVIRONMENT_MISMATCH", **mismatches}
    return {"status": "READY", **mismatches}


@pytest.hookimpl(tryfirst=True)
def pytest_load_initial_conftests(early_config, parser, args) -> None:
    """Constrain coverage-preview collection before conftests and test modules import."""
    collect_only = os.getenv("AUTO_TEST_COLLECT_ONLY", "").strip().lower() in {"1", "true", "yes"}
    simulation = os.getenv("AUTO_TEST_SIMULATION", "").strip().lower() in {"1", "true", "yes"}
    if not collect_only and not simulation:
        return
    if collect_only:
        os.environ.pop(AUTHORIZATION_ENV_VAR, None)
        os.environ.pop("AUTHORIZED_BY", None)
        os.environ.pop("AUTHORIZED_AT", None)
        if not any(value in args for value in ("--collect-only", "--collectonly", "--co")):
            raise pytest.UsageError("AUTO_TEST_COLLECT_ONLY requires pytest --collect-only")
        _install_network_guard(_blocked_collect_network_call)
    if simulation:
        if not os.getenv("TEST_ERP_SIMULATION_ROOT", "").strip():
            raise pytest.UsageError("AUTO_TEST_SIMULATION requires TEST_ERP_SIMULATION_ROOT")
        try:
            runtime_dir("reports", create=False)
        except (OSError, ValueError) as exc:
            raise pytest.UsageError(f"AUTO_TEST_SIMULATION root is invalid: {type(exc).__name__}") from exc
        _install_network_guard(_blocked_simulation_network_call)


load_local()


def _safe_runtime_component(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value)).strip("._")
    return cleaned or "unknown"


def _safe_artifact_name(name: str) -> str:
    if not name or name in {".", ".."} or any(separator in name for separator in ("/", "\\", ":")):
        raise ValueError(f"Artifact name must not contain path separators: {name!r}")
    return name


def _worker_id() -> str:
    return _safe_runtime_component(os.getenv("PYTEST_XDIST_WORKER", "master"))


def _run_id(config: pytest.Config | None = None) -> str:
    state = getattr(config, "_harness_state", None) if config is not None else None
    if isinstance(state, dict) and state.get("run_id"):
        return str(state["run_id"])
    return _safe_runtime_component(os.getenv("TEST_RUN_ID") or os.getenv("PYTEST_XDIST_TESTRUNUID") or "local")


def _runtime_reports_dir(config: pytest.Config | None = None) -> Path:
    target = runtime_dir("reports") / "runs" / _run_id(config) / _worker_id()
    target.mkdir(parents=True, exist_ok=True)
    return target


def _runtime_screenshots_dir(config: pytest.Config | None = None) -> Path:
    target = _runtime_reports_dir(config) / "screenshots"
    target.mkdir(parents=True, exist_ok=True)
    return target


def _state(config: pytest.Config) -> dict[str, Any]:
    state = getattr(config, "_harness_state", None)
    if not isinstance(state, dict):
        state = {
            "attempts": {},
            "scenario_attempts": {},
            "scenario_attempt_ids": {},
            "scenario_attempt_events": {},
            "results": [],
            "scenario_results": [],
            "controller_report_groups": {},
            "controller_attempt_counts": {},
            "worker_errors": {},
            "execution_plan": None,
            "execution_context": None,
            "structured_evidence_error": None,
            "metrics": None,
            "run_id": _run_id(),
        }
        config._harness_state = state
    return state


def _ensure_runtime_directories(config: pytest.Config | None = None) -> None:
    for directory in (
        runtime_dir("cache") / "pytest",
        runtime_dir("cache") / "ruff",
        runtime_dir("downloads"),
        runtime_dir("uploads"),
        _runtime_reports_dir(config),
        runtime_dir("sheet_build"),
    ):
        directory.mkdir(parents=True, exist_ok=True)


def _explicit_cli_value(config: pytest.Config, option: str) -> str | None:
    args = [str(arg) for arg in getattr(config.invocation_params, "args", ())]
    prefix = f"{option}="
    for index, arg in enumerate(args):
        if arg == option and index + 1 < len(args):
            return args[index + 1]
        if arg.startswith(prefix):
            return arg[len(prefix) :]
    return None


def _browser_launch_options(request: pytest.FixtureRequest, config_manager: ConfigManager) -> dict[str, Any]:
    config = request.config
    args = {str(arg) for arg in getattr(config.invocation_params, "args", ())}
    browser = _explicit_cli_value(config, "--browser") or config_manager.get("playwright.browser", "chromium")
    headless = config_manager.get("playwright.headless", True)
    if "--headed" in args:
        headless = False
    slow_mo_value = _explicit_cli_value(config, "--slow-mo")
    slow_mo = int(slow_mo_value) if slow_mo_value is not None else config_manager.get("playwright.slow_mo", 0)
    return {"browser": browser, "headless": headless, "slow_mo": slow_mo}


def _login_response_capture(page: Page) -> tuple[dict[str, Any], Any]:
    login_result: dict[str, Any] = {}

    def handle_response(response) -> None:
        if "/auth/login" in response.url:
            try:
                login_result["response"] = response.json()
                headers = response.request.all_headers()
                login_result["clientid"] = headers.get("clientid") or headers.get("client-id")
            except Exception:
                pass

    page.on("response", handle_response)
    return login_result, handle_response


def _refresh_authenticated_session(
    *,
    state: dict[str, Any],
    page: Page,
    request: pytest.FixtureRequest,
    config_manager: ConfigManager,
) -> None:
    lock = state["refresh_lock"]
    with lock:
        login_result, handler = _login_response_capture(page)
        try:
            credentials = state["credentials"]
            login_succeeded = LoginPage(page).login(credentials["username"], credentials["password"])
            authenticated_by_fallback = False
            if not login_succeeded:
                if getattr(page.context, "_erp_identity", None) is not None:
                    raise RuntimeError("角色会话刷新登录失败")
                # The login helper's URL/DOM checks can miss a valid app session
                # when the SPA keeps a stale /login URL after the API response.
                # A fresh navigation must still prove that the session works.
                _assert_authenticated_page(page, config_manager.base_url, timeout=30000)
                authenticated_by_fallback = True
            if "response" not in login_result:
                raise RuntimeError("重新登录未捕获到 auth/login 响应")
            if not authenticated_by_fallback:
                _assert_authenticated_page(page, config_manager.base_url, timeout=30000)

            login_response = login_result["response"]
            login_response["_clientid"] = login_result.get("clientid")
            login_response["_cookies"] = page.context.cookies()
            auth_file = Path(state["storage_state"])
            temp_auth_file = auth_file.with_name(f"{auth_file.stem}.refresh-{uuid.uuid4().hex}.tmp")
            try:
                page.context.storage_state(path=str(temp_auth_file))
                os.replace(temp_auth_file, auth_file)
            finally:
                if temp_auth_file.exists():
                    temp_auth_file.unlink()

            state["login_response"].clear()
            state["login_response"].update(login_response)
            state["refresh_count"] += 1
            state["login_count"] = int(state.get("login_count", 1)) + 1
            state["last_login_monotonic"] = time.monotonic()
        except Exception as exc:
            _capture_authentication_diagnostic(page, "refresh-failure", request.config)
            raise RuntimeError(f"认证刷新失败: {exc}") from exc
        finally:
            page.remove_listener("response", handler)


def _apply_authenticated_state_to_client(client: requests.Session, login_response: dict[str, Any]) -> None:
    data = login_response.get("data") or {}
    token = data.get("token") or data.get("access_token")
    if not token:
        raise RuntimeError("刷新登录后没有获得 API token")
    client.headers["Authorization"] = f"Bearer {token}"
    clientid = login_response.get("_clientid") or get_secret("CLIENTID")
    if clientid:
        client.headers["clientid"] = clientid
    else:
        client.headers.pop("clientid", None)
    client.cookies.clear()
    for cookie in login_response.get("_cookies", []):
        client.cookies.set(
            cookie["name"],
            cookie["value"],
            domain=cookie.get("domain"),
            path=cookie.get("path", "/"),
        )


def pytest_configure(config: pytest.Config) -> None:
    global _PROCESS_CONFIG
    _PROCESS_CONFIG = config
    """Initialize fresh per-session state and worker-isolated artifacts."""
    requirement_context = _requirement_execution_context()
    config._requirement_execution_context = requirement_context
    environment_check = _environment_validation(config, requirement_context)
    if environment_check["status"] != "READY":
        conflict_run_id = _safe_runtime_component(
            os.getenv("TEST_RUN_ID") or os.getenv("PYTEST_XDIST_TESTRUNUID") or f"environment-{uuid.uuid4().hex}"
        )
        _record_environment_validation(conflict_run_id, environment_check)
        raise pytest.UsageError("Environment mismatch; refusing to run test collection or business actions")
    selected_environment = environment_check["pytest_environment"]
    if hasattr(config, "add_cleanup") and hasattr(config, "getoption"):
        target = selected_environment
        if target in ("test", "uat", "test_env"):
            patch = pytest.MonkeyPatch()
            patch.setenv("TEST_ENV", target)
            config.add_cleanup(patch.undo)
    config._harness_state = {
        "attempts": {},
        "scenario_attempts": {},
        "scenario_attempt_ids": {},
        "scenario_attempt_events": {},
        "results": [],
        "scenario_results": [],
        "controller_report_groups": {},
        "controller_attempt_counts": {},
        "execution_plan": None,
        "execution_context": None,
        "structured_evidence_error": None,
        "metrics": None,
        "run_id": _safe_runtime_component(
            os.getenv("TEST_RUN_ID") or os.getenv("PYTEST_XDIST_TESTRUNUID") or f"local-{uuid.uuid4().hex}"
        ),
    }
    state = _state(config)
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            reconfigure(encoding="utf-8", errors="replace")

    config._test_run_metadata = {
        "run_id": state["run_id"],
        "worker_id": _worker_id(),
        "environment": selected_environment,
        "requirement_id": requirement_context.get("requirement_id") if requirement_context else None,
        "plan_version": requirement_context.get("plan_version") if requirement_context else None,
        "simulation": (
            bool(requirement_context.get("simulation"))
            if requirement_context
            else bool(os.getenv("AUTO_TEST_SIMULATION", "").strip().lower() in {"1", "true", "yes"})
        ),
        "browser": os.getenv("PLAYWRIGHT_BROWSER_CHANNEL", "chromium"),
        "commit_sha": (requirement_context.get("automation_git_version") if requirement_context else None)
        or os.getenv("GITHUB_SHA", "local"),
    }
    config._execution_context = ExecutionContext(
        run_id=state["run_id"],
        worker_id=_worker_id(),
        environment=selected_environment,
        entrypoint=os.getenv("TEST_ENTRYPOINT", "pytest"),
        browser=str(config.getoption("--browser", default="chromium")),
        commit_sha=(requirement_context.get("automation_git_version") if requirement_context else None)
        or os.getenv("GITHUB_SHA", "local"),
        code_version=(requirement_context.get("automation_git_version") if requirement_context else None)
        or os.getenv("GITHUB_SHA", "local"),
        build_version=(
            requirement_context.get("erp_build_version", requirement_context.get("build_version"))
            if requirement_context
            else None
        ),
        erp_build_version=(
            requirement_context.get("erp_build_version", requirement_context.get("build_version"))
            if requirement_context
            else None
        ),
        automation_git_version=requirement_context.get("automation_git_version") if requirement_context else None,
        script_digest=requirement_context.get("script_digest") if requirement_context else None,
        plan_fingerprint=requirement_context.get("plan_fingerprint") if requirement_context else None,
        execution_scope_digest=requirement_context.get("execution_scope_digest") if requirement_context else None,
        requirement_id=requirement_context.get("requirement_id") if requirement_context else None,
        plan_version=requirement_context.get("plan_version") if requirement_context else None,
        simulation=bool(config._test_run_metadata["simulation"]),
        operation_scope=(f"requirement:{requirement_context['requirement_id']}",) if requirement_context else (),
    )
    state["execution_context"] = config._execution_context
    _ensure_runtime_directories(config)
    with (_runtime_reports_dir(config) / "test-run.json").open("w", encoding="utf-8") as stream:
        json.dump(config._test_run_metadata, stream, ensure_ascii=False, indent=2)

    try:
        phase = resolve_agent_phase()
        domain = resolve_agent_domain()
        info = bootstrap_agent_workspace(phase=phase, domain=domain)
        if info.get("ok"):
            logger.info(
                f"Agent workspace bootstrap: manifest OK ("
                f"{len(info.get('documents', []))} documents, phase={info.get('phase')}, "
                f"domain={info.get('domain')}, recommended={(info.get('recommended_documents') or [])[:5]})"
            )
        elif info.get("missing"):
            logger.warning(f"Agent workspace bootstrap: missing paths {info.get('missing')}")
        else:
            logger.info(f"Agent workspace bootstrap unavailable: {info.get('error', 'manifest unavailable')}")
        if info.get("progress_summary"):
            logger.info(f"Agent progress summary: {info['progress_summary']}")
        if info.get("context_advisory"):
            logger.warning(f"{info['context_advisory']}")
    except Exception as exc:
        logger.warning(f"Agent workspace bootstrap skipped: {exc}")

    try:
        if metrics_enabled():
            metrics = HarnessMetricsRecorder(_runtime_reports_dir(config) / "harness_metrics" / "events.jsonl")
            metrics.session_start(pytest_version=pytest.__version__, cwd=os.getcwd())
            state["metrics"] = metrics
    except Exception as exc:
        logger.debug(f"harness metrics init skipped: {exc}")


def _scenario_plan_for_item(item: pytest.Item) -> ScenarioPlan | None:
    markers = list(item.iter_markers(name="scenario_id"))
    if not markers:
        return None
    if len(markers) != 1:
        raise pytest.UsageError("scenario_id marker must be declared exactly once")
    marker = markers[0]
    if len(marker.args) != 1 or marker.kwargs or not isinstance(marker.args[0], str) or not marker.args[0].strip():
        raise pytest.UsageError("scenario_id marker requires one non-empty stable identifier")
    requirement_markers = list(item.iter_markers(name="requirement"))
    if not requirement_markers:
        raise pytest.UsageError("scenario_id tests must also declare a requirement marker")
    if len(requirement_markers) != 1:
        raise pytest.UsageError("requirement marker must be declared exactly once for a stable scenario")
    requirement = requirement_markers[0]
    if (
        len(requirement.args) != 1
        or requirement.kwargs
        or not isinstance(requirement.args[0], str)
        or not re.fullmatch(r"[0-9]+", requirement.args[0], flags=re.ASCII)
    ):
        raise pytest.UsageError("requirement_id must be a numeric string")
    defect_markers = list(item.iter_markers(name="defect_retest"))
    if len(defect_markers) > 1:
        raise pytest.UsageError("defect_retest marker must be declared at most once")
    defect_marker = defect_markers[0] if defect_markers else None
    defect_id = None
    if defect_marker is not None:
        if (
            len(defect_marker.args) != 1
            or defect_marker.kwargs
            or not isinstance(defect_marker.args[0], str)
            or not defect_marker.args[0].strip()
        ):
            raise pytest.UsageError("defect_retest marker requires one non-empty defect identifier")
        defect_id = defect_marker.args[0].strip()
    priority = next((name.upper() for name in ("p0", "p1", "p2") if name in item.keywords), None)
    checkpoint_ids = []
    for checkpoint in item.iter_markers(name="checkpoint"):
        if (
            len(checkpoint.args) != 1
            or checkpoint.kwargs
            or not isinstance(checkpoint.args[0], str)
            or not re.fullmatch(r"[A-Z][A-Z0-9_-]*", checkpoint.args[0], flags=re.ASCII)
        ):
            raise pytest.UsageError("checkpoint marker requires one stable uppercase identifier")
        checkpoint_ids.append(checkpoint.args[0])
    if len(checkpoint_ids) != len(set(checkpoint_ids)):
        raise pytest.UsageError("checkpoint IDs must be unique within a scenario")
    requirement_id = str(requirement.args[0]).strip()
    scenario_id = marker.args[0].strip()
    context = getattr(getattr(item, "config", None), "_requirement_execution_context", None)
    scope = None
    if context is not None:
        if context["requirement_id"] != requirement_id:
            raise pytest.UsageError("collected requirement_id does not match the frozen requirement plan")
        scope = context["scenario_scope"].get(scenario_id)
        if scope is None:
            raise pytest.UsageError("collected stable scenario is outside the frozen requirement selection")
        expected_checkpoints = tuple(scope["checkpoint_ids"])
        if set(checkpoint_ids) != set(expected_checkpoints) or len(checkpoint_ids) != len(expected_checkpoints):
            raise pytest.UsageError("collected checkpoint mapping does not match the frozen requirement plan")
        expected_script_digest = scope.get("script_digest")
        if expected_script_digest:
            script_path = Path(str(getattr(item, "path", "")))
            try:
                actual_script_digest = hashlib.sha256(script_path.read_bytes()).hexdigest()
            except OSError as exc:
                raise pytest.UsageError("registered requirement script could not be verified") from exc
            if actual_script_digest != expected_script_digest:
                raise pytest.UsageError("registered requirement script changed after plan construction")
        scoped_defect = scope.get("defect_id")
        if defect_id and scoped_defect and defect_id != scoped_defect:
            raise pytest.UsageError("defect_retest marker conflicts with the frozen requirement plan")
        defect_id = defect_id or scoped_defect
    return ScenarioPlan(
        scenario_id=scenario_id,
        requirement_id=requirement_id,
        title=str(getattr(item, "originalname", None) or item.name),
        priority=priority,
        case_id=scope.get("case_id") if scope else None,
        case_version=scope.get("case_version") if scope else None,
        defect_id=defect_id,
        scenario_signature=scope.get("scenario_signature") if scope else None,
        script_digest=scope.get("script_digest") if scope else None,
        nodeid=item.nodeid,
        checkpoint_ids=tuple(checkpoint_ids),
        selection_reason=(
            str(scope.get("selection_reason")) if scope else "Selected by the current pytest invocation."
        ),
        mapping_gaps=(
            tuple(scope.get("mapping_gaps", ()))
            if scope
            else tuple(
                ["formal_requirement_plan_unavailable"] + ([] if checkpoint_ids else ["checkpoint_mapping_unavailable"])
            )
        ),
    )


class ExecutionCheckpointRecorder:
    """Record safe, attempt-scoped observations for declared stable checkpoints."""

    _STATUSES = {"PASS", "FAIL", "DATA_NOT_READY", "PARTIAL", "BLOCKED", "NOT_APPLICABLE"}

    def __init__(self, item: pytest.Item):
        self.item = item
        scenario = _scenario_plan_for_item(item)
        if scenario is None or not scenario.checkpoint_ids:
            raise ValueError("execution_checkpoints requires a stable scenario with checkpoint markers")
        self.declared = set(scenario.checkpoint_ids)
        self.rows: list[dict[str, Any]] = []
        setattr(item, "_harness_checkpoint_results", self.rows)

    def record(
        self,
        checkpoint_id: str,
        status: str,
        *,
        evidence: str | None = None,
        reason: str | None = None,
        applicability_basis: str | None = None,
        observation: dict[str, Any] | None = None,
    ) -> None:
        if not isinstance(checkpoint_id, str) or checkpoint_id not in self.declared:
            raise ValueError("checkpoint_id is not declared by this scenario")
        if not isinstance(status, str) or status not in self._STATUSES:
            raise ValueError("unsupported checkpoint status")
        if any(row["checkpoint_id"] == checkpoint_id for row in self.rows):
            raise ValueError("checkpoint may be recorded only once per attempt")
        if evidence is not None and (
            not isinstance(evidence, str) or not re.fullmatch(r"[A-Za-z0-9_.:/#-]{1,512}", evidence, flags=re.ASCII)
        ):
            raise ValueError("checkpoint evidence must be a safe reference, not a raw value")
        if status in {"PASS", "FAIL", "NOT_APPLICABLE"} and not evidence:
            raise ValueError("completed checkpoint observations require an evidence reference")
        if status == "NOT_APPLICABLE":
            if not isinstance(applicability_basis, str) or not re.fullmatch(
                r"[A-Za-z0-9_.:/#-]{1,512}", applicability_basis, flags=re.ASCII
            ):
                raise ValueError("NOT_APPLICABLE requires a safe business applicability basis")
            normalized_reason = str(reason or "").lower()
            data_shortage_terms = (
                "no rows",
                "no sample",
                "no data",
                "data not ready",
                "数据不足",
                "无样本",
                "缺少数据",
                "没有数据",
            )
            if any(term in normalized_reason for term in data_shortage_terms):
                raise ValueError("data shortage must use DATA_NOT_READY, not NOT_APPLICABLE")
        elif applicability_basis is not None:
            raise ValueError("applicability_basis is only valid for NOT_APPLICABLE")
        if status != "PASS" and (not isinstance(reason, str) or not reason.strip() or len(reason) > 2000):
            raise ValueError("non-passing checkpoint observations require a reason")
        safe_observation = None
        if observation is not None:
            if not isinstance(observation, dict) or not observation:
                raise ValueError("checkpoint observation must be a non-empty scalar mapping")
            safe_observation = {}
            for key, value in observation.items():
                if not isinstance(key, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", key, flags=re.ASCII):
                    raise ValueError("checkpoint observation keys must be stable lowercase identifiers")
                if isinstance(value, bool) or value is None or isinstance(value, int):
                    safe_observation[key] = value
                elif isinstance(value, float) and math.isfinite(value):
                    safe_observation[key] = value
                elif isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:/#,-]{1,256}", value, flags=re.ASCII):
                    safe_observation[key] = value
                else:
                    raise ValueError("checkpoint observation values must be bounded, sanitized scalars")
        row = {"checkpoint_id": checkpoint_id, "status": status, "required": True}
        if evidence:
            row["evidence"] = evidence
        if reason:
            row["reason"] = redact_sensitive_data(reason.strip())
        if applicability_basis:
            row["applicability_basis"] = applicability_basis
        if safe_observation is not None:
            row["observation"] = safe_observation
        self.rows.append(row)


@pytest.fixture
def execution_checkpoints(request: pytest.FixtureRequest) -> ExecutionCheckpointRecorder:
    """Record checkpoint outcomes that stay linked to the current pytest attempt."""
    return ExecutionCheckpointRecorder(request.node)


def pytest_collection_finish(session: pytest.Session) -> None:
    """Persist the selected stable scenarios before execution begins."""
    config = session.config
    state = _state(config)
    context = state.get("execution_context")
    if not isinstance(context, ExecutionContext):
        return
    try:
        scenarios = tuple(scenario for item in session.items if (scenario := _scenario_plan_for_item(item)) is not None)
        requirement_context = getattr(config, "_requirement_execution_context", None)
        if requirement_context is not None:
            expected = set(requirement_context["scenario_scope"])
            actual = {scenario.scenario_id for scenario in scenarios}
            if actual != expected or len(session.items) != len(expected):
                raise ValueError("collected pytest nodes do not match the frozen requirement selection")
        if not scenarios:
            return
        checkpoint_ids = tuple(sorted({checkpoint for scenario in scenarios for checkpoint in scenario.checkpoint_ids}))
        mapping_gaps = [] if requirement_context is not None else ["formal_requirement_plan_unavailable"]
        if any(not scenario.checkpoint_ids for scenario in scenarios):
            mapping_gaps.append("checkpoint_mapping_unavailable")
        for scenario in scenarios:
            mapping_gaps.extend(scenario.mapping_gaps)
        mapping_gaps = sorted(set(mapping_gaps))
        plan = ExecutionPlan(
            run_id=context.run_id,
            environment=context.environment,
            entrypoint=context.entrypoint,
            scenarios=scenarios,
            collected_test_count=len(session.items),
            plan_version=requirement_context.get("plan_version") if requirement_context else None,
            selection_reason=(
                f"Frozen requirement plan {requirement_context['plan_version']} selection."
                if requirement_context
                else "Stable scenarios were selected from the collected pytest nodes."
            ),
            checkpoint_ids=checkpoint_ids,
            mapping_gaps=tuple(mapping_gaps),
            erp_build_version=context.erp_build_version or context.build_version,
            automation_git_version=context.automation_git_version or context.code_version or context.commit_sha,
            script_digest=context.script_digest,
            plan_fingerprint=context.plan_fingerprint,
            execution_scope_digest=context.execution_scope_digest,
        )
        state["execution_plan"] = plan
    except Exception as exc:
        state["structured_evidence_error"] = type(exc).__name__
        pytest.exit(
            f"structured execution plan is invalid: {type(exc).__name__}: {exc}",
            returncode=2,
        )

    # xdist workers have the full collection, but that document is only an
    # immutable collection snapshot; it is never used for a worker-local gate.
    if hasattr(config, "workerinput"):
        try:
            _ensure_runtime_directories(config)
            snapshot = plan.to_dict()
            snapshot["scope"] = "worker_collection_snapshot"
            snapshot["execution_plan"] = False
            with (_runtime_reports_dir(config) / "collection-plan.json").open("w", encoding="utf-8") as stream:
                json.dump(snapshot, stream, ensure_ascii=False, indent=2)
        except Exception as exc:
            state["structured_evidence_error"] = type(exc).__name__
            pytest.exit(f"worker collection snapshot could not be saved: {type(exc).__name__}", returncode=2)
        return
    try:
        _ensure_runtime_directories(config)
        root = _runtime_reports_dir(config)
        with (root / "execution-plan.json").open("w", encoding="utf-8") as stream:
            json.dump(plan.to_dict(), stream, ensure_ascii=False, indent=2)
        with (root / "execution-context.json").open("w", encoding="utf-8") as stream:
            json.dump(context.to_dict(), stream, ensure_ascii=False, indent=2)
    except Exception as exc:
        state["structured_evidence_error"] = type(exc).__name__
        logger.error(f"structured execution plan could not be saved: {type(exc).__name__}")
        pytest.exit(f"structured execution plan could not be saved: {type(exc).__name__}", returncode=2)


def _scenario_result_for_item(
    item: pytest.Item,
    attempt: int,
    *,
    worker_id: str | None = None,
    attempt_id: str | None = None,
    attempt_events: tuple[str, ...] | None = None,
) -> ScenarioResult | None:
    scenario = _scenario_plan_for_item(item)
    if scenario is None:
        return None
    context = getattr(item.config, "_execution_context", None)
    if not isinstance(context, ExecutionContext):
        return None
    state = _state(item.config)
    attempt_id = attempt_id or state.get("scenario_attempt_ids", {}).get(item.nodeid)
    if attempt_events is None:
        attempt_events = tuple(state.get("scenario_attempt_events", {}).get(attempt_id, ()))
    phase_reports = [(phase, getattr(item, f"rep_{phase}", None)) for phase in ("setup", "call", "teardown")]
    phase_reports = [(phase, report) for phase, report in phase_reports if report is not None]
    return scenario_result_from_reports(
        scenario,
        context,
        phase_reports,
        attempt,
        worker_id=worker_id,
        attempt_id=attempt_id,
        attempt_events=attempt_events,
    )


def _record_scenario_result(item: pytest.Item) -> None:
    state = _state(item.config)
    if state.get("execution_plan") is None:
        return
    attempt = state.get("scenario_attempts", {}).get(item.nodeid, 1)
    result = _scenario_result_for_item(item, attempt)
    if result is None:
        return
    try:
        path = _runtime_reports_dir(item.config) / "scenario-results.jsonl"
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(result.to_dict(), ensure_ascii=False) + "\n")
        state["scenario_results"].append(result.to_dict())
    except Exception as exc:
        state["structured_evidence_error"] = type(exc).__name__
        logger.error(f"structured scenario result could not be saved: {type(exc).__name__}")


def _property_map(report: pytest.TestReport) -> dict[str, str]:
    return {str(key): str(value) for key, value in getattr(report, "user_properties", ())}


def _record_controller_report(report: pytest.TestReport) -> None:
    config = _PROCESS_CONFIG
    if (
        config is None
        or hasattr(config, "workerinput")
        or not getattr(report, "worker_id", None)
        or not _is_xdist_controller(config)
    ):
        return
    state = _state(config)
    properties = _property_map(report)
    worker_id = _safe_runtime_component(getattr(report, "worker_id", "unknown"))
    legacy_key = f"{worker_id}:{report.nodeid}"
    state.setdefault("controller_legacy_reports", {}).setdefault(legacy_key, []).append(report)
    attempt_id = properties.get("scenario_attempt_id")
    if not attempt_id:
        return
    key = f"{worker_id}:{attempt_id}"
    group = state["controller_report_groups"].setdefault(
        key,
        {
            "nodeid": report.nodeid,
            "worker_id": worker_id,
            "attempt_id": attempt_id,
            "attempt": int(properties.get("scenario_attempt", "1")),
            "reports": {},
            "events": [],
        },
    )
    group["reports"][report.when] = report
    event_id = properties.get("attempt_event_id")
    if event_id and event_id not in group["events"]:
        group["events"].append(event_id)


def _controller_legacy_latest(state: dict[str, Any]) -> list[dict[str, Any]]:
    plan = state.get("execution_plan")
    priorities = (
        {scenario.scenario_id: scenario.priority for scenario in plan.scenarios}
        if isinstance(plan, ExecutionPlan)
        else {}
    )
    latest_rows = []
    for key, reports in state.get("controller_legacy_reports", {}).items():
        if not reports:
            continue
        calls = [report for report in reports if report.when == "call"]
        terminal = max(calls, key=lambda report: getattr(report, "start", 0)) if calls else None
        later_teardown_failures = [
            report
            for report in reports
            if report.when == "teardown"
            and report.failed
            and (terminal is None or getattr(report, "start", 0) >= getattr(terminal, "start", 0))
        ]
        if later_teardown_failures:
            terminal = max(later_teardown_failures, key=lambda report: getattr(report, "start", 0))
        if terminal is None:
            terminal = max(reports, key=lambda report: getattr(report, "start", 0))
        properties = _property_map(terminal)
        scenario_id = properties.get("scenario_id")
        semantic = properties.get("harness_pytest_semantic") or _report_pytest_semantic([("call", terminal)])
        nodeid = terminal.nodeid
        latest_rows.append(
            {
                "nodeid": nodeid,
                "outcome": terminal.outcome,
                "status": "flaky_passed" if "flaky_passed" in properties else terminal.outcome,
                "pytest_semantic": semantic,
                "critical": str(priorities.get(scenario_id, "")).upper() == "P0",
                "failure_category": _classify_failure(terminal) if terminal.failed else None,
                "group": key,
            }
        )
    return latest_rows


def _finalize_controller_results(config: pytest.Config) -> None:
    state = _state(config)
    plan = state.get("execution_plan")
    context = state.get("execution_context")
    if not isinstance(plan, ExecutionPlan) or not isinstance(context, ExecutionContext):
        return
    rows = aggregate_controller_results(plan, context, list(state.get("controller_report_groups", {}).values()))
    state["scenario_results"] = rows
    try:
        path = _runtime_reports_dir(config) / "scenario-results.jsonl"
        with path.open("w", encoding="utf-8") as stream:
            for row in rows:
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception as exc:
        state["structured_evidence_error"] = type(exc).__name__
        logger.error(f"global scenario results could not be saved: {type(exc).__name__}")


def pytest_testnodedown(node, error) -> None:
    """Receive one worker's canonical plan in the xdist controller."""
    config = _PROCESS_CONFIG
    if config is None or hasattr(config, "workerinput"):
        return
    state = _state(config)
    worker_id = _safe_runtime_component(
        getattr(getattr(node, "gateway", None), "id", None) or getattr(node, "workerid", None) or "unknown"
    )
    workeroutput = getattr(node, "workeroutput", {}) or {}
    if error is not None:
        state.setdefault("worker_errors", {})[worker_id] = "worker_process_error"
    if workeroutput.get("harness_evidence_error"):
        state.setdefault("worker_errors", {})[worker_id] = "worker_evidence_error"
    if workeroutput.get("harness_exitstatus") == 2:
        state.setdefault("worker_errors", {})[worker_id] = "worker_incomplete_exitstatus"
    raw_plan = workeroutput.get("harness_execution_plan")
    if not isinstance(raw_plan, dict):
        raw_path = runtime_dir("reports") / "runs" / _run_id(config) / worker_id / "collection-plan.json"
        try:
            raw_plan = json.loads(raw_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw_plan = None
    if not isinstance(raw_plan, dict):
        state.setdefault("worker_errors", {})[worker_id] = "worker_collection_plan_missing"
        return
    try:
        plan = execution_plan_from_dict(raw_plan)
        existing = state.get("execution_plan")
        if existing is None:
            state["execution_plan"] = plan
        elif (
            existing.environment != plan.environment
            or existing.entrypoint != plan.entrypoint
            or existing.collected_test_count != plan.collected_test_count
            or existing.plan_version != plan.plan_version
            or existing.selection_reason != plan.selection_reason
            or existing.checkpoint_ids != plan.checkpoint_ids
            or existing.dependencies != plan.dependencies
            or existing.mapping_gaps != plan.mapping_gaps
            or [s.to_dict() for s in existing.scenarios] != [s.to_dict() for s in plan.scenarios]
        ):
            raise ValueError("xdist workers collected different execution plans")
        context = state.get("execution_context")
        if isinstance(context, ExecutionContext) and context.run_id != plan.run_id:
            raise ValueError("xdist worker run ID does not match controller run ID")
        _ensure_runtime_directories(config)
        root = _runtime_reports_dir(config)
        with (root / "execution-plan.json").open("w", encoding="utf-8") as stream:
            json.dump(plan.to_dict(), stream, ensure_ascii=False, indent=2)
        with (root / "execution-context.json").open("w", encoding="utf-8") as stream:
            json.dump(context.to_dict() if context else {}, stream, ensure_ascii=False, indent=2)
    except Exception as exc:
        state["structured_evidence_error"] = type(exc).__name__
        state.setdefault("worker_errors", {})[worker_id] = "worker_plan_aggregation_error"
        logger.error(f"xdist execution plan aggregation failed: {type(exc).__name__}")


def _is_xdist_controller(config: pytest.Config) -> bool:
    if hasattr(config, "workerinput"):
        return False
    try:
        return bool(config.getoption("numprocesses", default=0))
    except (ValueError, AttributeError):
        return False


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Finalize worker-local reports and release singleton state."""
    config = session.config
    state = _state(config)
    is_worker = hasattr(config, "workerinput")
    if is_worker and isinstance(state.get("execution_plan"), ExecutionPlan):
        try:
            config.workeroutput["harness_execution_plan"] = state["execution_plan"].to_dict()
        except Exception as exc:
            state["structured_evidence_error"] = type(exc).__name__
    elif _is_xdist_controller(config):
        _finalize_controller_results(config)
    results = state.get("results", [])
    if not is_worker and _is_xdist_controller(config):
        results = _controller_legacy_latest(state)
    summary = {
        "passed": 0,
        "failed": 0,
        "skipped": 0,
        "flaky_passed": 0,
        "xfailed": 0,
        "xpassed": 0,
        "categories": {},
    }
    latest = {}
    for result in results:
        latest[result.get("nodeid")] = result
    for result in latest.values():
        semantic = result.get("pytest_semantic")
        if semantic == "XFAIL":
            summary["xfailed"] += 1
            summary["skipped"] += 1
        elif semantic in {"XPASS", "XPASS_STRICT"}:
            summary["xpassed"] += 1
            if result.get("outcome") == "failed":
                summary["failed"] += 1
        elif result.get("status") == "flaky_passed":
            summary["flaky_passed"] += 1
        elif result.get("outcome") == "passed":
            summary["passed"] += 1
        elif result.get("outcome") == "failed":
            summary["failed"] += 1
        elif result.get("outcome") == "skipped":
            summary["skipped"] += 1
        category = result.get("failure_category")
        if category:
            summary["categories"][category] = summary["categories"].get(category, 0) + 1
    worker_errors = state.get("worker_errors", {})
    incomplete = (
        any(r.get("outcome") == "skipped" and r.get("critical") for r in latest.values())
        or bool(worker_errors)
        or bool(state.get("structured_evidence_error"))
    )
    all_skipped = bool(latest) and all(r.get("outcome") == "skipped" for r in latest.values())
    # A shard containing only optional/data-dependent tests may legitimately
    # skip every item.  Keep that fact in the report, but reserve pytest's
    # blocking exit code for skipped core/P0 coverage.
    if exitstatus == 0 and incomplete:
        session.exitstatus = 2
        exitstatus = 2
    plan = state.get("execution_plan")
    context = state.get("execution_context")
    execution_summary = None
    if isinstance(plan, ExecutionPlan) and isinstance(context, ExecutionContext):
        execution_summary = build_execution_summary(
            plan,
            context,
            state.get("scenario_results", []),
            exitstatus,
            scope="worker" if is_worker else "global",
            collect_only=bool(getattr(config.option, "collectonly", False)),
            worker_errors={} if is_worker else worker_errors,
            evidence_error=state.get("structured_evidence_error"),
        )
        attempt_status_counts = execution_summary.get("attempt_status_counts", {})
        has_structured_incomplete = any(
            attempt_status_counts.get(status, 0) > 0
            for status in (
                "DATA_NOT_READY",
                "PARTIAL",
                "BLOCKED",
                "ERROR",
                "NOT_APPLICABLE",
                "XFAIL",
                "XPASS",
            )
        ) or not execution_summary.get("evidence_complete", True)
        requires_retry_review = bool(execution_summary.get("retry_initial_failure_scenarios"))
        if (
            exitstatus == 0
            and not bool(getattr(config.option, "collectonly", False))
            and (has_structured_incomplete or requires_retry_review)
        ):
            session.exitstatus = 2
            exitstatus = 2
            incomplete = True
            execution_summary["process_exit_code"] = 2
            execution_summary["pytest_exitstatus"] = 2
    if state.get("structured_evidence_error") or (
        execution_summary is not None and execution_summary.get("quality_gate_error")
    ):
        incomplete = True
        if exitstatus == 0:
            session.exitstatus = 2
            exitstatus = 2
        if execution_summary is not None:
            execution_summary["process_exit_code"] = exitstatus
            execution_summary["pytest_exitstatus"] = exitstatus
            execution_summary["evidence_error"] = state.get("structured_evidence_error")
    summary.update(
        {
            "exitstatus": exitstatus,
            "run_id": state.get("run_id"),
            "worker_id": _worker_id(),
            "verification_incomplete": incomplete or all_skipped or exitstatus not in {0, 1},
            "planned": getattr(session, "testscollected", len(latest)),
            "executed": sum(r.get("outcome") in {"passed", "failed"} for r in latest.values()),
        }
    )
    try:
        _ensure_runtime_directories(config)
    except Exception as exc:
        state["structured_evidence_error"] = type(exc).__name__
        summary["verification_incomplete"] = True
        if execution_summary is not None and exitstatus == 0:
            session.exitstatus = 2
            exitstatus = 2
            summary["exitstatus"] = 2
            execution_summary["process_exit_code"] = 2
            execution_summary["pytest_exitstatus"] = 2
            execution_summary["evidence_error"] = type(exc).__name__
        logger.error(f"harness report directory could not be prepared: {type(exc).__name__}")
    if execution_summary is not None:
        try:
            with (_runtime_reports_dir(config) / "execution-summary.json").open("w", encoding="utf-8") as stream:
                json.dump(execution_summary, stream, ensure_ascii=False, indent=2)
        except Exception as exc:
            state["structured_evidence_error"] = type(exc).__name__
            summary["verification_incomplete"] = True
            if exitstatus == 0:
                session.exitstatus = 2
                exitstatus = 2
                summary["exitstatus"] = 2
                execution_summary["process_exit_code"] = 2
                execution_summary["pytest_exitstatus"] = 2
            logger.error(f"structured execution summary could not be saved: {type(exc).__name__}")
    try:
        with (_runtime_reports_dir(config) / "test-summary.json").open("w", encoding="utf-8") as stream:
            json.dump(summary, stream, ensure_ascii=False, indent=2)
        metrics = state.get("metrics")
        if metrics is not None:
            metrics.session_end(exitstatus=exitstatus)
    except Exception as exc:
        logger.debug(f"harness session finalization: {exc}")
    finally:
        if is_worker:
            try:
                config.workeroutput["harness_evidence_error"] = state.get("structured_evidence_error")
                config.workeroutput["harness_exitstatus"] = int(session.exitstatus)
            except Exception:
                pass
        state["metrics"] = None
        state["attempts"].clear()
        state["results"].clear()
        state["scenario_attempts"].clear()
        state["scenario_results"].clear()
        ConfigManager._instance = None
        TokenManager.reset()
        ExecutionAuthManager._instance = None
    if not is_worker and _is_xdist_controller(config) and session.exitstatus == 2:
        pytest.exit("xdist execution evidence is incomplete", returncode=2)


@pytest.hookimpl(hookwrapper=True, trylast=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo):
    """Record reports once per item and expose rep_call during fixture teardown."""
    outcome = yield
    report = outcome.get_result()
    setattr(item, f"rep_{report.when}", report)
    pytest_semantic = _report_pytest_semantic([(report.when, report)]) if report.when == "call" else None
    if pytest_semantic is None and report.when == "call":
        pytest_semantic = _pytest_semantic_from_call(item, call, report)
    if pytest_semantic:
        report.user_properties.append(("harness_pytest_semantic", pytest_semantic))
    http_status = _http_status_from_call(call) if report.failed else None
    if http_status is not None:
        report.user_properties.append(("http_status", http_status))
    if report.when == "call":
        checkpoint_results = getattr(item, "_harness_checkpoint_results", None)
        if isinstance(checkpoint_results, list) and checkpoint_results:
            report.user_properties.append(
                ("harness_checkpoint_results", json.dumps(checkpoint_results, ensure_ascii=False))
            )
    checkpoint_outcome = _apply_checkpoint_outcome(item, report, call)
    confirmed_checkpoint_failure = any(
        row.get("status") == "FAIL" and row.get("required", True)
        for row in getattr(item, "_harness_checkpoint_results", [])
    )
    state = _state(item.config)
    scenario = _scenario_plan_for_item(item)
    attempt_id = None
    scenario_attempt = None
    if scenario is not None:
        scenario_attempt = state.get("scenario_attempts", {}).get(item.nodeid, 1)
        attempt_id = state.get("scenario_attempt_ids", {}).get(item.nodeid)
        if not attempt_id:
            attempt_id = uuid.uuid4().hex
            state.setdefault("scenario_attempt_ids", {})[item.nodeid] = attempt_id
            state.setdefault("scenario_attempt_events", {})[attempt_id] = []
        report.user_properties.extend(
            [
                ("scenario_id", scenario.scenario_id),
                ("requirement_id", scenario.requirement_id),
                ("scenario_attempt", str(scenario_attempt)),
                ("scenario_attempt_id", attempt_id),
            ]
        )
    if report.when != "call" and not (report.failed or report.skipped):
        if report.when == "teardown":
            _record_scenario_result(item)
        return
    attempts = state["attempts"]
    attempts[item.nodeid] = attempts.get(item.nodeid, 0) + 1
    count = attempts[item.nodeid]
    metadata = getattr(item.config, "_test_run_metadata", {})
    payload = {
        **metadata,
        "nodeid": item.nodeid,
        "event_id": uuid.uuid4().hex,
        "outcome": (
            {
                "XFAIL": "skipped",
                "XPASS": "passed",
                "XPASS_STRICT": "failed",
            }.get(pytest_semantic, report.outcome)
            if not confirmed_checkpoint_failure
            else report.outcome
        ),
        "attempt": count,
        "phase": report.when,
        "critical": any(name in item.keywords for name in ("p0", "core")),
        "failure_category": (
            _classify_failure(report)
            if report.failed and (pytest_semantic != "XFAIL" or confirmed_checkpoint_failure)
            else None
        ),
    }
    if pytest_semantic and not confirmed_checkpoint_failure:
        payload["pytest_semantic"] = pytest_semantic
    if checkpoint_outcome:
        payload["checkpoint_outcome"] = checkpoint_outcome
    report_properties = {str(key): str(value) for key, value in getattr(report, "user_properties", ())}
    secondary_observation = {}
    if report_properties.get("harness_secondary_outcome"):
        secondary_observation.update(
            {
                "outcome": report_properties["harness_secondary_outcome"],
                "reason": report_properties.get("harness_secondary_reason"),
            }
        )
    if pytest_semantic and confirmed_checkpoint_failure:
        secondary_observation["pytest_semantic"] = pytest_semantic
    if secondary_observation:
        payload["secondary_observation"] = secondary_observation
    if http_status is not None:
        payload["http_status"] = http_status
    if scenario is not None:
        payload.update(
            {
                "scenario_id": scenario.scenario_id,
                "requirement_id": scenario.requirement_id,
                "scenario_attempt": scenario_attempt,
                "scenario_attempt_id": attempt_id,
            }
        )
    healing_events = []
    for value in getattr(item, "funcargs", {}).values():
        events = getattr(value, "_test_erp_healing_events", None)
        if isinstance(events, list):
            healing_events.extend(event for event in events if event not in healing_events)
    if healing_events:
        payload["self_healing"] = healing_events
        payload["needs_locator_review"] = True
        report.user_properties.append(("self_healing_needs_review", "true"))
    if count > 1 and report.outcome == "passed" and not pytest_semantic:
        payload["status"] = "flaky_passed"
        report.user_properties.append(("flaky_passed", "true"))
    try:
        _ensure_runtime_directories(item.config)
        with (_runtime_reports_dir(item.config) / "test-attempts.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(payload, ensure_ascii=False) + "\n")
        state["results"].append(payload)
        if attempt_id:
            state["scenario_attempt_events"].setdefault(attempt_id, []).append(payload["event_id"])
            report.user_properties.append(("attempt_event_id", payload["event_id"]))
    except Exception as exc:
        state["structured_evidence_error"] = type(exc).__name__
        logger.error(f"test attempt evidence could not be saved: {type(exc).__name__}")

    if report.when == "teardown":
        _record_scenario_result(item)

    metrics = state.get("metrics")
    if metrics is not None:
        try:
            metrics.test_call_report(
                nodeid=report.nodeid,
                outcome=report.outcome,
                duration=getattr(report, "duration", None),
                keywords=sorted(item.keywords),
            )
        except Exception as exc:
            logger.debug(f"harness metrics: {exc}")


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    _record_controller_report(report)
    if os.getenv("AGENT_FEEDBACK_AUTO", "").lower() in {"1", "true", "yes"} and report.when == "call" and report.failed:
        try:
            append_auto_failure_record(report)
        except Exception as exc:
            logger.debug(f"agent feedback: {exc}")


def _apply_checkpoint_outcome(
    item: pytest.Item,
    report: pytest.TestReport,
    call: pytest.CallInfo | None = None,
) -> str | None:
    """Expose checkpoint failure and incomplete evidence to all Pytest reporters."""
    if report.when != "call":
        return None
    scenario = _scenario_plan_for_item(item)
    if scenario is None:
        return None
    rows = getattr(item, "_harness_checkpoint_results", [])
    phase_reports = [
        (phase, phase_report)
        for phase in ("setup", "call", "teardown")
        if (phase_report := getattr(item, f"rep_{phase}", None)) is not None
    ]
    outcome, reason = scenario_outcome_from_reports(scenario.checkpoint_ids, rows, phase_reports)
    status = outcome.value
    report.user_properties.append(("harness_checkpoint_outcome", status))
    confirmed_checkpoint_failure = any(row.get("status") == "FAIL" and row.get("required", True) for row in rows)
    pytest_semantic = _report_pytest_semantic([(report.when, report)])
    if confirmed_checkpoint_failure and pytest_semantic:
        report.user_properties[:] = [
            (key, value) for key, value in report.user_properties if key != "harness_pytest_semantic"
        ]
        report.user_properties.append(("harness_expected_pytest_semantic", pytest_semantic))
        _suppress_pytest_expected_failure(item)
    elif pytest_semantic:
        return status
    if status == ScenarioStatus.PASS.value:
        return status
    if confirmed_checkpoint_failure and status == ScenarioStatus.FAIL.value:
        was_skipped = report.skipped
        if was_skipped or pytest_semantic:
            secondary_reason = failure_observation(report)[2]
            report.user_properties.extend(
                [
                    ("harness_secondary_outcome", "SKIP" if was_skipped else pytest_semantic),
                    ("harness_secondary_reason", redact_sensitive_data(secondary_reason)[:1000]),
                ]
            )
        detail = reason.message if reason else "A required checkpoint failed."
        report.outcome = "failed"
        report.longrepr = (
            f"AssertionError: checkpoint failure for {scenario.scenario_id}: " f"{redact_sensitive_data(detail)[:1800]}"
        )
        if (was_skipped or pytest_semantic) and call is not None:
            try:
                raise AssertionError(detail)
            except AssertionError:
                call.excinfo = pytest.ExceptionInfo.from_current()
        return status
    if report.failed:
        return status
    if status == ScenarioStatus.FAIL.value:
        was_skipped = report.skipped
        if was_skipped or confirmed_checkpoint_failure and pytest_semantic:
            secondary_reason = failure_observation(report)[2]
            report.user_properties.extend(
                [
                    ("harness_secondary_outcome", "SKIP" if was_skipped else pytest_semantic),
                    ("harness_secondary_reason", redact_sensitive_data(secondary_reason)[:1000]),
                ]
            )
        detail = reason.message if reason else "A required checkpoint failed."
        report.outcome = "failed"
        report.longrepr = (
            f"AssertionError: checkpoint failure for {scenario.scenario_id}: " f"{redact_sensitive_data(detail)[:1800]}"
        )
        if (was_skipped or confirmed_checkpoint_failure and pytest_semantic) and call is not None:
            try:
                raise AssertionError(detail)
            except AssertionError:
                call.excinfo = pytest.ExceptionInfo.from_current()
        return status
    if report.skipped or getattr(report, "wasxfail", None):
        return status
    if status == ScenarioStatus.PASS.value:
        return status
    reason_text = reason.message if reason else "required checkpoint was not verified"
    incomplete_reason = {
        "DATA_NOT_READY": "required sample data is unavailable",
        "PARTIAL": "required checkpoint evidence is incomplete",
        "BLOCKED": "required environment or permission is blocked",
        "ERROR": "checkpoint evidence could not be validated",
        "NOT_APPLICABLE": "no applicable checkpoint produced a business observation",
    }.get(status, "required checkpoint was not verified")
    if report.passed:
        report.outcome = "skipped"
        report.longrepr = (
            str(report.location[0]),
            report.location[1],
            f"Harness {status}: {incomplete_reason}; {redact_sensitive_data(reason_text)[:1000]}",
        )
    return status


def _classify_failure(report: pytest.TestReport) -> str:
    exception_type, http_status, text = failure_observation(report)
    reason = failure_reason_from_observation(
        outcome="failed",
        phase=getattr(report, "when", "call"),
        exception_type=exception_type,
        http_status=http_status,
        text=text,
    )
    return {
        FailureCode.TIMEOUT: "timeout",
        FailureCode.AUTHENTICATION: "authentication_failure",
        FailureCode.ENVIRONMENT: "environment_failure",
        FailureCode.ASSERTION: "product_or_test_assertion",
    }.get(reason.code, "unknown")


def _http_status_from_call(call: pytest.CallInfo) -> str | None:
    """Read a bounded HTTP status from a raised response-aware exception."""
    exception_info = getattr(call, "excinfo", None)
    exception = getattr(exception_info, "value", None)
    response = getattr(exception, "response", None)
    status = getattr(response, "status_code", None)
    if isinstance(status, int) and not isinstance(status, bool) and 100 <= status <= 599:
        return str(status)
    if isinstance(status, str) and status.isascii() and status.isdecimal() and 100 <= int(status) <= 599:
        return status
    return None


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--env", action="store", default=os.getenv("TEST_ENV", "test"), help="Config profile: test, test_env, uat"
    )
    parser.addoption("--browser", action="store", default="chromium", help="Browser: chromium, firefox, webkit")
    parser.addoption("--headed", action="store_true", default=False, help="Run browser in headed mode")
    parser.addoption("--slow-mo", action="store", default="0", help="Slow motion delay in milliseconds")
    parser.addoption(
        "--skip-auth",
        action="store_true",
        default=False,
        help="Deprecated safety option; using it is rejected",
    )


@pytest.fixture(scope="session", autouse=True)
def load_config(request: pytest.FixtureRequest) -> None:
    """Load a fresh environment configuration for each pytest session."""
    requirement_context = getattr(request.config, "_requirement_execution_context", None)
    environment_check = _environment_validation(request.config, requirement_context)
    if environment_check["status"] != "READY":
        _record_environment_validation(_state(request.config)["run_id"], environment_check)
        raise pytest.UsageError("Environment mismatch; refusing to load a different test configuration")
    ConfigManager._instance = None
    config_manager = get_config(environment_check["pytest_environment"])
    config_profile = str(config_manager.get("env", "")).strip().lower()
    if config_profile != environment_check["expected_environment"]:
        validation = {
            **environment_check,
            "status": "ENVIRONMENT_MISMATCH",
            "config_profile": config_profile,
        }
        _record_environment_validation(_state(request.config)["run_id"], validation)
        raise pytest.UsageError("ConfigManager loaded a different environment; refusing business actions")
    _record_environment_validation(
        _state(request.config)["run_id"],
        {
            **environment_check,
            "status": "VERIFIED",
            "config_profile": config_profile,
            "config_origin": config_manager.get("origin"),
        },
    )


@pytest.fixture(scope="session", autouse=True)
def check_execution_authorization(request: pytest.FixtureRequest) -> None:
    _require_execution_authorization(request)


def _require_execution_authorization(request: pytest.FixtureRequest) -> None:
    """Require explicit authorization; malformed or missing state is denied."""
    if request.config.getoption("--skip-auth"):
        raise pytest.UsageError("--skip-auth is disabled; explicit execution authorization is mandatory")

    # The manager is process-global. Reset it at the session boundary so a
    # prior pytest invocation cannot authorize this one through stale memory.
    ExecutionAuthManager._instance = None
    try:
        status = get_auth_manager().get_authorization_status()
    except Exception:
        raise
    if not isinstance(status, dict) or status.get("authorized") is not True:
        check_authorization()
        raise pytest.UsageError("Test execution authorization was not explicitly granted")
    if not os.getenv(AUTHORIZATION_ENV_VAR, "").strip():
        raise pytest.UsageError("Test execution authorization is missing")


@pytest.fixture(scope="session")
def config_manager() -> ConfigManager:
    return get_config()


def _close_database_data_generator(generator: DatabaseDataGenerator | None) -> None:
    if generator is None:
        return
    db_helper = getattr(generator, "db_helper", None)
    if db_helper is None:
        return
    try:
        close = getattr(db_helper, "close", None)
        if callable(close):
            close()
    finally:
        generator.db_helper = None


@pytest.fixture(scope="function")
def test_data_factory():
    factory = EnhancedTestDataFactory()
    try:
        yield factory
    finally:
        _close_database_data_generator(getattr(factory, "_generators", {}).get("database"))


@pytest.fixture(scope="function")
def data_lifecycle(config_manager: ConfigManager):
    manager = TestDataLifecycleManager(env=config_manager.env)
    try:
        yield manager
    finally:
        manager.execute_cleanup()


@pytest.fixture(scope="function")
def database_data_generator():
    generator = DatabaseDataGenerator()
    try:
        yield generator
    finally:
        _close_database_data_generator(generator)


@pytest.fixture(scope="function")
def schema_factory() -> SchemaBasedFactory:
    return SchemaBasedFactory()


@pytest.fixture(scope="session")
def _browser_driver(request: pytest.FixtureRequest, config_manager: ConfigManager) -> BrowserDriver:
    driver = BrowserDriver(run_id=_run_id(request.config), worker_id=_worker_id())
    driver.start_browser(**_browser_launch_options(request, config_manager))
    try:
        yield driver
    finally:
        driver.shutdown_browser()


@pytest.fixture(scope="session")
def browser(_browser_driver: BrowserDriver) -> Browser:
    if _browser_driver.browser is None:
        raise RuntimeError("BrowserDriver did not expose a started browser")
    return _browser_driver.browser


@pytest.fixture(scope="function")
def context(
    request: pytest.FixtureRequest,
    _browser_driver: BrowserDriver,
    authenticated_storage_state: str,
):
    browser_context = _browser_driver.new_context(storage_state=authenticated_storage_state)
    try:
        yield browser_context
    finally:
        errors: list[Exception] = []
        trace_path = None
        if getattr(request.node, "rep_call", None) is not None and request.node.rep_call.failed:
            trace_path = _runtime_reports_dir(request.config) / "traces" / f"test_trace_{uuid.uuid4().hex[:8]}.zip"
            trace_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            _browser_driver.close_context(browser_context, trace_path=str(trace_path) if trace_path else None)
        except Exception as exc:
            errors.append(exc)
        if errors:
            raise RuntimeError("Browser context teardown failed") from errors[0]


@pytest.fixture(scope="session")
def _authenticated_session(
    request: pytest.FixtureRequest,
    browser: Browser,
    config_manager: ConfigManager,
    tmp_path_factory,
    test_user_credentials: dict[str, str],
) -> dict[str, Any]:
    """Authenticate once and expose all session-level authentication artifacts."""
    auth_dir = tmp_path_factory.mktemp("playwright-auth")
    auth_file = auth_dir / "state.json"
    for attempt in range(2):
        auth_context = None
        auth_page = None
        login_result, handler = ({}, None)
        try:
            auth_context = browser.new_context(
                viewport=config_manager.get("playwright.viewport", {"width": 1920, "height": 1080})
            )
            auth_page = auth_context.new_page()
            login_result, handler = _login_response_capture(auth_page)
            if not LoginPage(auth_page).login(test_user_credentials["username"], test_user_credentials["password"]):
                raise RuntimeError("登录流程未成功返回")
            if "response" not in login_result:
                raise RuntimeError("Failed to capture login API response")
            _assert_authenticated_page(auth_page, config_manager.base_url, timeout=30000)
            auth_context.storage_state(path=str(auth_file))
            login_response = login_result["response"]
            login_response["_clientid"] = login_result.get("clientid")
            login_response["_cookies"] = auth_page.context.cookies()
            return {
                "storage_state": str(auth_file),
                "login_response": login_response,
                "credentials": test_user_credentials,
                "refresh_lock": threading.Lock(),
                "refresh_count": 0,
                "login_count": 1,
                "last_login_monotonic": time.monotonic(),
            }
        except Exception as exc:
            if auth_page is not None:
                _capture_authentication_diagnostic(auth_page, f"session-{attempt + 1}", request.config)
            if attempt == 1:
                pytest.fail(f"Unable to create authenticated session: {exc}")
        finally:
            if auth_page is not None and handler is not None:
                auth_page.remove_listener("response", handler)
            if auth_page is not None:
                try:
                    auth_page.close()
                except Exception:
                    logger.debug("failed to close authentication page", exc_info=True)
            if auth_context is not None:
                try:
                    auth_context.close()
                except Exception:
                    logger.debug("failed to close authentication context", exc_info=True)
    raise AssertionError("unreachable")


@pytest.fixture(scope="function")
def page(context: BrowserContext) -> Page:
    browser_page = context.new_page()
    try:
        yield browser_page
    finally:
        browser_page.close()


@pytest.fixture(scope="function")
def logged_in_page(
    request: pytest.FixtureRequest,
    page: Page,
    config_manager: ConfigManager,
    _authenticated_session: dict[str, Any],
) -> Page:
    try:
        _assert_authenticated_page(page, config_manager.base_url, timeout=60000)
    except Exception as exc:
        logger.warning(f"认证状态失效，尝试在当前 context 重新登录: {exc}")
        try:
            if getattr(request.node, "_auth_refresh_attempted", False):
                raise RuntimeError("同一测试内认证刷新次数已达到上限")
            setattr(request.node, "_auth_refresh_attempted", True)
            _refresh_authenticated_session(
                state=_authenticated_session,
                page=page,
                request=request,
                config_manager=config_manager,
            )
        except Exception as retry_exc:
            _capture_authentication_diagnostic(page, "logged-in-page", request.config)
            pytest.fail(f"认证状态无效，重新登录失败: {retry_exc}")
    yield page


def _credentials() -> dict[str, str]:
    username = get_secret("USERNAME")
    password = get_secret("PASSWORD")
    if not username or not password:
        pytest.fail("目标环境和角色未配置完整账号")
    return {"username": str(username), "password": str(password)}


def _assert_authenticated_page(page: Page, base_url: str, timeout: int) -> None:
    try:
        page.goto(base_url, wait_until="domcontentloaded", timeout=timeout)
    except PlaywrightTimeoutError:
        pass
    page.wait_for_timeout(1000)
    if "/login" in page.url.lower():
        raise RuntimeError(f"页面被重定向到登录页: {page.url}")
    if base_url and not page.url.startswith(base_url.rstrip("/")):
        raise RuntimeError(f"页面未停留在目标应用: {page.url}")


def _capture_authentication_diagnostic(page: Page, label: str, config: pytest.Config | None = None) -> None:
    try:
        path = _runtime_screenshots_dir(config) / f"authentication-{label}-{uuid.uuid4().hex[:8]}.png"
        page.screenshot(path=str(path), full_page=True)
        with (_runtime_reports_dir(config) / "authentication-failure.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"label": label, "url": page.url}, ensure_ascii=False) + "\n")
    except Exception:
        pass


@pytest.fixture(scope="function")
def login_page(page: Page) -> LoginPage:
    return LoginPage(page)


@pytest.fixture(scope="session")
def test_user_credentials() -> dict[str, str]:
    return _credentials()


@pytest.fixture(scope="function")
def temp_report_dir(tmp_path: Path) -> Path:
    report_dir = tmp_path / "reports"
    report_dir.mkdir(exist_ok=True)
    return report_dir


@pytest.fixture(scope="session")
def api_base_url(config_manager: ConfigManager) -> str:
    return config_manager.api_base_url


@pytest.fixture(scope="session")
def ui_base_url(config_manager: ConfigManager) -> str:
    return config_manager.base_url


@pytest.fixture(scope="session")
def token_manager() -> TokenManager:
    return get_token_manager()


@pytest.fixture(scope="session")
def authenticated_storage_state(_authenticated_session: dict[str, Any]) -> str:
    return _authenticated_session["storage_state"]


@pytest.fixture(scope="session")
def login_response(
    _authenticated_session: dict[str, Any],
) -> dict:
    return _authenticated_session["login_response"]


@pytest.fixture(scope="function")
def login_token(login_response: dict) -> str:
    if login_response.get("code") == 200:
        data = login_response.get("data") or {}
        token = data.get("token") or data.get("access_token")
        if token:
            return str(token)
    pytest.fail("Failed to extract token from login response")


@pytest.fixture(scope="function")
def http_client():
    session = requests.Session()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture(scope="function")
def authenticated_http_client(http_client, login_token: str, login_response: dict) -> requests.Session:
    clientid = login_response.get("_clientid") or get_secret("CLIENTID")
    http_client.headers.update({"Authorization": f"Bearer {login_token}", "Content-Type": "application/json"})
    if clientid:
        http_client.headers["clientid"] = clientid
    for cookie in login_response.get("_cookies", []):
        http_client.cookies.set(
            cookie["name"],
            cookie["value"],
            domain=cookie.get("domain"),
            path=cookie.get("path", "/"),
        )
    try:
        yield http_client
    finally:
        # The owning http_client fixture performs the actual close.
        http_client.headers.pop("Authorization", None)


@pytest.fixture
def refresh_authenticated_http_client(
    request: pytest.FixtureRequest,
    config_manager: ConfigManager,
    _authenticated_session: dict[str, Any],
    logged_in_page: Page,
    authenticated_http_client: requests.Session,
) -> Callable[[], None]:
    """Force a fresh ERP login and synchronize browser and API authentication state."""

    def refresh() -> None:
        logged_in_page.evaluate("() => { window.localStorage.clear(); window.sessionStorage.clear(); }")
        logged_in_page.context.clear_cookies()
        _refresh_authenticated_session(
            state=_authenticated_session,
            page=logged_in_page,
            request=request,
            config_manager=config_manager,
        )
        _apply_authenticated_state_to_client(authenticated_http_client, _authenticated_session["login_response"])

    return refresh


@pytest.fixture(scope="function")
def api_client() -> APIClient:
    client = APIClient()
    try:
        yield client
    finally:
        client.close()


def _create_sales_order_facade(api_client: APIClient):
    from modules.auto_test.facades.auth_facade import AuthFacade
    from modules.auto_test.facades.sales_order_facade import SalesOrderFacade

    auth = AuthFacade(api_client)
    auth.apply_default_api_headers()
    api_client.set_auth_token(auth.get_token())
    return SalesOrderFacade(api_client)


@pytest.fixture(scope="function")
def sales_order_facade(api_client: APIClient):
    return _create_sales_order_facade(api_client)


@pytest.fixture(scope="function")
def sales_order_facade_class(api_client: APIClient):
    yield _create_sales_order_facade(api_client)


@pytest.fixture(scope="session")
def browser_driver_session(_browser_driver: BrowserDriver) -> BrowserDriver:
    """Compatibility alias backed by the shared worker-scoped browser driver."""
    return _browser_driver


@pytest.fixture(scope="function")
def browser_page(request: pytest.FixtureRequest, browser_driver_session: BrowserDriver) -> Page:
    context, page = browser_driver_session.new_context_and_page()
    trace_path = None
    try:
        yield page
    finally:
        if getattr(request.node, "rep_call", None) is not None and request.node.rep_call.failed:
            trace_dir = _runtime_reports_dir(request.config) / "traces"
            trace_dir.mkdir(parents=True, exist_ok=True)
            trace_path = str(trace_dir / f"trace-{_safe_runtime_component(request.node.nodeid)}.zip")
        browser_driver_session.close_context(context, page=page, trace_path=trace_path)


@pytest.fixture(scope="function")
def auto_cleanup():
    cleanup_items: list[tuple[Any, tuple[Any, ...], dict[str, Any]]] = []

    def add_cleanup(func, *args, **kwargs) -> None:
        cleanup_items.append((func, args, kwargs))

    yield add_cleanup
    failures: list[Exception] = []
    for func, args, kwargs in reversed(cleanup_items):
        try:
            if func(*args, **kwargs) is False:
                raise RuntimeError(f"Cleanup callback returned False: {func!r}")
        except Exception as exc:
            failures.append(exc)
    if failures:
        raise RuntimeError(f"{len(failures)} cleanup callback(s) failed") from failures[0]


@pytest.fixture(scope="function")
def screenshot_helper(page: Page, request: pytest.FixtureRequest):
    def take_screenshot(name: str) -> str:
        safe_name = _safe_artifact_name(name)
        timestamp = time.strftime("%Y%m%d_%H%M%S")
        path = _runtime_screenshots_dir(request.config) / f"{safe_name}_{timestamp}_{uuid.uuid4().hex[:6]}.png"
        page.screenshot(path=str(path), full_page=True)
        return str(path)

    return take_screenshot


def pytest_runtest_setup(item: pytest.Item) -> None:
    if item.get_closest_marker("scenario_id") is not None:
        state = _state(item.config)
        attempts = state.setdefault("scenario_attempts", {})
        attempts[item.nodeid] = attempts.get(item.nodeid, 0) + 1
        attempt_id = uuid.uuid4().hex
        state.setdefault("scenario_attempt_ids", {})[item.nodeid] = attempt_id
        state.setdefault("scenario_attempt_events", {})[attempt_id] = []
    sensitive_marker = item.get_closest_marker("sensitive")
    if sensitive_marker:
        report_sensitive_operation(
            test_name=item.name,
            operation_type=sensitive_marker.kwargs.get("operation", "增删改操作"),
            target_entities=sensitive_marker.kwargs.get("entities", []),
            estimated_impact=sensitive_marker.kwargs.get("impact", "可能影响数据完整性"),
        )


try:
    from modules.auto_test.core.logger import get_logger, setup_logger

    setup_logger()
    logger = get_logger()
except Exception:  # pragma: no cover - logging must never prevent collection
    import logging

    logger = logging.getLogger(__name__)
