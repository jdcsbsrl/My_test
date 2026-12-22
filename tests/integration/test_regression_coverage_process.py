"""Coverage preview verifies registered nodes with real local collect-only processes."""

from __future__ import annotations

import json
import hashlib
import os
import socket
import sys
import subprocess
import threading
import time
import uuid
from pathlib import Path

import pytest

from tools import plan_to_html, test_portfolio
from tools import run_regression as cli

ROOT = Path(__file__).resolve().parents[2]


def _run_collect_process(tmp_path: Path, source: str, extra_env: dict[str, str] | None = None):
    run_id = f"cr3-collect-{uuid.uuid4().hex[:12]}"
    case_dir = tmp_path / run_id
    case_dir.mkdir(parents=True)
    test_file = case_dir / "test_collection_side_effect.py"
    test_file.write_text(source, encoding="utf-8")
    env = os.environ.copy()
    env.update(
        {
            "AUTO_TEST_COLLECT_ONLY": "true",
            "AUTO_TEST_AUTHORIZED": "true",
            "TEST_ENV": "test",
            "TEST_RUN_ID": run_id,
            "PYTEST_ADDOPTS": "",
            "PYTHONPATH": str(ROOT),
            "PYTHONIOENCODING": "utf-8",
        }
    )
    if extra_env:
        env.update(extra_env)
    basetemp = ROOT / ".runtime" / "pytest-integration-tmp" / run_id
    basetemp.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            str(test_file),
            "--basetemp",
            str(basetemp),
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=45,
        check=False,
    )
    return result


def _seed_requirement_view(monkeypatch, project: Path, scenes: list[dict], archive: dict) -> None:
    plan_file = project / "workspace/20261215/需求123_样例_测试计划.md"
    plan_file.parent.mkdir(parents=True, exist_ok=True)
    plan_file.write_text("synthetic local plan", encoding="utf-8")
    monkeypatch.setattr(cli, "PROJECT_ROOT", project)
    monkeypatch.setattr(
        plan_to_html,
        "dossier",
        lambda root, number, *, personal=False: {
            "最新计划": str(plan_file),
            "测试档案": archive,
            "新增或变更报告": [],
            "原报告缺失": [],
        },
    )
    monkeypatch.setattr(
        plan_to_html,
        "parse_plan",
        lambda text: {"revision": "r1", "scenes": scenes},
    )
    monkeypatch.setattr(test_portfolio, "registry_index", lambda path: {"123": {}})


def test_coverage_preview_distinguishes_definition_registration_collection_and_execution(tmp_path: Path, monkeypatch):
    project = tmp_path
    tests_root = project / "modules/auto_test/tests"
    tests_root.mkdir(parents=True)
    script = tests_root / "test_registered.py"
    script.write_text(
        """import pytest

@pytest.mark.requirement("123")
@pytest.mark.scenario_id("123:S01")
@pytest.mark.checkpoint("C01")
def test_s01(): pass

@pytest.mark.requirement("123")
@pytest.mark.scenario_id("123:S02")
@pytest.mark.checkpoint("C02")
def test_s02(): pass
""",
        encoding="utf-8",
    )
    plan_file = project / "workspace/20261215/需求123_样例_测试计划.md"
    plan_file.parent.mkdir(parents=True)
    plan_file.write_text("synthetic local plan", encoding="utf-8")
    scenes = [
        {"id": "S01", "title": "collectable", "fields": {"关联用例": "TC-1", "检查点": "C01"}},
        {"id": "S02", "title": "invalid checkpoint token", "fields": {"关联用例": "TC-2", "检查点": "C02,?"}},
        {"id": "S03", "title": "missing script", "fields": {"关联用例": "TC-3", "检查点": "C03"}},
        {"id": "S04", "title": "empty scenario", "fields": {"关联用例": "", "检查点": ""}},
    ]
    monkeypatch.setattr(cli, "PROJECT_ROOT", project)
    monkeypatch.setattr(
        plan_to_html,
        "dossier",
        lambda root, number, *, personal: {"最新计划": str(plan_file), "测试档案": {}},
    )
    monkeypatch.setattr(plan_to_html, "parse_plan", lambda text: {"scenes": scenes})
    monkeypatch.setattr(
        test_portfolio,
        "registry_index",
        lambda path: {
            "123": {
                "TC-1": {
                    "version": 1,
                    "script": "modules/auto_test/tests/test_registered.py::test_s01",
                    "script_digest": hashlib.sha256(script.read_bytes()).hexdigest(),
                },
                "TC-2": {
                    "version": 1,
                    "script": "modules/auto_test/tests/test_registered.py::test_s02",
                    "script_digest": hashlib.sha256(script.read_bytes()).hexdigest(),
                },
                "TC-3": {"version": 1, "script": "modules/auto_test/tests/test_missing.py::test_s03"},
            }
        },
    )

    view = cli._build_requirement_view("123", coverage=True)

    coverage = view["coverage"]
    by_id = {row["scenario_id"]: row for row in view["scenarios"]}
    assert coverage["checkpoint_definition_rate"]["completed_scenarios"] == 2
    assert coverage["script_registration_rate"]["completed_scenarios"] == 2
    assert coverage["script_executability_rate"]["completed_scenarios"] == 2, {
        key: row["script_mappings"] for key, row in by_id.items()
    }
    assert coverage["automation_coverage_rate"]["completed_scenarios"] == 1
    assert coverage["actual_verification_completion_rate"]["status"] == "NOT_COMPUTABLE"
    assert coverage["actual_verification_completion_rate"]["rate"] is None
    assert coverage["checkpoint_mapping_complete"] is False
    assert by_id["S01"]["script_mappings"][0]["collection_status"] == "COLLECTED"
    assert by_id["S02"]["invalid_checkpoint_ids"] == ["?"]
    assert by_id["S02"]["script_mappings"][0]["collection_verified"] is True
    assert by_id["S03"]["script_mappings"][0]["mapping_status"] == "SCRIPT_FILE_MISSING"
    assert by_id["S04"]["script_mappings"] == []


def test_coverage_preview_does_not_grant_authorization_or_call_local_business_observer(tmp_path: Path, monkeypatch):
    project = tmp_path
    tests_root = project / "modules/auto_test/tests"
    tests_root.mkdir(parents=True)
    script = tests_root / "test_registered.py"
    observer_file = tmp_path / "authorization-observer.txt"
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    listener.settimeout(0.1)
    port = listener.getsockname()[1]
    accepted = threading.Event()
    stop_observer = threading.Event()

    def observe_local_business_call():
        deadline = time.monotonic() + 2
        while not stop_observer.is_set() and time.monotonic() < deadline:
            try:
                connection, _ = listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            accepted.set()
            connection.close()
            return

    observer = threading.Thread(target=observe_local_business_call, daemon=True)
    observer.start()
    script.write_text(
        f"""import os
from pathlib import Path
import socket

Path({str(observer_file)!r}).write_text(os.environ.get("AUTO_TEST_AUTHORIZED", "<unset>"))
if os.environ.get("AUTO_TEST_AUTHORIZED") == "true":
    socket.create_connection(("127.0.0.1", {port}), timeout=1).close()

import pytest
@pytest.mark.requirement("123")
@pytest.mark.scenario_id("123:S01")
@pytest.mark.checkpoint("C01")
def test_s01(): pass
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("AUTO_TEST_AUTHORIZED", "true")
    monkeypatch.setattr(cli, "PROJECT_ROOT", project)
    mapping = {
        "mapping_status": "REGISTERED_NODE_REFERENCE",
        "script_id": "modules/auto_test/tests/test_registered.py::test_s01",
    }

    try:
        result = cli._verify_registered_node(mapping, "123:S01", ["C01"], project)
    finally:
        stop_observer.set()
        observer.join(timeout=2.5)
        listener.close()

    assert result["node_collectable"] is True
    assert result["stable_identity_match"] is True
    assert observer_file.read_text(encoding="utf-8") == "<unset>"
    assert not accepted.is_set(), "coverage collection reached the local business API observer"
    (tmp_path / "coverage-auth-isolation-evidence.json").write_text(
        json.dumps(
            {
                "collection_run_id": result["collection_run_id"],
                "authorization_seen_by_module": observer_file.read_text(encoding="utf-8"),
                "local_business_observer_accepted": accepted.is_set(),
                "node_collectable": result["node_collectable"],
                "stable_identity_match": result["stable_identity_match"],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def test_coverage_preview_separates_environment_scope_and_evidence_complete_rates(tmp_path: Path, monkeypatch, capsys):
    scenes = [
        {
            "id": scene_id,
            "title": scene_id,
            "signature": f"signature-{scene_id}",
            "fields": {"检查点": checkpoints, "关联用例": f"TC-{scene_id}"},
        }
        for scene_id, checkpoints in (("S01", "C01"), ("S02", "C01,C02"), ("S03", "C01,C02"))
    ]
    project = tmp_path
    script = project / "modules/auto_test/tests/test_registered.py"
    script.parent.mkdir(parents=True)
    script.write_text("def test_example(): pass\n", encoding="utf-8")
    script_digest = hashlib.sha256(script.read_bytes()).hexdigest()
    reports = project / ".runtime/reports"
    reports.mkdir(parents=True)

    def attempt_evidence(scene_id: str, checkpoint_ids: list[tuple[str, str]], run_id: str) -> dict:
        attempt_dir = reports / "runs" / run_id / "master"
        attempt_dir.mkdir(parents=True)
        event_id = f"event-{scene_id}"
        (attempt_dir / "test-attempts.jsonl").write_text(
            json.dumps(
                {
                    "event_id": event_id,
                    "run_id": run_id,
                    "scenario_id": f"123:{scene_id}",
                    "scenario_attempt_id": f"attempt-{scene_id}",
                    "phase": "call",
                    "outcome": "failed" if any(status == "FAIL" for _, status in checkpoint_ids) else "passed",
                }
            )
            + "\n",
            encoding="utf-8",
        )
        return {
            "scenario_signature": f"signature-{scene_id}",
            "build_version": "sim-app-1",
            "environment": "test",
            "run_id": run_id,
            "attempt_id": f"attempt-{scene_id}",
            "checkpoints": [
                {
                    "checkpoint_id": checkpoint_id,
                    "status": status,
                    "required": True,
                    "evidence": f"local:{checkpoint_id}",
                    "reason": "confirmed mismatch" if status == "FAIL" else None,
                    "attempt_event_id": event_id,
                    "attempt_evidence": f"runs/{run_id}/master/test-attempts.jsonl#{event_id}",
                }
                for checkpoint_id, status in checkpoint_ids
            ],
        }

    report = {
        "需求": "123",
        "结果": {
            "S01": {"状态": "通过", "检查点证据": attempt_evidence("S01", [("C01", "PASS")], "run-s01")},
            "S02": {
                "状态": "缺陷",
                "检查点证据": attempt_evidence("S02", [("C01", "FAIL"), ("C02", "PASS")], "run-s02"),
            },
            "S03": {
                "状态": "验证不完整",
                "检查点证据": attempt_evidence("S03", [("C01", "FAIL"), ("C02", "PARTIAL")], "run-s03"),
            },
        },
    }
    for sid, row in report["结果"].items():
        row.update(case_id=f"TC-{sid}", case_version=1, script_digest=script_digest)
    (reports / "requirement_123_results.json").write_text(json.dumps(report), encoding="utf-8")
    evidence_ref = "requirement_123_results.json"
    archive = {
        "累计": {
            "test": {
                "范围": 3,
                "通过": 1,
                "已通过": ["S01"],
                "待核": ["S02", "S03"],
                "场景": {
                    "S01": {"结果": "通过", "依据": [evidence_ref]},
                    "S02": {"结果": "失败", "依据": [evidence_ref]},
                    "S03": {"结果": "部分验证", "依据": [evidence_ref]},
                },
            },
            "uat": {
                "范围": 1,
                "通过": 0,
                "已通过": [],
                "待核": ["S01"],
                "场景": {},
            },
        }
    }
    _seed_requirement_view(monkeypatch, project, scenes, archive)
    monkeypatch.setattr(
        test_portfolio,
        "registry_index",
        lambda path: {
            "123": {
                f"TC-{sid}": {
                    "version": 1,
                    "script": "modules/auto_test/tests/test_registered.py::test_example",
                    "script_digest": script_digest,
                }
                for sid in ("S01", "S02", "S03")
            }
        },
    )
    monkeypatch.setattr(
        cli,
        "_verify_registered_node",
        lambda mapping, scenario_id, checkpoint_ids, project_root, environment="test", simulation_root=None: {
            "node_collectable": True,
            "stable_identity_match": True,
            "checkpoint_mapping_complete": bool(checkpoint_ids),
            "collection_verified": True,
            "collection_status": "COLLECTED",
        },
    )

    results = {}
    for environment in ("test", "uat"):
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "run_regression.py",
                "--env",
                environment,
                "--requirement-id",
                "123",
                "--coverage",
                "--build-version",
                "sim-app-1",
            ],
        )
        assert cli.main() == 0
        results[environment] = json.loads(capsys.readouterr().out)

    test_view = results["test"]
    uat_view = results["uat"]
    observed_rates = {
        environment: (
            view["coverage"]["actual_verification_completion_rate"]["completed_scenarios"],
            view["coverage"]["actual_verification_completion_rate"]["planned_scenarios"],
            view["coverage"]["actual_verification_completion_rate"]["rate"],
        )
        for environment, view in results.items()
    }
    assert observed_rates == {"test": (2, 3, 0.6667), "uat": (0, 1, 0.0)}, observed_rates
    assert test_view["environment"] == "test"
    assert uat_view["environment"] == "uat"
    assert test_view["coverage"]["actual_verification_completion_rate"]["completed_scenarios"] == 2
    assert test_view["coverage"]["actual_verification_completion_rate"]["planned_scenarios"] == 3
    assert test_view["coverage"]["requirement_pass_rate"]["completed_scenarios"] == 1
    assert uat_view["coverage"]["actual_verification_completion_rate"]["completed_scenarios"] == 0
    assert uat_view["coverage"]["actual_verification_completion_rate"]["planned_scenarios"] == 1
    assert uat_view["coverage"]["requirement_pass_rate"]["completed_scenarios"] == 0
    by_id = {row["scenario_id"]: row for row in uat_view["scenarios"]}
    assert by_id["S01"]["in_environment_scope"] is True
    assert by_id["S02"]["in_environment_scope"] is False
    assert by_id["S03"]["in_environment_scope"] is False
    (tmp_path / "coverage-preview-evidence.json").write_text(
        json.dumps(
            {
                "results": results,
                "source_test": "test_coverage_preview_separates_environment_scope_and_evidence_complete_rates",
                "formal_business_acceptance": False,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def test_old_archive_without_checkpoint_or_version_evidence_is_not_measured(tmp_path: Path, monkeypatch, capsys):
    scenes = [{"id": "S01", "title": "legacy", "signature": "signature-S01", "fields": {"检查点": "C01"}}]
    archive = {
        "累计": {
            "test": {
                "范围": 1,
                "通过": 1,
                "已通过": ["S01"],
                "待核": [],
                "场景": {"S01": {"结果": "通过", "依据": ["legacy-report.json"]}},
            },
            "uat": {"范围": 1, "通过": 0, "已通过": [], "待核": ["S01"], "场景": {}},
        }
    }
    project = tmp_path
    reports = project / ".runtime/reports"
    reports.mkdir(parents=True)
    (reports / "legacy-report.json").write_text(json.dumps({"结果": {"S01": {"状态": "通过"}}}), encoding="utf-8")
    _seed_requirement_view(monkeypatch, project, scenes, archive)
    monkeypatch.setattr(cli, "_verify_registered_node", lambda *args, **kwargs: {})
    monkeypatch.setattr(
        sys,
        "argv",
        ["run_regression.py", "--env", "test", "--requirement-id", "123", "--coverage"],
    )

    assert cli.main() == 0
    coverage = json.loads(capsys.readouterr().out)["coverage"]
    metric = coverage["actual_verification_completion_rate"]
    assert metric["status"] == "NOT_COMPUTABLE"
    assert metric["rate"] is None
    assert "checkpoint" in " ".join(metric["gaps"]).lower()


def test_collect_only_blocks_network_calls_during_module_import(tmp_path: Path):
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    listener.settimeout(0.2)
    port = listener.getsockname()[1]
    source = f"""import socket
socket.create_connection(("127.0.0.1", {port}), timeout=1).close()

import pytest
@pytest.mark.requirement("123")
@pytest.mark.scenario_id("123:S01")
@pytest.mark.checkpoint("C01")
def test_import_has_no_network_side_effect(): pass
"""

    try:
        result = _run_collect_process(tmp_path, source)
        assert result.returncode != 0, result.stdout + result.stderr
        assert "network access is disabled during local pytest collection" in result.stdout + result.stderr
        with pytest.raises(TimeoutError):
            listener.accept()
    finally:
        listener.close()


def test_local_simulation_blocks_network_and_routes_reports_to_its_root(tmp_path: Path):
    run_id = f"phase1b-simulation-network-{uuid.uuid4().hex[:12]}"
    simulation_root = ROOT / ".runtime" / "simulations" / run_id
    source = """import pytest, socket
@pytest.mark.requirement("123")
@pytest.mark.scenario_id("123:S01")
@pytest.mark.checkpoint("C01")
def test_local_simulation_cannot_reach_network(execution_checkpoints):
    socket.create_connection(("127.0.0.1", 9), timeout=0.1)
"""
    case_dir = tmp_path / run_id
    case_dir.mkdir(parents=True)
    test_file = case_dir / "test_simulation_network_guard.py"
    test_file.write_text(source, encoding="utf-8")
    env = os.environ.copy()
    env.update(
        {
            "AUTO_TEST_AUTHORIZED": "true",
            "AUTO_TEST_SIMULATION": "true",
            "TEST_ERP_SIMULATION_ROOT": str(simulation_root),
            "TEST_ENV": "test",
            "TEST_RUN_ID": run_id,
            "PYTEST_ADDOPTS": "",
            "PYTHONPATH": str(ROOT),
            "PYTHONIOENCODING": "utf-8",
        }
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-c",
            str(ROOT / "pytest.ini"),
            "--rootdir",
            str(case_dir),
            str(test_file),
            "-q",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=45,
        check=False,
    )

    assert result.returncode == 1
    assert "network access is disabled during local requirement simulation" in result.stdout + result.stderr
    sim_summary = simulation_root / ".runtime/reports/runs" / run_id / "master" / "execution-summary.json"
    normal_summary = ROOT / ".runtime/reports/runs" / run_id / "master" / "execution-summary.json"
    assert sim_summary.is_file()
    assert not normal_summary.exists()


def test_node_collection_and_checkpoint_mapping_are_reported_separately(tmp_path: Path, monkeypatch):
    project = tmp_path
    tests_root = project / "modules/auto_test/tests"
    tests_root.mkdir(parents=True)
    script = tests_root / "test_registered.py"
    script.write_text(
        """import pytest
@pytest.mark.requirement("123")
@pytest.mark.scenario_id("123:S05")
@pytest.mark.checkpoint("C02")
def test_s05(): pass
""",
        encoding="utf-8",
    )
    plan_file = project / "workspace/20261215/需求123_样例_测试计划.md"
    plan_file.parent.mkdir(parents=True)
    plan_file.write_text("synthetic local plan", encoding="utf-8")
    monkeypatch.setattr(cli, "PROJECT_ROOT", project)
    monkeypatch.setattr(
        plan_to_html,
        "dossier",
        lambda root, number, *, personal=False: {"最新计划": str(plan_file), "测试档案": {}},
    )
    monkeypatch.setattr(
        plan_to_html,
        "parse_plan",
        lambda text: {
            "revision": "r1",
            "scenes": [
                {
                    "id": "S05",
                    "title": "node collects but C03 is unmapped",
                    "fields": {"关联用例": "TC-5", "检查点": "C03"},
                }
            ],
        },
    )
    monkeypatch.setattr(
        test_portfolio,
        "registry_index",
        lambda path: {
            "123": {
                "TC-5": {
                    "version": 1,
                    "script": "modules/auto_test/tests/test_registered.py::test_s05",
                    "script_digest": hashlib.sha256(script.read_bytes()).hexdigest(),
                }
            }
        },
    )

    view = cli._build_requirement_view("123", coverage=True, environment="test")

    scene = view["scenarios"][0]
    mapping = scene["script_mappings"][0]
    assert mapping["collection_status"] == "COLLECTED"
    assert mapping["node_collectable"] is True
    assert mapping["stable_identity_match"] is True
    assert mapping["checkpoint_mapping_complete"] is False
    assert mapping["missing_checkpoint_ids"] == ["C03"]
    assert scene["script_executable"] is True
    assert scene["checkpoint_mapping_complete"] is False
    assert scene["automated_coverage_complete"] is False
    (tmp_path / "coverage-node-checkpoint-evidence.json").write_text(
        json.dumps(
            {
                "scenario_id": scene["scenario_id"],
                "collection_run_id": mapping["collection_run_id"],
                "node_collectable": mapping["node_collectable"],
                "stable_identity_match": mapping["stable_identity_match"],
                "expected_checkpoint_ids": scene["checkpoint_ids"],
                "collected_checkpoint_ids": mapping["collected_checkpoint_ids"],
                "missing_checkpoint_ids": mapping["missing_checkpoint_ids"],
                "script_executable": scene["script_executable"],
                "checkpoint_mapping_complete": scene["checkpoint_mapping_complete"],
                "automated_coverage_complete": scene["automated_coverage_complete"],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
