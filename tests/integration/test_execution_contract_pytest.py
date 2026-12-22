"""End-to-end contracts for the pytest execution harness using local fixtures."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _run_pytest(
    tmp_path: Path,
    source: str,
    *arguments: str,
    conftest: str | None = None,
    extra_env: dict[str, str] | None = None,
):
    run_id = f"cr-review-{uuid.uuid4().hex[:12]}"
    case_dir = tmp_path / run_id
    case_dir.mkdir(parents=True)
    test_file = case_dir / "test_contract_case.py"
    test_file.write_text(textwrap.dedent(source), encoding="utf-8")
    if conftest:
        (case_dir / "conftest.py").write_text(textwrap.dedent(conftest), encoding="utf-8")

    env = os.environ.copy()
    env.update(
        {
            "AUTO_TEST_AUTHORIZED": "true",
            "TEST_ENV": "test",
            "TEST_RUN_ID": run_id,
            "PYTEST_ADDOPTS": "",
            "PYTHONIOENCODING": "utf-8",
            "NO_COLOR": "1",
        }
    )
    if extra_env:
        env.update(extra_env)
    child_basetemp = ROOT / ".runtime" / "pytest-integration-tmp" / run_id
    child_basetemp.parent.mkdir(parents=True, exist_ok=True)
    command = [
        sys.executable,
        "-m",
        "pytest",
        str(test_file),
        "-q",
        "--basetemp",
        str(child_basetemp),
        *arguments,
    ]
    result = subprocess.run(
        command,
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=45,
        check=False,
    )
    return result, ROOT / ".runtime" / "reports" / "runs" / run_id


def _json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _scenario_source(*, tests: int = 1, failing: int | None = None, priority: str = "p1") -> str:
    cases = []
    for number in range(1, tests + 1):
        scenario = f"1004106:S{number:02}"
        assertion = "assert False, 'business mismatch'" if number == failing else "assert True"
        cases.append(f"""@pytest.mark.{priority}
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("{scenario}")
@pytest.mark.checkpoint("C01")
def test_case_{number}(execution_checkpoints):
    execution_checkpoints.record("C01", "PASS", evidence="local-simulation")
    {assertion}
""")
    return "import pytest\n\n" + "\n".join(cases)


_FAIL_WRITER_PLUGIN = """
import os
from pathlib import Path
import pytest

def _inject(target):
    original = Path.open
    def guarded(path, *args, **kwargs):
        if path.name == target:
            raise PermissionError("injected local evidence failure")
        return original(path, *args, **kwargs)
    Path.open = guarded

@pytest.hookimpl(tryfirst=True)
def pytest_collection_finish(session):
    if os.getenv("CR_FAIL_WRITE") == "execution-plan.json":
        _inject("execution-plan.json")

@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    if os.getenv("CR_FAIL_WRITE") in {"test-attempts.jsonl", "scenario-results.jsonl"}:
        _inject(os.getenv("CR_FAIL_WRITE"))

@pytest.hookimpl(tryfirst=True)
def pytest_sessionfinish(session, exitstatus):
    if os.getenv("CR_FAIL_WRITE") == "execution-summary.json":
        _inject("execution-summary.json")
"""


_LOSE_WORKER_PLUGIN = """
import os
import pytest

@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session, exitstatus):
    workerinput = getattr(session.config, "workerinput", {})
    if workerinput.get("workerid") == "gw0":
        os._exit(73)
"""


_LOSE_WORKER_DURING_COLLECTION_PLUGIN = """
import os
import pytest

@pytest.hookimpl(tryfirst=True)
def pytest_collection_finish(session):
    workerinput = getattr(session.config, "workerinput", {})
    if workerinput.get("workerid") == "gw0":
        os._exit(72)
"""


_MISMATCH_WORKER_PLAN_PLUGIN = """
import dataclasses
import pytest

@pytest.hookimpl(trylast=True)
def pytest_collection_finish(session):
    workerinput = getattr(session.config, "workerinput", {})
    if workerinput.get("workerid") != "gw1":
        return
    state = session.config._harness_state
    plan = state["execution_plan"]
    changed = dataclasses.replace(plan.scenarios[0], scenario_id="1004106:S99")
    state["execution_plan"] = dataclasses.replace(plan, scenarios=(changed, *plan.scenarios[1:]))
"""


_DUPLICATE_CONTROLLER_REPORT_PLUGIN = """
import pytest
from fixtures import harness_plugin

@pytest.hookimpl(trylast=True)
def pytest_runtest_logreport(report):
    if getattr(report, "worker_id", None):
        harness_plugin._record_controller_report(report)
"""


_GATE_FAILURE_PLUGIN = """
from modules.trae_test.orchestrator.release_quality_gate import ReleaseQualityGate

def _raise_gate_error(*args, **kwargs):
    raise RuntimeError("injected quality gate failure")

ReleaseQualityGate.evaluate = _raise_gate_error
"""


@pytest.mark.parametrize(
    "source,expected_message",
    [
        (
            """import pytest
@pytest.mark.parametrize("value", [1, 2])
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S01")
def test_duplicate(value):
    assert value > 0
""",
            "scenario_id values must be unique",
        ),
        (
            """import pytest
@pytest.mark.scenario_id("1004106:S01")
def test_missing_requirement():
    assert True
""",
            "scenario_id tests must also declare a requirement marker",
        ),
        (
            """import pytest
@pytest.mark.requirement("1004107")
@pytest.mark.scenario_id("1004106:S01")
def test_mismatched_requirement():
    assert True
""",
            "scenario_id prefix must match requirement_id",
        ),
        (
            """import pytest
@pytest.mark.requirement("REQ-1004106")
@pytest.mark.scenario_id("REQ-1004106:S01")
def test_non_numeric_requirement():
    assert True
""",
            "requirement_id must be a numeric string",
        ),
        (
            """import pytest
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:")
def test_empty_scenario_suffix():
    assert True
""",
            "scenario_id must include a non-empty original scenario number",
        ),
        (
            """import pytest
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S01")
@pytest.mark.scenario_id("1004106:S02")
def test_conflicting_scenario_markers():
    assert True
""",
            "scenario_id marker must be declared exactly once",
        ),
        (
            """import pytest
@pytest.mark.requirement("1004106")
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S01")
def test_conflicting_requirement_markers():
    assert True
""",
            "requirement marker must be declared exactly once",
        ),
    ],
    ids=[
        "duplicate-parametrized-id",
        "missing-requirement",
        "mismatched-requirement",
        "non-numeric-requirement",
        "empty-scenario-suffix",
        "duplicate-scenario-markers",
        "duplicate-requirement-markers",
    ],
)
def test_collection_contract_errors_exit_nonzero(tmp_path, source, expected_message):
    result, run_dir = _run_pytest(tmp_path, source)

    output = result.stdout + result.stderr
    assert result.returncode == 2, output
    assert expected_message in output
    assert "passed" not in output
    legacy_summary = _json(run_dir / "master" / "test-summary.json")
    assert legacy_summary["exitstatus"] == 2
    assert legacy_summary["verification_incomplete"] is True
    assert legacy_summary["executed"] == 0


def test_xdist_workers_aggregate_the_global_result(tmp_path):
    source = _scenario_source(tests=2)
    serial_result, serial_dir = _run_pytest(tmp_path, source)
    result, run_dir = _run_pytest(tmp_path, source, "-n", "2")

    assert serial_result.returncode == 0, serial_result.stdout + serial_result.stderr
    assert result.returncode == 0, result.stdout + result.stderr
    summary = _json(run_dir / "master" / "execution-summary.json")
    assert summary["scope"] == "global"
    assert summary["planned_scenarios"] == 2
    assert summary["completed_scenarios"] == 2
    assert summary["not_executed_scenarios"] == []
    assert summary["quality_gate"]["can_deliver"] is True
    serial_summary = _json(serial_dir / "master" / "execution-summary.json")
    assert serial_summary["planned_scenarios"] == summary["planned_scenarios"] == 2
    assert serial_summary["completed_scenarios"] == summary["completed_scenarios"] == 2
    assert serial_summary["attempt_status_counts"] == summary["attempt_status_counts"]
    assert serial_summary["quality_gate"]["status"] == summary["quality_gate"]["status"]
    assert serial_summary["quality_gate"]["can_deliver"] == summary["quality_gate"]["can_deliver"]
    global_results = _jsonl(run_dir / "master" / "scenario-results.jsonl")
    assert len(global_results) == 2
    for row in global_results:
        raw_attempts = _jsonl(run_dir / row["worker_id"] / "test-attempts.jsonl")
        matched = [event for event in raw_attempts if event["event_id"] in row["attempt_events"]]
        assert len(matched) == 1
        assert row["evidence"] == [f"{row['worker_id']}/test-attempts.jsonl#{matched[0]['event_id']}"]
    for worker in ("gw0", "gw1"):
        local = _json(run_dir / worker / "execution-summary.json")
        assert local["scope"] == "worker"
        assert local["global_conclusion"] == "DEFERRED_TO_CONTROLLER"
        assert "quality_gate" not in local
        assert "can_deliver" not in local


def test_xdist_worker_failure_blocks_global_result(tmp_path):
    result, run_dir = _run_pytest(tmp_path, _scenario_source(tests=2, failing=1), "-n", "2")

    assert result.returncode == 1, result.stdout + result.stderr
    summary = _json(run_dir / "master" / "execution-summary.json")
    assert summary["planned_scenarios"] == 2
    assert summary["completed_scenarios"] == 2
    assert summary["attempt_status_counts"]["FAIL"] == 1
    assert summary["attempt_status_counts"]["PASS"] == 1
    assert summary["verification_state"] == "COMPLETE"
    assert summary["quality_gate"]["can_deliver"] is False


def test_lost_worker_is_incomplete_even_after_its_tests_reported(tmp_path):
    result, run_dir = _run_pytest(
        tmp_path,
        _scenario_source(tests=2),
        "-n",
        "2",
        "--max-worker-restart=0",
        conftest=_LOSE_WORKER_PLUGIN,
    )

    assert result.returncode != 0, result.stdout + result.stderr
    summary = _json(run_dir / "master" / "execution-summary.json")
    assert summary["verification_state"] == "INCOMPLETE"
    assert summary["worker_errors"]
    assert summary["quality_gate"]["can_deliver"] is False
    legacy = _json(run_dir / "master" / "test-summary.json")
    assert legacy["verification_incomplete"] is True


def test_lost_worker_without_a_collection_snapshot_is_incomplete(tmp_path):
    result, run_dir = _run_pytest(
        tmp_path,
        _scenario_source(tests=2),
        "-n",
        "2",
        "--max-worker-restart=0",
        conftest=_LOSE_WORKER_DURING_COLLECTION_PLUGIN,
    )

    assert result.returncode != 0, result.stdout + result.stderr
    summary = _json(run_dir / "master" / "execution-summary.json")
    assert summary["worker_errors"]
    assert summary["verification_state"] == "INCOMPLETE"
    assert summary["quality_gate"]["can_deliver"] is False


def test_xdist_rejects_workers_with_different_collected_plans(tmp_path):
    result, run_dir = _run_pytest(
        tmp_path,
        _scenario_source(tests=2),
        "-n",
        "2",
        conftest=_MISMATCH_WORKER_PLAN_PLUGIN,
    )

    assert result.returncode != 0, result.stdout + result.stderr
    summary = _json(run_dir / "master" / "execution-summary.json")
    assert summary["worker_errors"]
    assert summary["verification_state"] == "INCOMPLETE"
    assert summary["quality_gate"]["can_deliver"] is False


def test_duplicate_worker_reports_do_not_duplicate_attempts_or_events(tmp_path):
    result, run_dir = _run_pytest(
        tmp_path,
        _scenario_source(tests=2),
        "-n",
        "2",
        conftest=_DUPLICATE_CONTROLLER_REPORT_PLUGIN,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    summary = _json(run_dir / "master" / "execution-summary.json")
    attempts = _jsonl(run_dir / "master" / "scenario-results.jsonl")
    assert summary["completed_scenarios"] == 2
    assert summary["attempt_records"] == 2
    assert len(attempts) == 2
    event_ids = [event_id for row in attempts for event_id in row["attempt_events"]]
    assert len(event_ids) == len(set(event_ids)) == 2


def test_p0_skip_is_recorded_and_blocks_execution(tmp_path):
    source = """import pytest
@pytest.mark.p0
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S01")
def test_skipped():
    pytest.skip("fixture unavailable")
"""
    result, run_dir = _run_pytest(tmp_path, source)

    assert result.returncode == 2, result.stdout + result.stderr
    row = _jsonl(run_dir / "master" / "scenario-results.jsonl")[0]
    assert row["status"] == "SKIP"
    summary = _json(run_dir / "master" / "execution-summary.json")
    assert summary["attempt_status_counts"]["SKIP"] == 1
    assert summary["quality_gate"]["can_deliver"] is False


def test_xdist_p0_skip_propagates_to_the_controller_exit_code(tmp_path):
    source = """import pytest
@pytest.mark.p0
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S01")
def test_core_skip():
    pytest.skip("fixture unavailable")

@pytest.mark.p1
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S02")
@pytest.mark.checkpoint("C02")
def test_optional_passes(execution_checkpoints):
    execution_checkpoints.record("C02", "PASS", evidence="local-observation")
    assert True
"""
    result, run_dir = _run_pytest(tmp_path, source, "-n", "2")

    assert result.returncode == 2, result.stdout + result.stderr
    summary = _json(run_dir / "master" / "execution-summary.json")
    assert summary["attempt_status_counts"]["SKIP"] == 1
    assert summary["attempt_status_counts"]["PASS"] == 1
    assert summary["verification_state"] == "INCOMPLETE"
    assert summary["quality_gate"]["can_deliver"] is False


def test_optional_all_skipped_stays_incomplete_without_p0_exit_code(tmp_path):
    source = """import pytest
@pytest.mark.p1
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S01")
def test_optional_skip():
    pytest.skip("optional data-dependent check")
"""
    result, run_dir = _run_pytest(tmp_path, source)

    assert result.returncode == 0, result.stdout + result.stderr
    summary = _json(run_dir / "master" / "execution-summary.json")
    assert summary["attempt_status_counts"]["SKIP"] == 1
    assert summary["verification_state"] == "INCOMPLETE"
    assert summary["quality_gate"]["can_deliver"] is False


@pytest.mark.parametrize(
    "marker,expected_status,expected_code",
    [
        ("[TEST DATA ISSUE] only 1200 rows; need at least 2000", "DATA_NOT_READY", "DATA_NOT_READY"),
        ("[SOURCE INCOMPLETE] one page response was unavailable", "PARTIAL", "SOURCE_INCOMPLETE"),
    ],
)
def test_data_shortage_partial_observation_and_pass_are_distinct(tmp_path, marker, expected_status, expected_code):
    source = f"""import pytest
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S01")
def test_incomplete_evidence():
    pytest.fail({marker!r})
"""
    result, run_dir = _run_pytest(tmp_path, source)

    assert result.returncode == 1
    row = _jsonl(run_dir / "master" / "scenario-results.jsonl")[0]
    assert row["status"] == expected_status
    assert row["failure_reason"]["code"] == expected_code
    summary = _json(run_dir / "master" / "execution-summary.json")
    assert summary["quality_gate"]["can_deliver"] is False


def test_retry_records_each_attempt_without_losing_failure(tmp_path):
    source = """import pytest
calls = 0
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S01")
@pytest.mark.checkpoint("C01")
def test_flaky(execution_checkpoints):
    global calls
    calls += 1
    execution_checkpoints.record("C01", "PASS", evidence=f"attempt-{calls}")
    assert calls > 1
"""
    result, run_dir = _run_pytest(tmp_path, source, "--reruns=1")

    assert result.returncode == 2, result.stdout + result.stderr
    results = _jsonl(run_dir / "master" / "scenario-results.jsonl")
    attempts = _jsonl(run_dir / "master" / "test-attempts.jsonl")
    assert [row["status"] for row in results] == ["FAIL", "PASS"]
    assert [row["attempt"] for row in results] == [1, 2]
    assert len(attempts) == 2
    for row in results:
        matches = [event for event in attempts if event["event_id"] in row["attempt_events"]]
        assert len(matches) == 1
        assert matches[0]["scenario_attempt_id"] == row["attempt_id"]
        assert matches[0]["scenario_attempt"] == row["attempt"]
        assert row["evidence"] == [f"master/test-attempts.jsonl#{matches[0]['event_id']}"]
    summary = _json(run_dir / "master" / "execution-summary.json")
    assert summary["quality_gate"]["can_deliver"] is False
    assert summary["retry_initial_failure_scenarios"] == ["1004106:S01"]


def test_teardown_error_does_not_replace_an_original_business_failure(tmp_path):
    source = """import pytest
@pytest.fixture
def cleanup_fixture():
    yield
    raise RuntimeError("cleanup broke")

@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S01")
def test_business_failure_is_preserved(cleanup_fixture):
    assert 2401 == 2402
"""
    result, run_dir = _run_pytest(tmp_path, source)

    assert result.returncode == 1, result.stdout + result.stderr
    row = _jsonl(run_dir / "master" / "scenario-results.jsonl")[0]
    assert row["status"] == "FAIL"
    assert row["failure_reason"]["phase"] == "call"
    assert row["failure_reason"]["code"] == "ASSERTION"
    attempts = _jsonl(run_dir / "master" / "test-attempts.jsonl")
    assert {event["phase"] for event in attempts} == {"call", "teardown"}


def test_business_numbers_are_not_http_statuses_and_explicit_http_is_classified(tmp_path):
    source = """import pytest
from requests import Response

@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S01")
def test_business_total_2401():
    assert 2401 == 2402

@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S02")
def test_business_total_4030():
    assert 4030 == 4031

@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S03")
def test_business_total_1502():
    assert 1502 == 1503

@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S04")
def test_explicit_http_503():
    response = Response()
    response.status_code = 503
    response.url = "https://local.invalid/service"
    response.raise_for_status()

@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S05")
def test_explicit_http_401():
    response = Response()
    response.status_code = 401
    response.url = "https://local.invalid/service"
    response.raise_for_status()
"""
    result, run_dir = _run_pytest(tmp_path, source)

    assert result.returncode == 1
    attempts = _jsonl(run_dir / "master" / "test-attempts.jsonl")
    results = _jsonl(run_dir / "master" / "scenario-results.jsonl")
    for scenario_id in ("1004106:S01", "1004106:S02", "1004106:S03"):
        attempt = next(row for row in attempts if row["scenario_id"] == scenario_id)
        structured = next(row for row in results if row["scenario_id"] == scenario_id)
        assert attempt["failure_category"] == "product_or_test_assertion"
        assert structured["status"] == "FAIL"
        assert structured["failure_reason"]["code"] == "ASSERTION"
    http_result = next(row for row in results if row["scenario_id"] == "1004106:S04")
    assert http_result["status"] == "BLOCKED"
    assert http_result["failure_reason"]["code"] == "ENVIRONMENT"
    auth_result = next(row for row in results if row["scenario_id"] == "1004106:S05")
    assert auth_result["status"] == "BLOCKED"
    assert auth_result["failure_reason"]["code"] == "AUTHENTICATION"
    http_scenarios = {"1004106:S04", "1004106:S05"}
    http_attempts = {row["scenario_id"]: row for row in attempts if row.get("scenario_id") in http_scenarios}
    assert http_attempts["1004106:S04"].get("http_status") == "503"
    assert http_attempts["1004106:S05"].get("http_status") == "401"


@pytest.mark.parametrize(
    "target,expected_exit,summary_exists",
    [
        ("execution-plan.json", 2, True),
        ("test-attempts.jsonl", 2, True),
        ("scenario-results.jsonl", 2, True),
        ("execution-summary.json", 2, False),
    ],
)
def test_plan_and_evidence_write_failures_are_nonzero(tmp_path, monkeypatch, target, expected_exit, summary_exists):
    monkeypatch.setenv("CR_FAIL_WRITE", target)
    result, run_dir = _run_pytest(
        tmp_path,
        _scenario_source(),
        conftest=_FAIL_WRITER_PLUGIN,
    )

    assert result.returncode == expected_exit, result.stdout + result.stderr
    summary_path = run_dir / "master" / "execution-summary.json"
    assert summary_path.exists() is summary_exists
    if summary_path.exists():
        summary = _json(summary_path)
        assert summary["pytest_exitstatus"] == 2
        assert summary["evidence_error"] == "PermissionError"
    else:
        legacy_summary = _json(run_dir / "master" / "test-summary.json")
        assert legacy_summary["exitstatus"] == 2
        assert legacy_summary["verification_incomplete"] is True
    if target == "test-attempts.jsonl":
        row = _jsonl(run_dir / "master" / "scenario-results.jsonl")[0]
        assert row["status"] == "ERROR"
        assert row["failure_reason"]["code"] == "EVIDENCE"
        assert row["attempt_events"] == []


def test_release_gate_exception_is_nonzero_and_legacy_tests_do_not_depend_on_it(tmp_path):
    result, run_dir = _run_pytest(
        tmp_path,
        _scenario_source(),
        conftest=_GATE_FAILURE_PLUGIN,
    )

    assert result.returncode == 2, result.stdout + result.stderr
    summary = _json(run_dir / "master" / "execution-summary.json")
    assert summary["quality_gate_error"] == "RuntimeError"
    assert summary["verification_state"] == "INCOMPLETE"
    assert summary["pytest_exitstatus"] == 2
    assert "quality_gate" not in summary

    legacy_result, legacy_dir = _run_pytest(
        tmp_path,
        "def test_legacy_without_structured_scenario():\n    assert True\n",
        conftest=_GATE_FAILURE_PLUGIN,
        extra_env={"CR_FAIL_WRITE": "execution-summary.json"},
    )
    assert legacy_result.returncode == 0, legacy_result.stdout + legacy_result.stderr
    assert not (legacy_dir / "master" / "execution-summary.json").exists()
    assert _json(legacy_dir / "master" / "test-summary.json")["exitstatus"] == 0


@pytest.mark.parametrize("phase", ["setup", "teardown"])
def test_setup_and_teardown_errors_have_structured_phase_and_attempt_links(tmp_path, phase):
    fixture = (
        "raise RuntimeError('setup broke')" if phase == "setup" else "yield\n    raise RuntimeError('teardown broke')"
    )
    source = f"""import pytest
@pytest.fixture
def failure_fixture():
    {fixture}
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S01")
def test_fixture_failure(failure_fixture):
    assert True
"""
    result, run_dir = _run_pytest(tmp_path, source)

    assert result.returncode == 1, result.stdout + result.stderr
    row = _jsonl(run_dir / "master" / "scenario-results.jsonl")[0]
    assert row["status"] == "ERROR"
    assert row["failure_reason"]["phase"] == phase
    attempts = _jsonl(run_dir / "master" / "test-attempts.jsonl")
    assert row["attempt_events"]
    assert set(row["attempt_events"]).issubset({event["event_id"] for event in attempts})


def test_collect_only_is_explicitly_not_execution_evidence(tmp_path):
    result, run_dir = _run_pytest(tmp_path, _scenario_source(), "--collect-only")

    assert result.returncode == 0, result.stdout + result.stderr
    summary = _json(run_dir / "master" / "execution-summary.json")
    assert summary["verification_state"] == "COLLECT_ONLY"
    assert summary["planned_scenarios"] == 1
    assert summary["completed_scenarios"] == 0
    assert summary["not_executed_scenarios"] == ["1004106:S01"]
    assert summary["quality_gate"]["can_deliver"] is False


def test_interrupted_run_retains_unexecuted_scenarios(tmp_path):
    source = """import pytest
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S01")
def test_interrupt():
    pytest.exit("interrupted local run", returncode=2)

@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S02")
def test_not_reached():
    assert True
"""
    result, run_dir = _run_pytest(tmp_path, source)

    assert result.returncode == 2
    summary = _json(run_dir / "master" / "execution-summary.json")
    assert summary["verification_state"] == "INCOMPLETE"
    assert summary["planned_scenarios"] == 2
    assert summary["completed_scenarios"] == 0
    assert summary["not_executed_scenarios"] == ["1004106:S01", "1004106:S02"]
    assert summary["quality_gate"]["can_deliver"] is False


def test_consecutive_runs_have_isolated_ids_plans_attempts_and_summaries(tmp_path):
    source = _scenario_source()
    first_result, first_dir = _run_pytest(tmp_path, source)
    second_result, second_dir = _run_pytest(tmp_path, source)

    assert first_result.returncode == second_result.returncode == 0
    first_plan = _json(first_dir / "master" / "execution-plan.json")
    second_plan = _json(second_dir / "master" / "execution-plan.json")
    first_summary = _json(first_dir / "master" / "execution-summary.json")
    second_summary = _json(second_dir / "master" / "execution-summary.json")
    first_attempts = _jsonl(first_dir / "master" / "test-attempts.jsonl")
    second_attempts = _jsonl(second_dir / "master" / "test-attempts.jsonl")
    assert first_dir != second_dir
    assert first_plan["run_id"] != second_plan["run_id"]
    assert first_summary["run_id"] == first_plan["run_id"]
    assert second_summary["run_id"] == second_plan["run_id"]
    assert {row["run_id"] for row in first_attempts} == {first_plan["run_id"]}
    assert {row["run_id"] for row in second_attempts} == {second_plan["run_id"]}
    assert len(first_attempts) == len(second_attempts) == 1


def test_new_and_legacy_tests_keep_separate_compatibility_paths(tmp_path):
    source = _scenario_source(tests=2) + "\ndef test_legacy():\n    assert True\n"
    result, run_dir = _run_pytest(tmp_path, source)

    assert result.returncode == 0, result.stdout + result.stderr
    plan = _json(run_dir / "master" / "execution-plan.json")
    summary = _json(run_dir / "master" / "execution-summary.json")
    assert plan["collected_test_count"] == 3
    assert plan["mapped_scenario_count"] == 2
    assert plan["unmapped_test_count"] == 1
    assert summary["planned_scenarios"] == 2
    assert len(_jsonl(run_dir / "master" / "scenario-results.jsonl")) == 2
    assert len(_jsonl(run_dir / "master" / "test-attempts.jsonl")) == 3
    legacy = _json(run_dir / "master" / "test-summary.json")
    assert legacy["planned"] == 3
    assert legacy["executed"] == 3
    assert legacy["exitstatus"] == 0


def test_existing_regression_cli_preview_and_registered_offline_node_remain_usable(capsys):
    env = os.environ.copy()
    env.update({"AUTO_TEST_AUTHORIZED": "true", "TEST_ENV": "test", "PYTEST_ADDOPTS": ""})
    help_result = subprocess.run(
        [sys.executable, "tools/run_regression.py", "--help"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )
    assert help_result.returncode == 0, help_result.stdout + help_result.stderr
    for option in ("--env", "--scope", "--case-id", "--impact-query", "--execute"):
        assert option in help_result.stdout

    preview = subprocess.run(
        [sys.executable, "tools/run_regression.py", "--env", "test", "--scope", "smoke"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )
    assert preview.returncode == 0, preview.stdout + preview.stderr
    assert "本次未执行查询" in preview.stdout

    from modules.auto_test.core.registered_regression import plan_registered_cases, run_registered_cases
    from modules.trae_test.utils.case_registry import CaseRegistry

    script_id = "modules/auto_test/tests/test_mock_order_query_contract.py::test_basic"
    row = {
        "case_id": "TC-CONTRACT-OFFLINE",
        "version": 1,
        "requirement_id": "1000000",
        "script_id": script_id,
        "script_digest": CaseRegistry.script_digest(script_id),
        "content": {},
    }

    class OfflineRegistry:
        def __init__(self):
            self.recorded = []

        def list_cases(self):
            return [row]

        def script_digest(self, selected_script):
            return CaseRegistry.script_digest(selected_script)

        def record_execution(self, case_id, version, status, evidence):
            self.recorded.append((case_id, version, status, evidence))

    registry = OfflineRegistry()
    selected = plan_registered_cases(registry, [row["case_id"]])
    assert run_registered_cases(registry, selected, "test") == 0
    assert registry.recorded and registry.recorded[0][2] == "PASS"
    output = capsys.readouterr().out
    report_html = Path(output.split("登记用例执行报告: ", 1)[1].strip())
    assert report_html.is_file()
    report_root = report_html.parent
    registered_report = _json(report_root / "summary.json")
    assert registered_report["summary"]["passed"] == 1
    assert registered_report["results"][0]["status"] == "PASS"
    child_run_id = f"{report_root.name}-{row['case_id']}"
    legacy_summary = _json(ROOT / ".runtime" / "reports" / "runs" / child_run_id / "master" / "test-summary.json")
    assert legacy_summary["exitstatus"] == 0
    assert legacy_summary["executed"] == 1


def test_simulated_pagination_checkpoints_cover_sample_boundaries_and_remain_traceable(tmp_path, monkeypatch):
    checkpoint_ids = (
        "PAGE_SIZE_OPTIONS",
        "PAGE_SIZE_REQUESTS",
        "PAGE_ROW_COUNTS",
        "PAGE_TOTAL_STABLE",
        "PAGE_NAVIGATION_20",
        "PAGE_NAVIGATION_2000",
        "PAGE_IDENTITY_20",
        "PAGE_IDENTITY_2000",
        "PAGE_SIZE_2000_FULL",
        "EXISTING_ASSERTIONS",
    )
    template = """
import pytest

CHECKPOINTS = __CHECKPOINT_IDS__

def _record(recorder, checkpoint_id, passed=True, reason="simulated pagination contract mismatch"):
    if passed:
        recorder.record(checkpoint_id, "PASS", evidence="local-simulation")
    else:
        recorder.record(checkpoint_id, "FAIL", evidence="local-simulation", reason=reason)

def _simulate(recorder, total, duplicate=False):
    source = list(range(total))
    sizes = (20, 100, 300, 500, 1000, 2000)
    _record(recorder, "PAGE_SIZE_OPTIONS")
    _record(recorder, "PAGE_SIZE_REQUESTS", all(size in sizes for size in sizes))
    _record(recorder, "PAGE_ROW_COUNTS", all(len(source[:size]) == min(size, total) for size in sizes))
    _record(recorder, "PAGE_TOTAL_STABLE")

    first20, second20 = source[:20], source[20:40]
    nav20_ok = (total <= 20 and not second20) or (total > 20 and len(second20) == min(20, total - 20))
    _record(recorder, "PAGE_NAVIGATION_20", nav20_ok)
    if total <= 20:
        recorder.record(
            "PAGE_IDENTITY_20", "NOT_APPLICABLE", evidence="local-simulation",
            reason="The 20-row size has no second page.",
            applicability_basis="pagination:total-not-over-page-size:" + str(total) + ":20",
        )
    else:
        if duplicate:
            second20 = [first20[0], *second20[1:]]
        identity20_ok = not (set(first20) & set(second20)) and len(first20 + second20) == min(total, 40)
        _record(recorder, "PAGE_IDENTITY_20", identity20_ok, "The 20-row pages overlap or omit a record.")

    first2000, second2000 = source[:2000], source[2000:4000]
    nav2000_ok = (total <= 2000 and not second2000) or (total > 2000 and len(second2000) == total - 2000)
    _record(recorder, "PAGE_NAVIGATION_2000", nav2000_ok)
    if total <= 2000:
        recorder.record(
            "PAGE_IDENTITY_2000", "NOT_APPLICABLE", evidence="local-simulation",
            reason="The 2000-row size has no second page.",
            applicability_basis=f"pagination:total-not-over-page-size:{total}:2000",
        )
    else:
        identity2000_ok = not (set(first2000) & set(second2000)) and len(first2000 + second2000) == total
        _record(recorder, "PAGE_IDENTITY_2000", identity2000_ok, "The 2000-row pages overlap or omit a record.")

    if total < 2000:
        recorder.record(
            "PAGE_SIZE_2000_FULL", "DATA_NOT_READY", reason=f"Only {total} simulated rows; 2000 are required."
        )
    else:
        _record(recorder, "PAGE_SIZE_2000_FULL", len(first2000) == 2000)
    _record(recorder, "EXISTING_ASSERTIONS", not duplicate, "A repeated identity was detected across pages.")

__GENERATED_TESTS__
"""
    tests = []
    for index, total in enumerate((35, 2001, 0, 20, 21, 1999, 2000, 35), start=1):
        decorators = [
            '@pytest.mark.requirement("1004106")',
            f'@pytest.mark.scenario_id("1004106:S{index:02}")',
            *(f'@pytest.mark.checkpoint("{checkpoint_id}")' for checkpoint_id in checkpoint_ids),
        ]
        tests.append(
            "\n".join(decorators)
            + f"\ndef test_sample_{index:02}(execution_checkpoints):\n"
            + f"    _simulate(execution_checkpoints, {total}, duplicate={index == 8!r})\n"
        )
    source = template.replace("__CHECKPOINT_IDS__", repr(checkpoint_ids)).replace(
        "__GENERATED_TESTS__", "\n".join(tests)
    )
    result, run_dir = _run_pytest(tmp_path, source)

    assert result.returncode == 1, result.stdout + result.stderr
    rows = _jsonl(run_dir / "master" / "scenario-results.jsonl")
    attempts = _jsonl(run_dir / "master" / "test-attempts.jsonl")
    assert len(rows) == 8
    rows_by_id = {row["scenario_id"]: row for row in rows}
    assert rows_by_id["1004106:S01"]["status"] == "PARTIAL"
    assert rows_by_id["1004106:S03"]["status"] == "PARTIAL"
    assert rows_by_id["1004106:S06"]["status"] == "PARTIAL"
    assert rows_by_id["1004106:S07"]["status"] == "PASS"
    assert rows_by_id["1004106:S02"]["status"] == "PASS"
    assert rows_by_id["1004106:S08"]["status"] == "FAIL"
    event_ids = {event["event_id"] for event in attempts}
    for row in rows:
        checkpoint_rows = row["checkpoint_results"]
        checkpoints = {checkpoint["checkpoint_id"]: checkpoint for checkpoint in checkpoint_rows}
        assert set(checkpoints) == set(checkpoint_ids)
        assert len(row["attempt_events"]) == 1
        assert set(row["attempt_events"]).issubset(event_ids)
    checkpoint_rows = {row["checkpoint_id"]: row for row in rows_by_id["1004106:S01"]["checkpoint_results"]}
    assert checkpoint_rows["PAGE_SIZE_2000_FULL"]["status"] == "DATA_NOT_READY"
    assert _json(run_dir / "master" / "execution-summary.json")["quality_gate"]["can_deliver"] is False

    def generated_scenario(scenario_id, total, name):
        decorators = [
            '@pytest.mark.requirement("1004106")',
            f'@pytest.mark.scenario_id("{scenario_id}")',
            *(f'@pytest.mark.checkpoint("{checkpoint_id}")' for checkpoint_id in checkpoint_ids),
        ]
        definition = f"\ndef test_{name}(execution_checkpoints):\n    _simulate(execution_checkpoints, {total})\n"
        return "\n".join(decorators) + definition

    retest_source = template.replace("__CHECKPOINT_IDS__", repr(checkpoint_ids)).replace(
        "__GENERATED_TESTS__", generated_scenario("1004106:S01", 2001, "retest")
    )
    retest_result, retest_run_dir = _run_pytest(tmp_path, retest_source)
    assert retest_result.returncode == 0, retest_result.stdout + retest_result.stderr
    retest_row = _jsonl(retest_run_dir / "master" / "scenario-results.jsonl")[0]
    assert retest_row["scenario_id"] == "1004106:S01" and retest_row["status"] == "PASS"

    from tests.unit.test_plan_to_html import SAMPLE_PLAN
    from tools import report_generator
    from tools.plan_to_html import PlanFormatError, dossier

    sandbox = tmp_path / "offline-archive"
    report_root = sandbox / ".runtime" / "reports"
    report_root.mkdir(parents=True)
    workspace = sandbox / "workspace"
    plan_folder = workspace / "20261215"
    plan_folder.mkdir(parents=True)
    simulated_plan = SAMPLE_PLAN.replace("999999", "1004106").replace("S1", "S01").replace("S2", "S02")
    (plan_folder / "需求1004106_模拟_测试计划.md").write_text(simulated_plan, encoding="utf-8")
    monkeypatch.setattr(report_generator, "PROJECT_ROOT", sandbox)

    def archived_row(scenario_result, state, *, next_step=""):
        evidence_ref = ";".join(
            f"runs/{scenario_result['run_id']}/{scenario_result['worker_id']}/scenario-results.jsonl#{event_id}"
            for event_id in scenario_result["attempt_events"]
        )
        row = {
            "状态": state,
            "方式": "自动化",
            "归档摘要": f"离线模拟：{scenario_result['status']}",
            "观察": f"结构化状态={scenario_result['status']}",
            "证据": evidence_ref,
        }
        if state == "通过":
            row.update({"预期结果": "模拟检查点契约满足", "预期依据": "本地固定模拟计划"})
        else:
            row.update(
                {
                    "问题类型": "数据不足",
                    "已查路径": "本地固定模拟分页数据",
                    "原因": "2000行完整分页检查点未满足数据条件",
                    "影响": "其余可验证检查点继续执行",
                    "下一步": next_step,
                    "所需支持": "补充符合条件的模拟样本",
                    "归档下一步": next_step,
                }
            )
        return row

    def make_delivery(when, round_name, environment, s01, s02):
        return {
            "需求": "1004106",
            "环境": environment,
            "时间": when,
            "轮次": round_name,
            "构建版本": "SIMULATED-1",
            "角色": "本地模拟角色",
            "范围": "本地模拟分页检查点",
            "周期与样本": "固定本地整数序列，不连接业务系统",
            "验收建议": "有条件通过" if s01["status"] != "PASS" else "建议通过",
            "风险": "仅验证框架链路，不代表正式业务验收",
            "用户待办": "核实正式计划映射和唯一键",
            "数据变更与清理": "无业务数据变更",
            "计划": {"S01": "普通", "S02": "普通"},
            "结果": {
                "S01": archived_row(
                    s01,
                    "通过" if s01["status"] == "PASS" else "验证不完整",
                    next_step="核实正式场景适用条件后补测",
                ),
                "S02": archived_row(s02, "通过"),
            },
        }

    def archive_delivery(data, run_name):
        path = report_root / f"requirement_1004106_simulated_{run_name}.json"
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        assert report_generator.audit_delivery(data, archive=True).passed
        batch = report_generator.delivery_batch(data, path)
        return dossier(workspace, "1004106", batch=batch, personal=False)["测试档案"], batch

    first_batch_data = make_delivery(
        "2026-12-15 10:00:00",
        "离线模拟首轮",
        "test",
        rows_by_id["1004106:S01"],
        rows_by_id["1004106:S02"],
    )
    first_archive, first_batch = archive_delivery(first_batch_data, "first")
    assert first_archive["累计"]["test"]["场景"]["S01"]["结果"] == "部分验证"
    assert first_archive["累计"]["test"]["场景"]["S02"]["结果"] == "通过"

    second_batch_data = make_delivery(
        "2026-12-16 10:00:00",
        "离线模拟同环境补测",
        "test",
        retest_row,
        rows_by_id["1004106:S02"],
    )
    second_archive, _ = archive_delivery(second_batch_data, "retest")
    assert second_archive["累计"]["test"]["待核"] == []

    uat_source = template.replace("__CHECKPOINT_IDS__", repr(checkpoint_ids)).replace(
        "__GENERATED_TESTS__",
        generated_scenario("1004106:S01", 2001, "uat_scenario_01")
        + generated_scenario("1004106:S02", 2001, "uat_scenario_02"),
    )
    uat_result, uat_run_dir = _run_pytest(
        tmp_path,
        uat_source,
        "--env=uat",
        extra_env={"TEST_ENV": "uat"},
    )
    assert uat_result.returncode == 0, uat_result.stdout + uat_result.stderr
    uat_rows = {row["scenario_id"]: row for row in _jsonl(uat_run_dir / "master" / "scenario-results.jsonl")}
    assert _json(uat_run_dir / "master" / "execution-context.json")["environment"] == "uat"

    uat_batch_data = make_delivery(
        "2026-12-17 10:00:00",
        "离线模拟环境隔离校验",
        "uat",
        uat_rows["1004106:S01"],
        uat_rows["1004106:S02"],
    )
    third_archive, _ = archive_delivery(uat_batch_data, "environment")
    assert third_archive["累计"]["uat"]["待核"] == []

    repeated = dossier(workspace, "1004106", batch=first_batch, personal=False)["测试档案"]
    assert len(repeated["历史"]) == 3
    with pytest.raises(PlanFormatError, match="时间冲突"):
        dossier(workspace, "1004106", batch={**first_batch, "轮次": "离线模拟冲突"}, personal=False)
    assert len(dossier(workspace, "1004106", personal=False)["测试档案"]["历史"]) == 3

    proof = {
        "schema_version": 1,
        "verification": "offline_simulated_phase_1b_vertical_slice",
        "formal_plan_available": False,
        "business_acceptance": False,
        "simulated_sample_counts": [0, 20, 21, 35, 1999, 2000, 2001],
        "boundary_scenario_statuses": {
            scenario_id: row["status"] for scenario_id, row in rows_by_id.items() if scenario_id != "1004106:S08"
        },
        "duplicate_identity_status": rows_by_id["1004106:S08"]["status"],
        "same_environment_retest_status": retest_row["status"],
        "simulated_uat_context": "uat",
        "archive": {
            "initial_batch_statuses": {"S01": "部分验证", "S02": "通过"},
            "after_same_environment_retest": second_archive["累计"]["test"]["待核"],
            "after_simulated_uat": third_archive["累计"]["uat"]["待核"],
            "duplicate_batch_did_not_increase_count": len(repeated["历史"]) == 3,
            "conflict_left_history_intact": len(dossier(workspace, "1004106", personal=False)["测试档案"]["历史"]) == 3,
            "archive_workspace_isolated": workspace != ROOT / "workspace",
        },
    }
    (run_dir / "phase1b-offline-validation.json").write_text(
        json.dumps(proof, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def test_xdist_preserves_declared_checkpoint_results_and_attempt_links(tmp_path):
    source = """
import pytest

@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S01")
@pytest.mark.checkpoint("PAGE_SIZE_OPTIONS")
def test_first(execution_checkpoints):
    execution_checkpoints.record("PAGE_SIZE_OPTIONS", "PASS", evidence="local-simulation")

@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S02")
@pytest.mark.checkpoint("PAGE_SIZE_OPTIONS")
def test_second(execution_checkpoints):
    execution_checkpoints.record("PAGE_SIZE_OPTIONS", "PASS", evidence="local-simulation")
"""
    result, run_dir = _run_pytest(tmp_path, source, "-n", "2")

    assert result.returncode == 0, result.stdout + result.stderr
    summary = _json(run_dir / "master" / "execution-summary.json")
    rows = _jsonl(run_dir / "master" / "scenario-results.jsonl")
    attempts = [event for worker_dir in run_dir.glob("gw*") for event in _jsonl(worker_dir / "test-attempts.jsonl")]
    event_ids = {event["event_id"] for event in attempts}
    assert summary["planned_scenarios"] == summary["completed_scenarios"] == 2
    assert summary["quality_gate"]["can_deliver"] is True
    assert len(rows) == 2
    for row in rows:
        assert row["status"] == "PASS"
        assert len(row["checkpoint_results"]) == 1
        checkpoint = row["checkpoint_results"][0]
        assert checkpoint["checkpoint_id"] == "PAGE_SIZE_OPTIONS"
        assert checkpoint["status"] == "PASS"
        assert checkpoint["required"] is True
        assert checkpoint["evidence"] == "local-simulation"
        assert checkpoint["attempt_event_id"] in row["attempt_events"]
        assert checkpoint["attempt_evidence"].endswith(f"test-attempts.jsonl#{checkpoint['attempt_event_id']}")
        assert len(row["attempt_events"]) == 1
        assert set(row["attempt_events"]).issubset(event_ids)
        assert len(row["evidence"]) == 1
        assert row["evidence"][0].startswith(f"{row['worker_id']}/test-attempts.jsonl#")


def test_checkpoint_only_data_gap_is_a_data_not_ready_scenario(tmp_path):
    source = """
import pytest

@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S01")
@pytest.mark.checkpoint("PAGE_SIZE_2000_FULL")
def test_missing_sample(execution_checkpoints):
    execution_checkpoints.record(
        "PAGE_SIZE_2000_FULL",
        "DATA_NOT_READY",
        reason="Only 1999 simulated rows; 2000 are required.",
    )
"""
    result, run_dir = _run_pytest(tmp_path, source)

    assert result.returncode == 2, result.stdout + result.stderr
    row = _jsonl(run_dir / "master" / "scenario-results.jsonl")[0]
    assert row["status"] == "DATA_NOT_READY"
    assert row["failure_reason"]["code"] == "DATA_NOT_READY"
    assert row["checkpoint_results"][0]["status"] == "DATA_NOT_READY"


def _checkpoint_rows(run_dir: Path) -> list[dict]:
    return _jsonl(run_dir / "master" / "scenario-results.jsonl")


def _allure_cases(directory: Path) -> dict[str, dict]:
    cases = {}
    for path in directory.glob("*-result.json"):
        data = _json(path)
        cases[data["name"]] = data
    return cases


def test_p0_checkpoint_failure_propagates_to_pytest_junit_allure_and_legacy_report(tmp_path):
    source = """import pytest
@pytest.mark.p0
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S01")
@pytest.mark.checkpoint("C01")
def test_checkpoint_failure(execution_checkpoints):
    execution_checkpoints.record("C01", "FAIL", evidence="local-observation", reason="mismatch")
"""
    junit = tmp_path / "p0-checkpoint.xml"
    allure = tmp_path / "allure-p0-checkpoint"
    result, run_dir = _run_pytest(tmp_path, source, f"--junitxml={junit}", f"--alluredir={allure}")

    assert result.returncode == 1, result.stdout + result.stderr
    assert "1 failed" in result.stdout
    execution = _json(run_dir / "master" / "execution-summary.json")
    legacy = _json(run_dir / "master" / "test-summary.json")
    structured = _checkpoint_rows(run_dir)[0]
    assert execution["quality_gate"]["status"] == "BLOCKED"
    assert execution["quality_gate"]["can_deliver"] is False
    assert execution["pytest_exitstatus"] == legacy["exitstatus"] == 1
    assert legacy["passed"] == 0 and legacy["failed"] == 1
    assert structured["status"] == "FAIL"
    xml = junit.read_text(encoding="utf-8")
    assert 'failures="1"' in xml and "checkpoint" in xml.lower()
    allure_case = _allure_cases(allure)["test_checkpoint_failure"]
    assert allure_case["status"] == "failed"


def test_checkpoint_fail_precedes_partial_even_without_assertion(tmp_path):
    source = """import pytest
@pytest.mark.p0
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S01")
@pytest.mark.checkpoint("C01")
@pytest.mark.checkpoint("C02")
@pytest.mark.checkpoint("C03")
def test_fail_and_partial(execution_checkpoints):
    execution_checkpoints.record("C01", "FAIL", evidence="local-observation", reason="wrong total")
    execution_checkpoints.record("C02", "PARTIAL", reason="second page could not be read")
    execution_checkpoints.record("C03", "PASS", evidence="local-observation")
"""
    result, run_dir = _run_pytest(tmp_path, source)

    assert result.returncode == 1, result.stdout + result.stderr
    row = _checkpoint_rows(run_dir)[0]
    assert row["status"] == "FAIL"
    assert {checkpoint["status"] for checkpoint in row["checkpoint_results"]} == {"FAIL", "PARTIAL", "PASS"}
    assert _json(run_dir / "master" / "test-summary.json")["failed"] == 1


def test_confirmed_checkpoint_failure_is_not_softened_by_xfail(tmp_path):
    source = """import pytest
@pytest.mark.p0
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S01")
@pytest.mark.checkpoint("C01")
@pytest.mark.xfail(reason="known defect")
def test_fail_then_xfail(execution_checkpoints):
    execution_checkpoints.record("C01", "FAIL", evidence="local-observation", reason="confirmed mismatch")
    pytest.xfail("later expected-failure signal")
"""
    allure = tmp_path / "allure-fail-then-xfail"
    result, run_dir = _run_pytest(tmp_path, source, f"--alluredir={allure}")

    assert result.returncode == 1, result.stdout + result.stderr
    row = _checkpoint_rows(run_dir)[0]
    assert row["status"] == "FAIL"
    assert row["pytest_semantic"] == "XFAIL"
    legacy = _json(run_dir / "master" / "test-summary.json")
    assert legacy["failed"] == 1 and legacy["xfailed"] == 0
    attempts = _jsonl(run_dir / "master" / "test-attempts.jsonl")
    assert attempts[0]["outcome"] == "failed"
    assert attempts[0]["secondary_observation"]["pytest_semantic"] == "XFAIL"
    assert _allure_cases(allure)["test_fail_then_xfail"]["status"] == "failed"


@pytest.mark.parametrize(
    "records,expected_status,expected_exit",
    [
        (
            """execution_checkpoints.record(
        "C01", "NOT_APPLICABLE", evidence="rule:NA-1",
        reason="business condition excludes this check", applicability_basis="rule:NA-1",
    )""",
            "NOT_APPLICABLE",
            2,
        ),
        (
            """execution_checkpoints.record("C01", "PASS", evidence="local-observation")
    execution_checkpoints.record(
        "C02", "NOT_APPLICABLE", evidence="rule:NA-2",
        reason="business condition excludes this check", applicability_basis="rule:NA-2",
    )""",
            "PASS",
            0,
        ),
        ("assert True", "PARTIAL", 2),
    ],
    ids=["all-not-applicable", "pass-and-true-not-applicable", "all-checkpoints-missing"],
)
def test_checkpoint_effective_validation_rules(tmp_path, records, expected_status, expected_exit):
    checkpoint_marks = '@pytest.mark.checkpoint("C01")'
    if "C02" in records:
        checkpoint_marks += '\n@pytest.mark.checkpoint("C02")'
    source = f"""import pytest
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S01")
{checkpoint_marks}
def test_effective_validation(execution_checkpoints):
    {records}
"""
    result, run_dir = _run_pytest(tmp_path, source)

    assert result.returncode == expected_exit, result.stdout + result.stderr
    row = _checkpoint_rows(run_dir)[0]
    assert row["status"] == expected_status
    if expected_status == "NOT_APPLICABLE":
        assert _json(run_dir / "master" / "execution-summary.json")["quality_gate"]["can_deliver"] is False
    if expected_status == "PARTIAL":
        assert row["checkpoint_results"][0]["status"] == "NOT_EXECUTED"


def test_xfail_xpass_and_strict_xpass_remain_distinct(tmp_path):
    source = """import pytest
@pytest.mark.p1
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S01")
@pytest.mark.checkpoint("C01")
@pytest.mark.xfail(reason="known defect")
def test_xfail(execution_checkpoints):
    assert False

@pytest.mark.p1
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S02")
@pytest.mark.checkpoint("C02")
@pytest.mark.xfail(reason="known defect")
def test_xpass(execution_checkpoints):
    execution_checkpoints.record("C02", "PASS", evidence="local-observation")
    assert True

@pytest.mark.p1
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S03")
@pytest.mark.checkpoint("C03")
@pytest.mark.xfail(reason="known defect", strict=True)
def test_strict_xpass(execution_checkpoints):
    execution_checkpoints.record("C03", "PASS", evidence="local-observation")
    assert True
"""
    result, run_dir = _run_pytest(tmp_path, source)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "1 xfailed" in result.stdout and "1 xpassed" in result.stdout
    rows = {row["scenario_id"]: row for row in _checkpoint_rows(run_dir)}
    assert rows["1004106:S01"]["pytest_semantic"] == "XFAIL"
    assert rows["1004106:S02"]["pytest_semantic"] == "XPASS"
    assert rows["1004106:S03"]["pytest_semantic"] == "XPASS_STRICT"
    assert rows["1004106:S02"]["status"] == "XPASS"
    assert rows["1004106:S03"]["status"] == "FAIL"
    legacy = _json(run_dir / "master" / "test-summary.json")
    assert legacy["xfailed"] == 1 and legacy["xpassed"] == 2
    assert legacy["passed"] == 0 and legacy["failed"] == 1


def test_xdist_checkpoint_failure_reaches_global_junit_semantics(tmp_path):
    source = """import pytest
@pytest.mark.p0
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S01")
@pytest.mark.checkpoint("C01")
def test_failed_checkpoint(execution_checkpoints):
    execution_checkpoints.record("C01", "FAIL", evidence="local-observation", reason="mismatch")

@pytest.mark.p1
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S02")
@pytest.mark.checkpoint("C02")
def test_passed_checkpoint(execution_checkpoints):
    execution_checkpoints.record("C02", "PASS", evidence="local-observation")
"""
    junit = tmp_path / "xdist-checkpoint.xml"
    result, run_dir = _run_pytest(tmp_path, source, "-n", "2", f"--junitxml={junit}")

    assert result.returncode == 1, result.stdout + result.stderr
    summary = _json(run_dir / "master" / "execution-summary.json")
    legacy = _json(run_dir / "master" / "test-summary.json")
    rows = {row["scenario_id"]: row for row in _checkpoint_rows(run_dir)}
    assert summary["scope"] == "global"
    assert summary["quality_gate"]["can_deliver"] is False
    assert summary["pytest_exitstatus"] == legacy["exitstatus"] == 1
    assert legacy["failed"] == 1 and legacy["passed"] == 1
    assert rows["1004106:S01"]["status"] == "FAIL"
    assert 'failures="1"' in junit.read_text(encoding="utf-8")


def test_checkpoint_retry_uses_final_attempt_for_gate_but_preserves_history(tmp_path):
    source = """import pytest
calls = 0
@pytest.mark.p0
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S01")
@pytest.mark.checkpoint("C01")
def test_retry_checkpoint(execution_checkpoints):
    global calls
    calls += 1
    if calls == 1:
        execution_checkpoints.record("C01", "FAIL", evidence="attempt-1", reason="first observation failed")
    else:
        execution_checkpoints.record("C01", "PASS", evidence="attempt-2")
"""
    result, run_dir = _run_pytest(tmp_path, source, "--reruns=1")

    assert result.returncode == 2, result.stdout + result.stderr
    rows = _checkpoint_rows(run_dir)
    assert [row["status"] for row in rows] == ["FAIL", "PASS"]
    summary = _json(run_dir / "master" / "execution-summary.json")
    assert summary["current_scenario_status_counts"]["PASS"] == 1
    assert summary["current_scenario_status_counts"]["FAIL"] == 0
    assert summary["retry_initial_failure_scenarios"] == ["1004106:S01"]
    assert summary["quality_gate"]["status"] == "REQUIRES_REVIEW"
    legacy = _json(run_dir / "master" / "test-summary.json")
    assert legacy["flaky_passed"] == 1 and legacy["failed"] == 0


def test_old_unmarked_test_and_checkpoint_test_can_run_together(tmp_path):
    source = """import pytest
def test_legacy_assertion():
    assert 2 + 2 == 4

@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S01")
@pytest.mark.checkpoint("C01")
def test_new_checkpoint(execution_checkpoints):
    execution_checkpoints.record("C01", "PASS", evidence="local-observation")
"""
    result, run_dir = _run_pytest(tmp_path, source)

    assert result.returncode == 0, result.stdout + result.stderr
    legacy = _json(run_dir / "master" / "test-summary.json")
    summary = _json(run_dir / "master" / "execution-summary.json")
    assert legacy["planned"] == 2 and legacy["passed"] == 2
    assert summary["planned_scenarios"] == summary["completed_scenarios"] == 1
    assert summary["quality_gate"]["can_deliver"] is True


def test_pagination_parse_failure_short_page_and_other_missing_evidence_stay_distinct(tmp_path):
    source = """
import pytest
from modules.auto_test.tests.test_pagination_requirement_1004106 import (
    _full_page_2000_checkpoint_result,
    _row_count_checkpoint_result,
)

@pytest.mark.p1
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S01")
@pytest.mark.checkpoint("ROW_COUNTS")
@pytest.mark.checkpoint("FULL_PAGE_2000")
def test_explicit_row_failure_and_other_missing_page(execution_checkpoints):
    status, reason = _row_count_checkpoint_result(["page size 20 returned 19 rows"], [1000, 2000])
    execution_checkpoints.record("ROW_COUNTS", status, evidence="pagination:PAGE_ROW_COUNTS", reason=reason)
    assert "1000, 2000" in reason
    execution_checkpoints.record(
        "FULL_PAGE_2000", "PARTIAL", evidence="pagination:PAGE_SIZE_2000_FULL",
        reason="Response JSON could not be parsed.", observation={"parse_error": "JSONDecodeError"},
    )

@pytest.mark.p1
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S02")
@pytest.mark.checkpoint("FULL_PAGE_2000")
def test_unparseable_2000_response_is_incomplete(execution_checkpoints):
    status, reason = _full_page_2000_checkpoint_result(
        2000, {"rows": None, "response_parse_error": "JSONDecodeError"}
    )
    execution_checkpoints.record(
        "FULL_PAGE_2000", status, evidence="pagination:PAGE_SIZE_2000_FULL", reason=reason,
        observation={"baseline_total": 2000, "parse_error": "JSONDecodeError"},
    )

@pytest.mark.p1
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S03")
@pytest.mark.checkpoint("FULL_PAGE_2000")
def test_observed_short_2000_response_is_business_failure(execution_checkpoints):
    status, reason = _full_page_2000_checkpoint_result(2000, {"rows": 1999})
    execution_checkpoints.record(
        "FULL_PAGE_2000", status, evidence="pagination:PAGE_SIZE_2000_FULL", reason=reason,
        observation={"baseline_total": 2000, "observed_rows": 1999},
    )

@pytest.mark.p1
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S04")
@pytest.mark.checkpoint("FULL_PAGE_2000")
def test_insufficient_baseline_is_data_not_ready(execution_checkpoints):
    status, reason = _full_page_2000_checkpoint_result(1999, {"rows": 1999})
    execution_checkpoints.record(
        "FULL_PAGE_2000", status, evidence="pagination:PAGE_SIZE_2000_FULL", reason=reason,
        observation={"baseline_total": 1999, "observed_rows": 1999},
    )
"""
    result, run_dir = _run_pytest(tmp_path, source)

    assert result.returncode == 1, result.stdout + result.stderr
    rows = {row["scenario_id"]: row for row in _checkpoint_rows(run_dir)}
    assert rows["1004106:S01"]["status"] == "FAIL"
    first_checkpoints = {row["checkpoint_id"]: row for row in rows["1004106:S01"]["checkpoint_results"]}
    assert first_checkpoints["ROW_COUNTS"]["status"] == "FAIL"
    assert "1000, 2000" in first_checkpoints["ROW_COUNTS"]["reason"]
    assert first_checkpoints["FULL_PAGE_2000"]["status"] == "PARTIAL"
    assert rows["1004106:S02"]["status"] == "PARTIAL"
    assert rows["1004106:S02"]["checkpoint_results"][0]["observation"]["parse_error"] == "JSONDecodeError"
    assert rows["1004106:S03"]["status"] == "FAIL"
    assert rows["1004106:S04"]["status"] == "DATA_NOT_READY"


@pytest.mark.parametrize("priority", ["p0", "p1"])
def test_confirmed_checkpoint_failure_then_skip_stays_failed_in_all_reporters(tmp_path, priority):
    source = f"""import pytest
@pytest.mark.{priority}
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S01")
@pytest.mark.checkpoint("C01")
def test_fail_then_skip(execution_checkpoints):
    execution_checkpoints.record("C01", "FAIL", evidence="local-observation", reason="confirmed mismatch")
    pytest.skip("missing later sample")
"""
    junit = tmp_path / f"fail-then-skip-{priority}.xml"
    allure = tmp_path / f"allure-fail-then-skip-{priority}"
    result, run_dir = _run_pytest(tmp_path, source, f"--junitxml={junit}", f"--alluredir={allure}")

    assert result.returncode == 1, result.stdout + result.stderr
    assert "1 failed" in result.stdout
    row = _checkpoint_rows(run_dir)[0]
    assert row["status"] == "FAIL"
    assert row["checkpoint_results"][0]["status"] == "FAIL"
    assert "missing later sample" in row["failure_reason"]["message"]
    assert "test_contract_case.py" not in row["failure_reason"]["message"]
    assert _json(run_dir / "master" / "test-summary.json")["failed"] == 1
    assert 'failures="1"' in junit.read_text(encoding="utf-8")
    assert _allure_cases(allure)["test_fail_then_skip"]["status"] == "failed"


@pytest.mark.parametrize("later_status", ["DATA_NOT_READY", "PARTIAL"])
def test_confirmed_checkpoint_failure_precedes_later_incomplete_checkpoint(tmp_path, later_status):
    source = f"""import pytest
@pytest.mark.p1
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S01")
@pytest.mark.checkpoint("C01")
@pytest.mark.checkpoint("C02")
def test_fail_then_incomplete(execution_checkpoints):
    execution_checkpoints.record("C01", "FAIL", evidence="local-observation", reason="confirmed mismatch")
    execution_checkpoints.record("C02", "{later_status}", reason="later evidence is unavailable")
"""
    result, run_dir = _run_pytest(tmp_path, source)

    assert result.returncode == 1, result.stdout + result.stderr
    row = _checkpoint_rows(run_dir)[0]
    assert row["status"] == "FAIL"
    assert {item["status"] for item in row["checkpoint_results"]} == {"FAIL", later_status}
    assert _json(run_dir / "master" / "test-summary.json")["failed"] == 1


def test_confirmed_checkpoint_failure_survives_teardown_exception(tmp_path):
    source = """import pytest
@pytest.fixture
def broken_cleanup():
    yield
    raise RuntimeError("cleanup failed after the observation")

@pytest.mark.p0
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S01")
@pytest.mark.checkpoint("C01")
def test_fail_then_teardown_error(execution_checkpoints, broken_cleanup):
    execution_checkpoints.record("C01", "FAIL", evidence="local-observation", reason="confirmed mismatch")
"""
    result, run_dir = _run_pytest(tmp_path, source)

    assert result.returncode == 1, result.stdout + result.stderr
    row = _checkpoint_rows(run_dir)[0]
    assert row["status"] == "FAIL"
    assert row["checkpoint_results"][0]["status"] == "FAIL"
    assert {event["phase"] for event in _jsonl(run_dir / "master" / "test-attempts.jsonl")} == {"call", "teardown"}


def test_pass_then_data_shortage_is_incomplete_not_pass(tmp_path):
    source = """import pytest
@pytest.mark.p1
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S01")
@pytest.mark.checkpoint("C01")
@pytest.mark.checkpoint("C02")
def test_pass_then_data_shortage(execution_checkpoints):
    execution_checkpoints.record("C01", "PASS", evidence="local-observation")
    execution_checkpoints.record("C02", "DATA_NOT_READY", reason="later page sample is unavailable")
"""
    result, run_dir = _run_pytest(tmp_path, source)

    assert result.returncode == 2, result.stdout + result.stderr
    row = _checkpoint_rows(run_dir)[0]
    assert row["status"] == "PARTIAL"
    assert row["status"] != "PASS"
    assert {item["status"] for item in row["checkpoint_results"]} == {"PASS", "DATA_NOT_READY"}


def test_xdist_confirmed_checkpoint_failure_then_skip_blocks_global_result(tmp_path):
    source = """import pytest
@pytest.mark.p0
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S01")
@pytest.mark.checkpoint("C01")
def test_fail_then_skip(execution_checkpoints):
    execution_checkpoints.record("C01", "FAIL", evidence="local-observation", reason="mismatch")
    pytest.skip("missing later sample")

@pytest.mark.p1
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S02")
@pytest.mark.checkpoint("C02")
def test_other_worker_passes(execution_checkpoints):
    execution_checkpoints.record("C02", "PASS", evidence="local-observation")
"""
    result, run_dir = _run_pytest(tmp_path, source, "-n", "2")

    assert result.returncode == 1, result.stdout + result.stderr
    summary = _json(run_dir / "master" / "execution-summary.json")
    rows = {row["scenario_id"]: row for row in _checkpoint_rows(run_dir)}
    assert summary["scope"] == "global"
    assert summary["quality_gate"]["can_deliver"] is False
    assert rows["1004106:S01"]["status"] == "FAIL"
    assert rows["1004106:S02"]["status"] == "PASS"


def test_retry_keeps_initial_failure_when_final_attempt_is_skipped(tmp_path):
    source = """import pytest
calls = 0
@pytest.mark.p0
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S01")
@pytest.mark.checkpoint("C01")
def test_retry_fail_then_skip(execution_checkpoints):
    global calls
    calls += 1
    if calls == 1:
        execution_checkpoints.record("C01", "FAIL", evidence="attempt-1", reason="confirmed mismatch")
        pytest.skip("first attempt skipped after failure")
    execution_checkpoints.record("C01", "PASS", evidence="attempt-2")
    pytest.skip("later sample is unavailable")
"""
    result, run_dir = _run_pytest(tmp_path, source, "--reruns=1")

    assert result.returncode == 2, result.stdout + result.stderr
    attempts = _jsonl(run_dir / "master" / "test-attempts.jsonl")
    assert [row["outcome"] for row in attempts if row["phase"] == "call"] == ["failed", "skipped"]
    rows = _checkpoint_rows(run_dir)
    assert [row["status"] for row in rows] == ["FAIL", "SKIP"]
    summary = _json(run_dir / "master" / "execution-summary.json")
    assert summary["retry_initial_failure_scenarios"] == ["1004106:S01"]
    assert summary["quality_gate"]["can_deliver"] is False
