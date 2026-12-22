"""Requirement-scoped regression, retest, archive, and workbench process contract."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

from modules.trae_test.utils.case_registry import CaseRegistry

ROOT = Path(__file__).resolve().parents[2]
REQUIREMENT_ID = "990610"


def _sample_plan() -> str:
    from tests.unit.test_plan_to_html import SAMPLE_PLAN

    plan = SAMPLE_PLAN.replace("999999", REQUIREMENT_ID).replace("S1", "S01").replace("S2", "S02")
    plan = plan.replace("| R1 |", f"| {REQUIREMENT_ID} |")
    plan = plan.replace(
        "| 自动化 | 按钮断言 |",
        "| 自动化 | 按钮断言 |\n| 关联用例 | TC-S01 |\n| 检查点 | C01 |\n| UAT复测 | 是 |",
    )
    plan = plan.replace(
        "| 自动化 | 文件对账 |",
        "| 自动化 | 文件对账 |\n| 关联用例 | TC-S02 |\n| 检查点 | C02 |\n| UAT复测 | 是 |",
    )
    return plan


def _seed_simulation() -> tuple[Path, Path]:
    simulation_root = ROOT / ".runtime" / "simulations" / f"phase1b-requirement-{uuid.uuid4().hex[:12]}"
    script = simulation_root / "modules" / "auto_test" / "tests" / "test_requirement_simulation.py"
    script.parent.mkdir(parents=True)
    script.write_text(
        """import os
import json
from pathlib import Path
import pytest

def _record_config(request, config_manager):
    pytest_environment = request.config.getoption("--env")
    process_environment = os.getenv("TEST_ENV", "").strip().lower()
    config_environment = config_manager.get("env")
    assert pytest_environment == process_environment == config_environment
    target = Path(os.environ["SIM_CONFIG_OBSERVATION_PATH"])
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({
            "run_id": os.getenv("TEST_RUN_ID"),
            "pytest_environment": pytest_environment,
            "process_environment": process_environment,
            "config_environment": config_environment,
            "config_origin": config_manager.get("origin"),
        }) + "\\n")

@pytest.mark.p0
@pytest.mark.requirement("990610")
@pytest.mark.scenario_id("990610:S01")
@pytest.mark.checkpoint("C01")
def test_s01(execution_checkpoints, request, config_manager):
    _record_config(request, config_manager)
    mode = os.getenv("SIM_S01_MODE", "fail")
    if mode == "fail":
        execution_checkpoints.record("C01", "FAIL", evidence="sim:S01", reason="local simulated mismatch", observation={"actual_count": 1})
    elif mode == "data_shortage":
        execution_checkpoints.record("C01", "DATA_NOT_READY", reason="local simulated sample shortage")
    else:
        execution_checkpoints.record("C01", "PASS", evidence="sim:S01", observation={"actual_count": 2})

@pytest.mark.p1
@pytest.mark.requirement("990610")
@pytest.mark.scenario_id("990610:S02")
@pytest.mark.checkpoint("C02")
def test_s02(execution_checkpoints, request, config_manager):
    _record_config(request, config_manager)
    mode = os.getenv("SIM_S02_MODE", "data_shortage")
    if mode == "data_shortage":
        execution_checkpoints.record("C02", "DATA_NOT_READY", reason="local simulated sample shortage")
    elif mode == "fail":
        execution_checkpoints.record("C02", "FAIL", evidence="sim:S02", reason="local simulated mismatch", observation={"actual_count": 1})
    else:
        execution_checkpoints.record("C02", "PASS", evidence="sim:S02", observation={"actual_count": 2})
""",
        encoding="utf-8",
    )
    (simulation_root / "conftest.py").write_text(
        """import os
import json
from pathlib import Path
import pytest

def pytest_collection_modifyitems(config, items):
    forced = os.getenv("SIM_FORCE_PYTEST_ENV")
    if forced:
        config.option.env = forced

@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_sessionfinish(session, exitstatus):
    yield
    if os.getenv("SIM_TAMPER_HARNESS_ENV") == "true":
        root = Path(os.environ["TEST_ERP_SIMULATION_ROOT"])
        summary = root / ".runtime" / "reports" / "runs" / os.environ["TEST_RUN_ID"] / "master" / "execution-summary.json"
        if summary.exists():
            data = json.loads(summary.read_text(encoding="utf-8"))
            data["environment"] = "uat"
            summary.write_text(json.dumps(data), encoding="utf-8")
    if os.getenv("SIM_TAMPER_SCENARIO_ENV") == "true":
        root = Path(os.environ["TEST_ERP_SIMULATION_ROOT"])
        results = root / ".runtime" / "reports" / "runs" / os.environ["TEST_RUN_ID"] / "master" / "scenario-results.jsonl"
        if results.exists():
            rows = [json.loads(line) for line in results.read_text(encoding="utf-8").splitlines() if line]
            rows[0]["environment"] = "uat"
            results.write_text("".join(json.dumps(row) + "\\n" for row in rows), encoding="utf-8")
""",
        encoding="utf-8",
    )
    plan = simulation_root / "workspace" / "20261215" / f"需求{REQUIREMENT_ID}_本地模拟_测试计划.md"
    plan.parent.mkdir(parents=True)
    plan.write_text(_sample_plan(), encoding="utf-8")

    registry = CaseRegistry(simulation_root / "data" / "private" / "case_registry.sqlite3")
    created = "2026-12-15T00:00:00+00:00"
    with registry._connect() as db:
        for case_id, scenario, checkpoint, priority in (
            ("TC-S01", "S01", "C01", "P0"),
            ("TC-S02", "S02", "C02", "P1"),
        ):
            script_id = f"modules/auto_test/tests/test_requirement_simulation.py::test_{scenario.lower()}"
            content = {
                "需求ID": REQUIREMENT_ID,
                "用例名称": f"隔离模拟 {scenario}",
                "优先级": priority,
                "知识库关联": "local simulated requirement only",
                "_runtime_quality": {"final_audit_passed": True, "needs_human_review": False},
            }
            db.execute(
                "INSERT INTO cases VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    case_id,
                    1,
                    REQUIREMENT_ID,
                    hashlib.sha256(case_id.encode()).hexdigest(),
                    json.dumps(content),
                    1,
                    script_id,
                    "isolated Phase 1B simulation",
                    created,
                ),
            )
            db.execute(
                "INSERT INTO script_snapshots VALUES (?,?,?)",
                (case_id, 1, registry.script_digest(script_id, root=simulation_root)),
            )
    return simulation_root, plan


def _run_cli(simulation_root: Path, *arguments: str, **overrides: str):
    env = os.environ.copy()
    env.update(
        {
            "AUTO_TEST_AUTHORIZED": "true",
            "AUTHORIZED_BY": "local Phase 1B contract test",
            "AUTHORIZED_AT": "2026-12-15T00:00:00+08:00",
            "TEST_ENV": "test",
            "PYTEST_ADDOPTS": "",
            "PYTHONPATH": str(ROOT),
            "PYTHONIOENCODING": "utf-8",
            "NO_COLOR": "1",
            "SIM_CONFIG_OBSERVATION_PATH": str(simulation_root / ".runtime" / "reports" / "config-observation.jsonl"),
        }
    )
    env.update(overrides)
    command = [
        sys.executable,
        str(ROOT / "tools" / "run_regression.py"),
        "--requirement-id",
        REQUIREMENT_ID,
        "--simulation-root",
        str(simulation_root),
        *arguments,
    ]
    started = time.perf_counter()
    completed = subprocess.run(
        command,
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
        check=False,
    )
    return completed, time.perf_counter() - started


def _run_registered_cli(simulation_root: Path, *arguments: str, **overrides: str):
    env = os.environ.copy()
    env.update(
        {
            "AUTO_TEST_AUTHORIZED": "true",
            "AUTHORIZED_BY": "local registered-case contract test",
            "AUTHORIZED_AT": "2026-12-15T00:00:00+08:00",
            "TEST_ENV": "test",
            "PYTEST_ADDOPTS": "",
            "PYTHONPATH": str(ROOT),
            "PYTHONIOENCODING": "utf-8",
            "NO_COLOR": "1",
            "AUTO_TEST_AUTHORIZED_CASE_IDS": "TC-S01",
            "SIM_CONFIG_OBSERVATION_PATH": str(simulation_root / ".runtime" / "reports" / "config-observation.jsonl"),
        }
    )
    env.update(overrides)
    command = [
        sys.executable,
        str(ROOT / "tools" / "run_regression.py"),
        "--simulation-root",
        str(simulation_root),
        *arguments,
    ]
    started = time.perf_counter()
    completed = subprocess.run(
        command,
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
        check=False,
    )
    return completed, time.perf_counter() - started


def _output_json(completed: subprocess.CompletedProcess[str]) -> dict:
    assert completed.stdout.strip(), completed.stderr
    return json.loads(completed.stdout)


def _output_json_objects(output: str) -> list[dict]:
    decoder = json.JSONDecoder()
    objects = []
    cursor = 0
    while cursor < len(output):
        start = output.find("{", cursor)
        if start < 0:
            break
        try:
            value, end = decoder.raw_decode(output[start:])
        except ValueError:
            cursor = start + 1
            continue
        if isinstance(value, dict):
            objects.append(value)
        cursor = start + end
    return objects


def test_requirement_execution_retest_archive_workbench_and_environment_isolation():
    simulation_root, _ = _seed_simulation()
    reports_root = simulation_root / ".runtime" / "reports"
    baseline = {"local_simulation_only": True, "requirement_id": REQUIREMENT_ID, "steps": []}

    preview, _ = _run_cli(simulation_root)
    plan_result = _output_json(preview)
    assert preview.returncode == 0
    assert plan_result["mode"] == "requirement_execution_plan"
    assert plan_result["requirement_id"] == REQUIREMENT_ID
    assert [row["scenario_id"] for row in plan_result["selected_scenarios"]] == [
        "S01",
        "S02",
    ]
    assert [row["checkpoint_ids"] for row in plan_result["selected_scenarios"]] == [["C01"], ["C02"]]
    assert all(row["executable"] for row in plan_result["selected_scenarios"])

    first, first_seconds = _run_cli(
        simulation_root,
        "--execute",
        "--defect-id",
        "S01=SIM-BUG-001",
        "--build-version",
        "sim-app-1",
        SIM_S01_MODE="fail",
        SIM_S02_MODE="data_shortage",
    )
    first_result = _output_json(first)
    assert first.returncode == 1
    assert first_result["archive_saved"] is True
    assert first_result["refresh_status"] == "REFRESHED"
    assert first_result["scenario_results"]["S01"]["状态"] == "失败"
    assert first_result["scenario_results"]["S02"]["状态"] == "数据不足"
    assert first_result["actual_verification_completion_rate"]["rate"] == 0.5
    first_run = first_result["run_id"]
    first_master = reports_root / "runs" / first_run / "master"
    structured = json.loads((first_master / "execution-summary.json").read_text(encoding="utf-8"))
    legacy = json.loads((first_master / "test-summary.json").read_text(encoding="utf-8"))
    for name in ("execution-context.json", "execution-plan.json", "execution-summary.json"):
        assert json.loads((first_master / name).read_text(encoding="utf-8"))["environment"] == "test"
    first_context = json.loads((first_master / "execution-context.json").read_text(encoding="utf-8"))
    first_plan = json.loads((first_master / "execution-plan.json").read_text(encoding="utf-8"))
    first_environment_validation = json.loads(
        (first_master / "environment-validation.json").read_text(encoding="utf-8")
    )
    assert first_environment_validation["status"] == "VERIFIED"
    assert first_environment_validation["config_profile"] == "test"
    assert first_context["build_version"] == first_context["erp_build_version"] == "sim-app-1"
    assert first_context["automation_git_version"]
    assert len(first_context["script_digest"]) == 64
    assert first_context["plan_fingerprint"] == first_plan["plan_fingerprint"]
    assert first_context["execution_scope_digest"] == first_plan["execution_scope_digest"]
    first_observations = [
        json.loads(line)
        for line in (reports_root / "config-observation.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    current_observations = [row for row in first_observations if row["run_id"] == first_run]
    assert len(current_observations) == 2
    assert all(
        row["pytest_environment"] == row["process_environment"] == row["config_environment"] == "test"
        for row in current_observations
    )
    assert structured["quality_gate"]["status"] == "BLOCKED"
    assert legacy["exitstatus"] == 1
    assert (reports_root / "runs" / first_run / "master" / "junit.xml").is_file()
    first_evidence = json.loads(Path(first_result["evidence_file"]).read_text(encoding="utf-8"))
    first_checkpoint = first_evidence["结果"]["S01"]["checkpoint_evidence"]["checkpoints"][0]
    attempt_log = (
        reports_root
        / "runs"
        / first_run
        / "master"
        / first_checkpoint["attempt_evidence"].split("/", 1)[1].split("#", 1)[0]
    )
    assert first_checkpoint["attempt_event_id"] in attempt_log.read_text(encoding="utf-8")
    first_dossier = _run_dossier(simulation_root)
    assert first_dossier["测试档案"]["累计"]["test"]["场景"]["S01"]["缺陷"] == "SIM-BUG-001"
    assert first_dossier["测试档案"]["累计"]["test"]["场景"]["S02"]["结果"] == "数据不足"

    failed_retest, failed_retest_seconds = _run_cli(
        simulation_root,
        "--retest",
        "failed",
        "--execute",
        "--build-version",
        "sim-app-2",
        SIM_S01_MODE="pass",
        SIM_S02_MODE="data_shortage",
    )
    failed_retest_result = _output_json(failed_retest)
    assert failed_retest.returncode == 2  # defect-only pass remains a partial scenario verification
    assert failed_retest_result["planned_scenarios"] == 1
    assert failed_retest_result["scenario_results"]["S01"]["defect_id"] == "SIM-BUG-001"
    assert failed_retest_result["archive_saved"] is True
    assert failed_retest_result["quality_gate"]["can_deliver"] is False
    retest_context = json.loads(
        (
            reports_root / "runs" / failed_retest_result["run_id"] / "master" / "requirement-execution-context.json"
        ).read_text(encoding="utf-8")
    )
    assert list(retest_context["scenario_scope"]) == [f"{REQUIREMENT_ID}:S01"]
    assert retest_context["scenario_scope"][f"{REQUIREMENT_ID}:S01"]["defect_id"] == "SIM-BUG-001"
    assert retest_context["scenario_scope"][f"{REQUIREMENT_ID}:S01"]["case_version"] == 1
    assert retest_context["scenario_scope"][f"{REQUIREMENT_ID}:S01"]["checkpoint_ids"] == ["C01"]
    assert len(retest_context["scenario_scope"][f"{REQUIREMENT_ID}:S01"]["script_digest"]) == 64
    harness_context = json.loads(
        (reports_root / "runs" / failed_retest_result["run_id"] / "master" / "execution-context.json").read_text(
            encoding="utf-8"
        )
    )
    assert harness_context["build_version"] == "sim-app-2"

    supplemental, supplemental_seconds = _run_cli(
        simulation_root,
        "--retest",
        "incomplete",
        "--execute",
        "--build-version",
        "sim-app-2",
        SIM_S01_MODE="pass",
        SIM_S02_MODE="pass",
    )
    supplemental_result = _output_json(supplemental)
    assert supplemental.returncode == 2
    assert supplemental_result["planned_scenarios"] == 2
    assert supplemental_result["quality_gate"]["can_deliver"] is False
    assert supplemental_result["actual_verification_completion_rate"]["rate"] == 0.5
    closure_archive = _confirm_simulated_defect_closure(simulation_root, supplemental_result["evidence_file"])
    assert closure_archive["测试档案"]["未关闭"] == 0

    final_test_retest, _ = _run_cli(
        simulation_root,
        "--retest",
        "incomplete",
        "--execute",
        "--build-version",
        "sim-app-2",
        SIM_S01_MODE="pass",
        SIM_S02_MODE="pass",
    )
    final_test_result = _output_json(final_test_retest)
    assert final_test_retest.returncode == 0
    assert final_test_result["planned_scenarios"] == 1
    assert final_test_result["quality_gate"]["can_deliver"] is True
    assert final_test_result["actual_verification_completion_rate"]["rate"] == 1.0
    test_dossier = _run_dossier(simulation_root)
    assert test_dossier["测试档案"]["累计"]["test"]["已通过"] == ["S01", "S02"]
    assert test_dossier["测试档案"]["累计"]["uat"]["场景"] == {}
    assert test_dossier["测试档案"]["未关闭"] == 0

    legacy_started = time.perf_counter()
    legacy_run, _ = _run_registered_cli(
        simulation_root,
        "--case-id",
        "TC-S01",
        "--case-id",
        "TC-S02",
        "--execute",
        SIM_S01_MODE="pass",
        SIM_S02_MODE="pass",
    )
    legacy_seconds = time.perf_counter() - legacy_started
    assert legacy_run.returncode == 0, legacy_run.stdout + legacy_run.stderr
    assert "登记用例执行报告" in legacy_run.stdout
    legacy_scope_files = sorted(
        (reports_root / "registered").glob("*/execution-scope.json"),
        key=lambda path: path.stat().st_mtime,
    )
    legacy_scope = json.loads(legacy_scope_files[-1].read_text(encoding="utf-8"))
    assert legacy_scope["environment"] == "test"
    assert legacy_scope["planned_case_ids"] == ["TC-S01", "TC-S02"]
    assert legacy_scope["executed_case_ids"] == ["TC-S01", "TC-S02"]
    legacy_observations = [
        json.loads(line)
        for line in (reports_root / "config-observation.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    legacy_observations = [row for row in legacy_observations if row["run_id"].startswith(legacy_scope["run_id"] + "-")]
    assert len(legacy_observations) == 2
    assert all(row["config_environment"] == "test" for row in legacy_observations)

    new_full_run, new_full_seconds = _run_cli(
        simulation_root,
        "--execute",
        "--build-version",
        "sim-app-2",
        SIM_S01_MODE="pass",
        SIM_S02_MODE="pass",
    )
    new_full_result = _output_json(new_full_run)
    assert new_full_run.returncode == 0
    assert new_full_result["archive_saved"] is True
    assert new_full_result["refresh_status"] == "REFRESHED"

    uat_run, uat_seconds = _run_cli(
        simulation_root,
        "--env",
        "uat",
        "--execute",
        "--build-version",
        "sim-uat-2",
        SIM_S01_MODE="pass",
        SIM_S02_MODE="pass",
    )
    uat_result = _output_json(uat_run)
    assert uat_run.returncode == 0
    assert uat_result["environment"] == "uat"
    uat_master = reports_root / "runs" / uat_result["run_id"] / "master"
    for name in ("execution-context.json", "execution-plan.json", "execution-summary.json"):
        assert json.loads((uat_master / name).read_text(encoding="utf-8"))["environment"] == "uat"
    uat_validation = json.loads((uat_master / "environment-validation.json").read_text(encoding="utf-8"))
    assert uat_validation["status"] == "VERIFIED"
    assert uat_validation["config_profile"] == "uat"
    uat_observations = [
        json.loads(line)
        for line in (reports_root / "config-observation.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    uat_observations = [row for row in uat_observations if row["run_id"] == uat_result["run_id"]]
    assert len(uat_observations) == 2
    assert all(
        row["pytest_environment"] == row["process_environment"] == row["config_environment"] == "uat"
        for row in uat_observations
    )
    assert {row["config_origin"] for row in current_observations}.isdisjoint(
        {row["config_origin"] for row in uat_observations}
    )
    assert uat_result["quality_gate"]["can_deliver"] is True
    assert uat_result["release_advice"] == "核对部署、人工记录和版本后评估发布，不能自动放行"
    final_dossier = _run_dossier(simulation_root)
    ledger = final_dossier["测试档案"]
    assert ledger["累计"]["test"]["已通过"] == ["S01", "S02"]
    assert ledger["累计"]["uat"]["已通过"] == ["S01", "S02"]
    assert ledger["发布建议"] == uat_result["release_advice"]
    assert ledger["未关闭"] == 0
    workbench = Path(final_dossier["需求目录"])
    assert (workbench / "需求工作台.html").is_file()
    assert (simulation_root / "workspace" / "个人测试工作台.html").is_file()

    test_events = list((workbench / ".records" / "execution.jsonl").read_text(encoding="utf-8").splitlines())
    assert len(test_events) >= 4
    duplicate_archive = _replay_latest_batch(simulation_root)
    assert duplicate_archive["测试档案"]["归档批次"] == ledger["归档批次"]

    baseline["comparison"] = {
        "legacy_registered_case_result": "PASS 2/2",
        "requirement_scoped_test_result": "PASS 2/2",
        "requirement_scoped_uat_result": "PASS 2/2",
        "legacy_execution_seconds": round(legacy_seconds, 3),
        "new_full_requirement_execution_seconds": round(new_full_seconds, 3),
        "first_failure_cycle_seconds": round(first_seconds, 3),
        "failed_retest_seconds": round(failed_retest_seconds, 3),
        "supplemental_test_seconds": round(supplemental_seconds, 3),
        "uat_execution_seconds": round(uat_seconds, 3),
        "legacy_automatic_archive_and_workbench_refresh": False,
        "new_requirement_command_automatic_archive_and_refresh": True,
        "manual_steps_legacy_after_execution": [
            "match the registered case to the formal scenario",
            "reconcile JUnit and scenario evidence",
            "prepare the redacted requirement batch",
            "archive to the TEST or UAT cumulative ledger",
            "refresh requirement and personal workbenches",
        ],
        "manual_steps_requirement_scoped_entry": [],
        "limitation": "Measured only with fixed local simulation data; no ERP or operator wall-clock baseline.",
    }
    baseline["steps"] = [
        {"flow": "legacy", "action": "registered case execution", "seconds": round(legacy_seconds, 3), "scenarios": 2},
        {
            "flow": "requirement",
            "action": "full TEST requirement execution plus archive and workbench refresh",
            "seconds": round(new_full_seconds, 3),
            "scenarios": 2,
        },
        {
            "flow": "retest",
            "action": "failed scenario selected by defect history",
            "seconds": round(failed_retest_seconds, 3),
            "scenarios": 1,
        },
        {
            "flow": "supplement",
            "action": "incomplete TEST scenarios selected and completed",
            "seconds": round(supplemental_seconds, 3),
            "scenarios": 2,
        },
        {
            "flow": "uat",
            "action": "independent UAT requirement execution and archive",
            "seconds": round(uat_seconds, 3),
            "scenarios": 2,
        },
    ]
    baseline_path = reports_root / "phase1b-local-baseline.json"
    baseline_path.parent.mkdir(parents=True, exist_ok=True)
    baseline_path.write_text(json.dumps(baseline, ensure_ascii=False, indent=2), encoding="utf-8")


def test_unlinked_failure_stays_visible_and_can_be_linked_before_retest():
    simulation_root, _ = _seed_simulation()
    first, _ = _run_cli(
        simulation_root,
        "--execute",
        "--build-version",
        "sim-app-1",
        SIM_S01_MODE="fail",
        SIM_S02_MODE="data_shortage",
    )
    first_result = _output_json(first)
    assert first.returncode == 1
    assert first_result["archive_saved"] is True
    assert first_result["unlinked_failures"] == ["S01"]
    first_tracking = first_result["scenario_results"]["S01"]["defect_tracking"]
    assert first_tracking == {
        "business_failure_confirmed": True,
        "formal_defect_id": None,
        "defect_registration_status": "UNLINKED",
        "retest_candidate": True,
        "formal_defect_closed": False,
    }
    archive = _run_dossier(simulation_root)["测试档案"]["累计"]["test"]["场景"]["S01"]
    assert archive["结果"] == "失败"
    assert archive["缺陷登记状态"] == "待关联"
    assert archive["下一步"]
    assert "缺陷" not in archive
    # Older archives used 部分验证 for an unlinked FAIL. Read its evidence without rewriting it.
    from tools.run_regression import _historical_failure_evidence

    legacy = {**archive, "结果": "部分验证"}
    assert _historical_failure_evidence(legacy, "S01", project_root=simulation_root)

    preview, _ = _run_cli(simulation_root, "--retest", "failed", "--build-version", "sim-app-1")
    preview_result = _output_json(preview)
    assert preview.returncode == 0
    assert [row["scenario_id"] for row in preview_result["selected_scenarios"]] == ["S01"]
    assert preview_result["selected_scenarios"][0]["defect_registration_status"] == "UNLINKED"
    assert preview_result["selected_scenarios"][0]["retest_candidate"] is True

    unlinked_retest, _ = _run_cli(
        simulation_root,
        "--retest",
        "failed",
        "--execute",
        "--build-version",
        "sim-app-1",
        SIM_S01_MODE="pass",
        SIM_S02_MODE="data_shortage",
    )
    unlinked_result = _output_json(unlinked_retest)
    assert unlinked_retest.returncode == 2
    assert unlinked_result["unlinked_failures"] == ["S01"]
    assert unlinked_result["scenario_results"]["S01"]["状态"] == "通过"
    assert unlinked_result["quality_gate"]["can_deliver"] is False
    preserved = _run_dossier(simulation_root)["测试档案"]
    assert preserved["累计"]["test"]["场景"]["S01"]["结果"] == "通过"
    assert preserved["未解决失败"][0]["状态"] == "待关联"
    assert preserved["未解决失败"][0]["原始失败"]["结果"] == "失败"

    retest, _ = _run_cli(
        simulation_root,
        "--retest",
        "failed",
        "--defect-id",
        "S01=SIM-EXISTING-DEFECT-001",
        "--execute",
        "--build-version",
        "sim-app-1",
        SIM_S01_MODE="pass",
        SIM_S02_MODE="data_shortage",
    )
    retest_result = _output_json(retest)
    assert retest.returncode == 2
    assert retest_result["planned_scenarios"] == 1
    tracking = retest_result["scenario_results"]["S01"]["defect_tracking"]
    assert tracking["business_failure_confirmed"] is False
    assert tracking["formal_defect_id"] == "SIM-EXISTING-DEFECT-001"
    assert tracking["defect_registration_status"] == "LINKED"
    assert tracking["formal_defect_closed"] is False
    assert retest_result["quality_gate"]["can_deliver"] is False

    no_retest, _ = _run_cli(
        simulation_root,
        "--retest",
        "failed",
        "--build-version",
        "sim-app-1",
    )
    no_retest_result = _output_json(no_retest)
    assert no_retest.returncode == 0
    assert no_retest_result["selected_scenarios"] == []
    assert no_retest_result["open_defects_waiting_for_closure"] == [
        {
            "scenario_id": f"{REQUIREMENT_ID}:S01",
            "defect_id": "SIM-EXISTING-DEFECT-001",
            "formal_defect_closed": False,
            "retest_candidate": False,
        }
    ]


def test_cr5_unlinked_failure_survives_incomplete_and_full_pass():
    simulation_root, _ = _seed_simulation()
    first, _ = _run_cli(
        simulation_root, "--execute", "--build-version", "sim-app-1", SIM_S01_MODE="fail", SIM_S02_MODE="pass"
    )
    first_result = _output_json(first)
    assert first.returncode == 1 and first_result["archive_saved"]
    assert first_result["unlinked_failures"] == ["S01"]

    incomplete, _ = _run_cli(
        simulation_root, "--retest", "failed", "--execute", "--build-version", "sim-app-1", SIM_S01_MODE="data_shortage"
    )
    incomplete_result = _output_json(incomplete)
    assert incomplete.returncode == 2 and incomplete_result["archive_saved"]
    assert incomplete_result["scenario_results"]["S01"]["状态"] == "数据不足"
    preview, _ = _run_cli(simulation_root, "--retest", "failed", "--build-version", "sim-app-1")
    assert [s["scenario_id"] for s in _output_json(preview)["selected_scenarios"]] == ["S01"]

    full, _ = _run_cli(
        simulation_root, "--execute", "--build-version", "sim-app-1", SIM_S01_MODE="pass", SIM_S02_MODE="pass"
    )
    full_result = _output_json(full)
    assert full.returncode == 2 and full_result["archive_saved"]
    assert full_result["quality_gate"]["can_deliver"] is False
    assert any(x["code"] == "UNRESOLVED_FAILURES" for x in full_result["quality_gate"]["blocking_issues"])
    dossier_result = _run_dossier(simulation_root)
    ledger = dossier_result["测试档案"]
    assert ledger["累计"]["test"]["场景"]["S01"]["结果"] == "通过"
    assert ledger["未解决失败"][0]["原始失败"]["依据"] == [Path(first_result["evidence_file"]).name]
    assert "S01" in ledger["累计"]["test"]["待核"]
    workbench = (Path(dossier_result["需求目录"]) / "需求工作台.html").read_text(encoding="utf-8")
    assert "失败待关联" in workbench and first_result["run_id"] in workbench
    preview, _ = _run_cli(simulation_root, "--retest", "failed", "--build-version", "sim-app-1")
    assert _output_json(preview)["selected_scenarios"][0]["defect_registration_status"] == "UNLINKED"
    linked, _ = _run_cli(
        simulation_root,
        "--retest",
        "failed",
        "--defect-id",
        "S01=SIM-CR5-001",
        "--execute",
        "--build-version",
        "sim-app-1",
        SIM_S01_MODE="pass",
    )
    linked_result = _output_json(linked)
    assert linked.returncode == 2 and not linked_result["quality_gate"]["can_deliver"]
    issue = _run_dossier(simulation_root)["测试档案"]["未解决失败"][0]
    assert issue["缺陷"] == "SIM-CR5-001" and issue["原始失败"]["结果"] == "失败"
    closed = _confirm_simulated_defect_closure(simulation_root, linked_result["evidence_file"], "SIM-CR5-001")
    assert closed["测试档案"]["未解决失败"] == []


def test_cr5_uat_pass_cannot_close_test_failure():
    simulation_root, _ = _seed_simulation()
    first, _ = _run_cli(
        simulation_root, "--execute", "--build-version", "sim-app-1", SIM_S01_MODE="fail", SIM_S02_MODE="pass"
    )
    assert first.returncode == 1
    uat, _ = _run_cli(
        simulation_root,
        "--env",
        "uat",
        "--execute",
        "--build-version",
        "sim-app-1",
        SIM_S01_MODE="pass",
        SIM_S02_MODE="pass",
    )
    result = _output_json(uat)
    assert uat.returncode == 2 and result["archive_saved"]
    assert result["quality_gate"]["can_deliver"] is False
    ledger = _run_dossier(simulation_root)["测试档案"]
    assert ledger["未解决失败"][0]["环境"] == "test"
    assert ledger["累计"]["uat"]["场景"]["S01"]["实际执行结果"] == "通过"


def test_cr6_failed_association_retest_and_pass_keep_one_issue():
    simulation_root, _ = _seed_simulation()
    first, _ = _run_cli(
        simulation_root, "--execute", "--build-version", "sim-app-1", SIM_S01_MODE="fail", SIM_S02_MODE="pass"
    )
    first_result = _output_json(first)
    assert first.returncode == 1 and first_result["unlinked_failures"] == ["S01"]
    origin = _run_dossier(simulation_root)["测试档案"]["未解决失败"][0]["原始失败"]

    for attempt in range(2):
        failed, _ = _run_cli(
            simulation_root,
            "--retest",
            "failed",
            "--defect-id",
            "S01=BUG-1",
            "--execute",
            "--build-version",
            "sim-app-1",
            SIM_S01_MODE="fail",
        )
        result = _output_json(failed)
        assert failed.returncode == 1 and result["archive_saved"]
        assert not result["quality_gate"]["can_deliver"]
        ledger = _run_dossier(simulation_root)["测试档案"]
        assert ledger["未关闭"] == 1
        issue = ledger["未解决失败"][0]
        assert issue["缺陷"] == "BUG-1" and issue["原始失败"] == origin
        assert len(issue["失败记录"]) == attempt + 2
        assert issue["失败记录"][-1]["依据"] == [Path(result["evidence_file"]).name]
        preview, _ = _run_cli(simulation_root, "--retest", "failed", "--build-version", "sim-app-1")
        selected = _output_json(preview)["selected_scenarios"]
        assert [(s["scenario_id"], s["defect_id"]) for s in selected] == [("S01", "BUG-1")]

    passed, _ = _run_cli(
        simulation_root,
        "--retest",
        "failed",
        "--defect-id",
        "S01=BUG-1",
        "--execute",
        "--build-version",
        "sim-app-1",
        SIM_S01_MODE="pass",
    )
    result = _output_json(passed)
    assert passed.returncode == 2 and result["archive_saved"]
    assert not result["quality_gate"]["can_deliver"]
    ledger = _run_dossier(simulation_root)["测试档案"]
    issue = ledger["未解决失败"][0]
    assert ledger["未关闭"] == 1 and issue["状态"] == "未关闭"
    assert issue["最近执行结果"] == "通过" and len(issue["失败记录"]) == 3
    assert issue["原始失败"] == origin
    assert ledger["累计"]["uat"]["场景"] == {}
    preview, _ = _run_cli(simulation_root, "--retest", "failed", "--build-version", "sim-app-1")
    assert _output_json(preview)["selected_scenarios"] == []
    assert _output_json(preview)["open_defects_waiting_for_closure"][0]["defect_id"] == "BUG-1"

    closed = _confirm_simulated_defect_closure(simulation_root, result["evidence_file"], "BUG-1")
    assert closed["测试档案"]["未关闭"] == 0
    new_failure, _ = _run_cli(
        simulation_root, "--execute", "--build-version", "sim-app-1", SIM_S01_MODE="fail", SIM_S02_MODE="pass"
    )
    assert new_failure.returncode == 1
    observations = simulation_root / ".runtime/reports/config-observation.jsonl"
    before = observations.read_bytes()
    rejected, _ = _run_cli(
        simulation_root,
        "--retest",
        "failed",
        "--defect-id",
        "S01=BUG-1",
        "--execute",
        "--build-version",
        "sim-app-1",
        SIM_S01_MODE="pass",
    )
    assert rejected.returncode == 2 and _output_json(rejected)["status"] == "PLAN_INVALID"
    assert observations.read_bytes() == before
    ledger = _run_dossier(simulation_root)["测试档案"]
    assert ledger["未关闭"] == 1 and ledger["未解决失败"][0]["状态"] == "待关联"


def test_requirement_execution_blocks_environment_conflict_before_archive():
    simulation_root, _ = _seed_simulation()
    result, _ = _run_cli(
        simulation_root,
        "--execute",
        SIM_S01_MODE="pass",
        SIM_S02_MODE="pass",
        SIM_FORCE_PYTEST_ENV="uat",
    )
    outcome = _output_json(result)
    assert result.returncode == 2
    assert outcome["status"] == "ENVIRONMENT_MISMATCH"
    assert outcome["execution_started"] is False
    assert outcome["archive_saved"] is False
    assert outcome["environment_validation"]["expected_environment"] == "test"
    assert outcome["environment_validation"]["pytest_environment"] == "uat"
    assert outcome["environment_validation"]["process_environment"] == "test"
    assert outcome["executed_scenarios"] == 0
    event_logs = list((simulation_root / "workspace").rglob("execution.jsonl"))
    assert not event_logs

    tampered, _ = _run_cli(
        simulation_root,
        "--execute",
        "--build-version",
        "sim-app-1",
        SIM_S01_MODE="pass",
        SIM_S02_MODE="pass",
        SIM_TAMPER_HARNESS_ENV="true",
    )
    outcome = _output_json(tampered)
    assert tampered.returncode == 2
    assert outcome["status"] == "ENVIRONMENT_MISMATCH"
    assert outcome["execution_started"] is True and outcome["executed_scenarios"] == 2
    assert outcome["archive_saved"] is False
    assert not list((simulation_root / "workspace").rglob("execution.jsonl"))

    tampered, _ = _run_cli(
        simulation_root,
        "--execute",
        "--build-version",
        "sim-app-1",
        SIM_S01_MODE="pass",
        SIM_S02_MODE="pass",
        SIM_TAMPER_SCENARIO_ENV="true",
    )
    outcome = _output_json(tampered)
    assert tampered.returncode == 2
    assert outcome["status"] == "ENVIRONMENT_MISMATCH"
    assert outcome["execution_started"] is True and outcome["archive_saved"] is False
    assert not list((simulation_root / "workspace").rglob("execution.jsonl"))


def test_registered_scope_includes_p0_and_checks_authorization_and_environment():
    simulation_root, _ = _seed_simulation()
    preview, _ = _run_registered_cli(simulation_root, "--case-id", "TC-S02")
    preview_plan = _output_json(preview)
    assert preview.returncode == 0
    assert preview_plan["requested_case_ids"] == ["TC-S02"]
    assert preview_plan["planned_case_ids"] == ["TC-S02", "TC-S01"]
    assert preview_plan["auto_added_p0_case_ids"] == ["TC-S01"]
    assert preview_plan["authorization_required"] is False

    denied, _ = _run_registered_cli(
        simulation_root,
        "--case-id",
        "TC-S02",
        "--execute",
        AUTO_TEST_AUTHORIZED="",
        AUTHORIZED_BY="",
        AUTHORIZED_AT="",
    )
    denied_objects = _output_json_objects(denied.stdout)
    assert denied.returncode == 2
    assert denied_objects[0]["auto_added_p0_case_ids"] == ["TC-S01"]
    assert denied_objects[-1]["status"] == "AUTHORIZATION_REQUIRED"
    assert denied_objects[-1]["planned_case_ids"] == ["TC-S02", "TC-S01"]
    assert denied_objects[-1]["actual_execution_case_ids"] == []
    assert not (simulation_root / ".runtime" / "reports" / "config-observation.jsonl").exists()

    unscoped, _ = _run_registered_cli(
        simulation_root, "--case-id", "TC-S02", "--execute", AUTO_TEST_AUTHORIZED_CASE_IDS=""
    )
    assert unscoped.returncode == 2
    assert _output_json_objects(unscoped.stdout)[-1]["status"] == "AUTHORIZATION_REQUIRED"
    assert not (simulation_root / ".runtime" / "reports" / "config-observation.jsonl").exists()

    conflict, _ = _run_registered_cli(
        simulation_root,
        "--case-id",
        "TC-S01",
        "--execute",
        SIM_FORCE_PYTEST_ENV="uat",
        SIM_S01_MODE="pass",
    )
    assert conflict.returncode == 2, conflict.stdout + conflict.stderr
    conflict_scope = next((simulation_root / ".runtime/reports/registered").glob("*/execution-scope.json"))
    conflict_document = json.loads(conflict_scope.read_text(encoding="utf-8"))
    assert conflict_document["executed_case_ids"] == []
    assert conflict_document["environment_errors"]["TC-S01"]["status"] == "ENVIRONMENT_MISMATCH"
    assert not (simulation_root / ".runtime" / "reports" / "config-observation.jsonl").exists()

    origins = {}
    for environment in ("test", "uat"):
        run, _ = _run_registered_cli(
            simulation_root,
            "--env",
            environment,
            "--case-id",
            "TC-S02",
            "--execute",
            SIM_S01_MODE="pass",
            SIM_S02_MODE="pass",
        )
        assert run.returncode == 0, run.stdout + run.stderr
        plan = _output_json_objects(run.stdout)[0]
        scopes = sorted(
            (simulation_root / ".runtime" / "reports" / "registered").glob("*/execution-scope.json"),
            key=lambda path: path.stat().st_mtime,
        )
        scope = json.loads(scopes[-1].read_text(encoding="utf-8"))
        assert plan["auto_added_p0_case_ids"] == ["TC-S01"]
        assert scope["environment"] == environment
        assert scope["planned_case_ids"] == ["TC-S02", "TC-S01"]
        assert scope["auto_added_p0_case_ids"] == ["TC-S01"]
        assert scope["authorized_auto_added_p0_case_ids"] == ["TC-S01"]
        assert scope["executed_case_ids"] == ["TC-S02", "TC-S01"]
        observations = [
            json.loads(line)
            for line in (simulation_root / ".runtime" / "reports" / "config-observation.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
            if line.strip()
        ]
        selected_observations = [row for row in observations if row["run_id"].startswith(scope["run_id"] + "-")]
        assert len(selected_observations) == 2
        assert all(
            row["pytest_environment"] == row["process_environment"] == row["config_environment"] == environment
            for row in selected_observations
        )
        origins[environment] = {row["config_origin"] for row in selected_observations}
    assert origins["test"].isdisjoint(origins["uat"])


def test_requirement_id_conflicts_with_registered_case_id_are_rejected():
    simulation_root, _ = _seed_simulation()
    completed, _ = _run_registered_cli(
        simulation_root,
        "--requirement-id",
        "123456",
        "--case-id",
        "TC-S01",
        "--execute",
    )
    assert completed.returncode == 2
    assert "--case-id cannot be combined with --requirement-id" in completed.stderr
    assert not (simulation_root / ".runtime" / "reports" / "config-observation.jsonl").exists()
    observation_path = simulation_root / ".runtime" / "reports" / "config-observation.jsonl"
    assert not observation_path.exists()


def test_erp_version_and_script_identity_are_independent_for_coverage_and_retest():
    simulation_root, _ = _seed_simulation()
    unknown, _ = _run_cli(
        simulation_root,
        "--execute",
        SIM_S01_MODE="pass",
        SIM_S02_MODE="pass",
        TEST_ERP_BUILD_VERSION="",
        TEST_BUILD_VERSION="legacy-ambiguous-build",
        GITHUB_SHA="sim-automation-git",
    )
    unknown_result = _output_json(unknown)
    assert unknown_result["erp_build_version"] is None
    assert unknown_result["automation_git_version"] == "sim-automation-git"
    for field in ("script_digest", "plan_fingerprint", "execution_scope_digest"):
        assert len(unknown_result[field]) == 64
    master = simulation_root / ".runtime" / "reports" / "runs" / unknown_result["run_id"] / "master"
    for name in ("execution-context.json", "execution-plan.json", "execution-summary.json"):
        document = json.loads((master / name).read_text(encoding="utf-8"))
        assert document["erp_build_version"] is None
        assert document["automation_git_version"] == "sim-automation-git"

    run, _ = _run_cli(
        simulation_root, "--execute", "--build-version", "sim-app-1", SIM_S01_MODE="pass", SIM_S02_MODE="pass"
    )
    assert run.returncode == 0, run.stdout + run.stderr
    same, _ = _run_cli(simulation_root, "--coverage", "--build-version", "sim-app-1")
    assert _output_json(same)["coverage"]["actual_verification_completion_rate"]["rate"] == 1
    changed, _ = _run_cli(simulation_root, "--coverage", "--build-version", "sim-app-2")
    metric = _output_json(changed)["coverage"]["actual_verification_completion_rate"]
    assert metric["status"] == "NOT_COMPUTABLE"
    assert any("erp_build_version_mismatch" in gap for gap in metric["gaps"])
    preview, _ = _run_cli(simulation_root, "--retest", "incomplete", "--build-version", "sim-app-2")
    assert [row["scenario_id"] for row in _output_json(preview)["selected_scenarios"]] == ["S01", "S02"]

    script = simulation_root / "modules/auto_test/tests/test_requirement_simulation.py"
    with script.open("a", encoding="utf-8") as stream:
        stream.write("\n# simulated script revision\n")
    registry = CaseRegistry(simulation_root / "data/private/case_registry.sqlite3")
    with registry._connect() as db:
        for case_id, node in (("TC-S01", "test_s01"), ("TC-S02", "test_s02")):
            digest = registry.script_digest(
                f"modules/auto_test/tests/test_requirement_simulation.py::{node}", root=simulation_root
            )
            db.execute("UPDATE script_snapshots SET digest=? WHERE case_id=?", (digest, case_id))
    changed, _ = _run_cli(simulation_root, "--coverage", "--build-version", "sim-app-1")
    metric = _output_json(changed)["coverage"]["actual_verification_completion_rate"]
    assert metric["status"] == "NOT_COMPUTABLE"
    assert any("script_digest_mismatch" in gap for gap in metric["gaps"])
    preview, _ = _run_cli(simulation_root, "--retest", "incomplete", "--build-version", "sim-app-1")
    assert [row["scenario_id"] for row in _output_json(preview)["selected_scenarios"]] == ["S01", "S02"]
    retest, _ = _run_cli(
        simulation_root,
        "--retest",
        "incomplete",
        "--execute",
        "--build-version",
        "sim-app-1",
        SIM_S01_MODE="pass",
        SIM_S02_MODE="pass",
    )
    result = _output_json(retest)
    assert retest.returncode == 0, retest.stdout + retest.stderr
    assert result["actual_verification_completion_rate"]["rate"] == 1
    assert result["quality_gate"]["can_deliver"] is True


def test_changed_checkpoints_and_rules_invalidate_pass_and_select_supplemental_tests():
    from copy import deepcopy

    from tools.plan_to_html import parse_plan
    from tools.run_regression import _build_requirement_view, _verification_coverage_metrics

    simulation_root, plan = _seed_simulation()
    run, _ = _run_cli(
        simulation_root, "--execute", "--build-version", "sim-app-1", SIM_S01_MODE="pass", SIM_S02_MODE="pass"
    )
    assert run.returncode == 0, run.stdout + run.stderr
    plan = Path(_run_dossier(simulation_root)["最新计划"])
    parsed = parse_plan(plan.read_text(encoding="utf-8"))["scenes"]
    view = _build_requirement_view(
        REQUIREMENT_ID, coverage=False, simulation_root=simulation_root, build_version="sim-app-1"
    )
    for scene, mapped in zip(parsed, view["scenarios"], strict=True):
        scene["requirement_id"] = REQUIREMENT_ID
        scene["script_mappings"] = mapped["script_mappings"]
    missing = deepcopy(_run_dossier(simulation_root))
    missing["测试档案"]["累计"]["test"]["场景"]["S01"]["依据"] = ["requirement_990610_missing.json"]
    metric, *_ = _verification_coverage_metrics(
        archive=missing,
        scenarios=parsed,
        environment="test",
        project_root=simulation_root,
        current_build_version="sim-app-1",
    )
    assert metric["status"] == "NOT_COMPUTABLE"
    assert any("S01" in gap and "unavailable" in gap for gap in metric["gaps"])
    text = plan.read_text(encoding="utf-8")
    text = text.replace("| 检查点 | C01 |", "| 检查点 | C01,C03 |", 1)
    text = text.replace("| 检查点 | C02 |", "| 检查点 | C02 |\n| 规则编号 | RULE-CHANGED |", 1)
    plan.write_text(text, encoding="utf-8")
    coverage, _ = _run_cli(simulation_root, "--coverage", "--build-version", "sim-app-1")
    metric = _output_json(coverage)["coverage"]["actual_verification_completion_rate"]
    assert metric["rate"] == 0
    assert all(any(sid in gap and "需复测" in gap for gap in metric["gaps"]) for sid in ("S01", "S02"))
    preview, _ = _run_cli(simulation_root, "--retest", "incomplete", "--build-version", "sim-app-1")
    assert [row["scenario_id"] for row in _output_json(preview)["selected_scenarios"]] == ["S01", "S02"]


def _run_dossier(simulation_root: Path) -> dict:
    from tools.plan_to_html import dossier

    return dossier(simulation_root / "workspace", REQUIREMENT_ID, personal=False)


def _confirm_simulated_defect_closure(
    simulation_root: Path, evidence_file: str, defect_id: str = "SIM-BUG-001"
) -> dict:
    from tools.plan_to_html import dossier
    from tools.requirement_space import lines, records

    folder = Path(_run_dossier(simulation_root)["需求目录"])
    latest = lines(records(folder) / "execution.jsonl")[-1]["批次"]["时间"]
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    deadline = time.monotonic() + 3
    while now <= latest and time.monotonic() < deadline:
        time.sleep(0.05)
        now = time.strftime("%Y-%m-%d %H:%M:%S")
    assert now > latest
    batch = {
        "\u9700\u6c42": REQUIREMENT_ID,
        "\u73af\u5883": "test",
        "\u65f6\u95f4": now,
        "\u8f6e\u6b21": "local-simulation-user-confirmed-defect-closure",
        "\u6784\u5efa\u7248\u672c": "sim-app-2",
        "\u660e\u7ec6": [
            {
                "\u573a\u666f": "S01",
                "\u65b9\u5f0f": "\u7528\u6237\u786e\u8ba4",
                "\u6458\u8981": "Isolated simulation fixture confirms the existing simulated defect closure after review.",
                "\u4f9d\u636e": [Path(evidence_file).name],
                "\u7f3a\u9677": defect_id,
                "\u7ed3\u679c": "\u901a\u8fc7",
                "\u7f3a\u9677\u767b\u8bb0\u72b6\u6001": "\u5df2\u5173\u8054",
                "\u7f3a\u9677\u5173\u95ed": "\u662f",
                "\u6765\u6e90": "isolated local simulation fixture",
                "\u65e5\u671f": time.strftime("%Y-%m-%d"),
                "\u8303\u56f4": "simulation S01 only",
            }
        ],
    }
    return dossier(simulation_root / "workspace", REQUIREMENT_ID, batch=batch, personal=False)


def _replay_latest_batch(simulation_root: Path) -> dict:
    from tools.plan_to_html import dossier
    from tools.requirement_space import records, lines

    root = simulation_root / "workspace"
    folder = Path(_run_dossier(simulation_root)["需求目录"])
    events = lines(records(folder) / "execution.jsonl")
    latest = events[-1]["批次"]
    before = len(events)
    archive = dossier(root, REQUIREMENT_ID, batch=latest, personal=False)
    after = lines(records(folder) / "execution.jsonl")
    assert len(after) == before
    return archive
