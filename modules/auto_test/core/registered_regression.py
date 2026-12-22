"""Resolve active case versions into an explicit, reviewable pytest selection."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import uuid
from defusedxml import ElementTree as ET

from modules.trae_test.utils.runtime_paths import project_root, runtime_dir


def validate_script_node(script: str, *, root=None) -> None:
    root = root or project_root()
    filename, separator, node = script.partition("::")
    path = (root / filename).resolve()
    allowed = (root / "modules/auto_test/tests").resolve()
    if (
        not separator
        or not node
        or not path.is_relative_to(allowed)
        or path.suffix != ".py"
        or not path.is_file()
        or any(c in script for c in ("\n", "\r"))
    ):
        raise ValueError("A valid module pytest node ID is required")
    try:
        body = ast.parse(path.read_text(encoding="utf-8-sig")).body
        parts = node.split("[", 1)[0].split("::")
        for index, part in enumerate(parts):
            target = next(
                (
                    item
                    for item in body
                    if isinstance(item, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == part
                ),
                None,
            )
            if target is None:
                raise ValueError("Registered pytest node no longer exists")
            if index == len(parts) - 1 and (
                not isinstance(target, (ast.FunctionDef, ast.AsyncFunctionDef)) or not part.startswith("test_")
            ):
                raise ValueError("Bind a test function, not a class or module")
            body = target.body
    except SyntaxError as exc:
        raise ValueError("Registered test script has invalid syntax") from exc


def plan_registered_cases(
    registry,
    case_ids: list[str],
    *,
    include_related_p0: bool = True,
    root=None,
) -> list[dict]:
    root = root or project_root()
    active = registry.list_cases()
    by_id = {row["case_id"]: row for row in active}
    if not case_ids or any(case_id not in by_id for case_id in case_ids):
        raise ValueError("Select existing active case IDs")
    selected = [by_id[case_id] for case_id in dict.fromkeys(case_ids)]
    requirements = {row["requirement_id"] for row in selected}
    related_p0 = (
        [
            row["case_id"]
            for row in active
            if row["requirement_id"] in requirements
            and row["content"].get("优先级") == "P0"
            and row["case_id"] not in case_ids
        ]
        if include_related_p0
        else []
    )
    # P0 cases are added automatically so a caller cannot accidentally narrow
    # a run past the core safety boundary. Keep the caller's order first, then
    # append deterministic related P0 cases for a reviewable plan.
    selected.extend(by_id[case_id] for case_id in related_p0)
    for row in selected:
        validate_script_node(row["script_id"], root=root)
        script_digest = (
            registry.script_digest(row["script_id"], root=root)
            if root != project_root()
            else registry.script_digest(row["script_id"])
        )
        if row.get("script_digest") and row["script_digest"] != script_digest:
            raise ValueError(f"Case {row['case_id']} script changed; review and bind a new version")
    return selected


def run_registered_cases(
    registry,
    selected: list[dict],
    env_name: str,
    *,
    simulation_root=None,
    requested_case_ids: list[str] | None = None,
) -> int:
    from .config_manager import get_environment
    from .execution_auth import ExecutionAuthorizationError, check_authorization
    from .execution_reporting import validate_harness_environment
    from tools.report_generator import TestReportGenerator
    from modules.trae_test.orchestrator.release_quality_gate import ReleaseQualityGate

    if env_name not in {"test", "uat"}:
        raise ValueError("Only test/uat are allowed")
    check_authorization()
    requested = list(dict.fromkeys(requested_case_ids or [row["case_id"] for row in selected]))
    requested_set = set(requested)
    added_p0 = [row["case_id"] for row in selected if row["case_id"] not in requested_set]
    granted = set(os.getenv("AUTO_TEST_AUTHORIZED_CASE_IDS", "").replace(",", " ").split())
    if set(added_p0) - granted:
        raise ExecutionAuthorizationError("Authorization does not cover automatically added P0 cases")
    get_environment(env_name)
    run_id = uuid.uuid4().hex
    reports_root = simulation_root / ".runtime" / "reports" if simulation_root is not None else runtime_dir("reports")
    root = reports_root / "registered" / run_id
    root.mkdir(parents=True, exist_ok=True)
    scope_document = {
        "run_id": run_id,
        "environment": env_name,
        "requested_case_ids": requested,
        "planned_case_ids": [row["case_id"] for row in selected],
        "auto_added_p0_case_ids": added_p0,
        "authorized_auto_added_p0_case_ids": sorted(set(added_p0) & granted),
        "executed_case_ids": [],
        "authorization_status": "verified",
    }
    report = TestReportGenerator()
    report.planned_count = len(selected)
    for row in selected:
        evidence = root / f"{row['case_id']}_v{row['version']}.xml"
        env = {
            **os.environ,
            "TEST_ENV": env_name,
            "TEST_RUN_ID": f"{run_id}-{row['case_id']}",
            "TEST_ENTRYPOINT": "run_regression:registered-case",
        }
        if simulation_root is None:
            env.pop("AUTO_TEST_SIMULATION", None)
            env.pop("TEST_ERP_SIMULATION_ROOT", None)
        else:
            env["AUTO_TEST_SIMULATION"] = "true"
            env["TEST_ERP_SIMULATION_ROOT"] = str(simulation_root)
            python_path = [str(project_root()), env.get("PYTHONPATH", "")]
            env["PYTHONPATH"] = os.pathsep.join(value for value in python_path if value)
        command = [sys.executable, "-m", "pytest", "--env", env_name]
        if simulation_root is not None:
            command.extend(["-c", str(project_root() / "pytest.ini"), "--rootdir", str(simulation_root)])
        command.extend([row["script_id"], f"--junitxml={evidence}", "--tb=short"])
        status = "BLOCKED"
        detail = "Execution did not produce complete passing evidence"
        environment_verified = False
        try:
            with evidence.with_suffix(".log").open("w", encoding="utf-8") as stream:
                completed = subprocess.run(
                    command,
                    cwd=simulation_root or project_root(),
                    env=env,
                    stdout=stream,
                    stderr=subprocess.STDOUT,
                    check=False,
                    timeout=600,
                )
            validation = validate_harness_environment(
                reports_root / "runs" / f"{run_id}-{row['case_id']}" / "master", env_name, allow_legacy=True
            )
            environment_verified = validation.get("status") == "VERIFIED"
            if not environment_verified:
                detail = validation.get("status", "ENVIRONMENT_UNVERIFIED")
                scope_document.setdefault("environment_errors", {})[row["case_id"]] = validation
            if evidence.exists() and environment_verified:
                tree = ET.parse(evidence)
                nodes = list(tree.iter("testcase"))
                if list(tree.iter("failure")) or list(tree.iter("error")):
                    status = "FAIL"
                elif nodes and completed.returncode == 0 and not list(tree.iter("skipped")):
                    status, detail = "PASS", "Selected pytest node passed"
                if nodes:
                    scope_document["executed_case_ids"].append(row["case_id"])
        except (ET.ParseError, OSError, subprocess.TimeoutExpired) as exc:
            detail = type(exc).__name__
        proof = evidence if evidence.exists() else evidence.with_suffix(".log")
        if environment_verified:
            registry.record_execution(row["case_id"], row["version"], status, str(proof))
        report.add_test_result(f"{row['case_id']} v{row['version']}", status, f"{detail}; evidence={proof}")
        if not environment_verified:
            scope_document.setdefault("environment_errors", {}).setdefault(
                row["case_id"], {"status": "ENVIRONMENT_UNVERIFIED"}
            )
            break
    gate_cases = []
    for row in selected:
        content = row.get("content") or {}
        if not content:
            continue
        case = dict(content)
        case["_registered_name"] = f"{row['case_id']} v{row['version']}"
        gate_cases.append(case)
    decision = ReleaseQualityGate().evaluate(
        cases=gate_cases,
        regression_report=report,
        release_scope="module",
        require_regression=True,
        require_cases=bool(gate_cases),
    )
    report.release_decision = decision.to_dict()
    (root / "execution-scope.json").write_text(
        json.dumps(scope_document, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    report.generate_json_report(str(root / "summary.json"))
    report.generate_html_report(str(root / "summary.html"))
    print(f"登记用例执行报告: {root / 'summary.html'}")
    if scope_document.get("environment_errors"):
        return 2
    return 1 if decision.status == "BLOCKED" else 2 if not decision.can_deliver else 0
