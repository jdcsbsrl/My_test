import json
import hashlib
from types import SimpleNamespace

import pytest

from fixtures import harness_plugin
from modules.auto_test.core.execution_models import (
    ExecutionContext,
    ExecutionPlan,
    FailureCode,
    ScenarioPlan,
    ScenarioResult,
    ScenarioStatus,
    failure_reason_from_observation,
    legacy_report_status,
    scenario_status_for_observation,
)
from modules.auto_test.core.execution_reporting import (
    build_execution_summary,
    evaluate_scenario_quality_gate,
    execution_plan_from_dict,
)

pytestmark = pytest.mark.unit


def test_execution_plan_preserves_stable_ids_and_reports_unmapped_items():
    plan = ExecutionPlan(
        run_id="run-1",
        environment="test",
        entrypoint="pytest",
        scenarios=(ScenarioPlan("1004106:S01", "1004106", "Sales order pagination", "p0"),),
        collected_test_count=3,
    )

    data = plan.to_dict()
    assert data["scenarios"][0]["scenario_id"] == "1004106:S01"
    assert data["scenarios"][0]["priority"] == "P0"
    assert data["unmapped_test_count"] == 2
    assert data["plan_version"] is None
    assert data["selection_reason"]
    assert data["scenarios"][0]["checkpoint_ids"] == []


def test_requirement_plan_roundtrip_preserves_case_script_and_plan_versions():
    digest = "a" * 64
    plan = ExecutionPlan(
        run_id="run-1",
        environment="test",
        entrypoint="run_regression:requirement",
        scenarios=(
            ScenarioPlan(
                "1004106:S01",
                "1004106",
                "Sales order pagination",
                "P0",
                case_id="TC-1",
                case_version=3,
                scenario_signature="b" * 64,
                script_digest=digest,
                checkpoint_ids=("C01",),
            ),
        ),
        collected_test_count=1,
        plan_version="r2",
    )

    restored = execution_plan_from_dict(plan.to_dict())

    assert restored.plan_version == "r2"
    assert restored.scenarios[0].case_id == "TC-1"
    assert restored.scenarios[0].case_version == 3
    assert restored.scenarios[0].script_digest == digest


def test_requirement_context_rejects_script_changed_after_plan_freeze(tmp_path):
    script = tmp_path / "test_case.py"
    script.write_text("pass\n", encoding="utf-8")
    expected_digest = hashlib.sha256(script.read_bytes()).hexdigest()

    def marker(name, *args):
        return SimpleNamespace(name=name, args=args, kwargs={})

    item = SimpleNamespace(
        iter_markers=lambda name=None: [
            value
            for value in (
                marker("requirement", "1004106"),
                marker("scenario_id", "1004106:S01"),
                marker("checkpoint", "C01"),
            )
            if name is None or value.name == name
        ],
        config=SimpleNamespace(
            _requirement_execution_context={
                "requirement_id": "1004106",
                "scenario_scope": {
                    "1004106:S01": {
                        "case_id": "TC-1",
                        "case_version": 1,
                        "checkpoint_ids": ["C01"],
                        "script_digest": expected_digest,
                    }
                },
            }
        ),
        originalname="test_case",
        name="test_case",
        keywords={},
        nodeid="test_case.py::test_case",
        path=script,
    )

    assert harness_plugin._scenario_plan_for_item(item).script_digest == expected_digest
    script.write_text("changed\n", encoding="utf-8")
    with pytest.raises(pytest.UsageError, match="script changed"):
        harness_plugin._scenario_plan_for_item(item)


def test_execution_plan_rejects_ambiguous_stable_scenario_ids():
    scenario = ScenarioPlan("1004106:S01", "1004106", "Sales order pagination", "P0")
    with pytest.raises(ValueError, match="unique"):
        ExecutionPlan("run-1", "test", "pytest", (scenario, scenario), 2)


def test_execution_context_requires_provenance_fields_and_keeps_unknown_scope_explicit():
    context = ExecutionContext("run-1", "gw0", "test", "pytest", "chromium", "local")
    data = context.to_dict()
    assert data["role_scope"] is None
    assert data["build_version"] is None
    assert data["operation_scope"] == []
    assert data["code_version"] == "local"

    with pytest.raises(ValueError, match="worker_id must not be empty"):
        ExecutionContext("run-1", "", "test", "pytest", "chromium", "local")


def test_scenario_id_must_belong_to_its_requirement():
    with pytest.raises(ValueError, match="prefix must match"):
        ScenarioPlan("1004106:S01", "1004107", "Mismatched requirement", "P0")


@pytest.mark.parametrize(
    "scenario_id,requirement_id,expected_message",
    [
        ("REQ-1004106:S01", "REQ-1004106", "numeric string"),
        ("1004106", "1004106", "non-empty original scenario number"),
        ("1004106:", "1004106", "non-empty original scenario number"),
    ],
)
def test_scenario_identity_requires_numeric_requirement_and_original_number(
    scenario_id, requirement_id, expected_message
):
    with pytest.raises(ValueError, match=expected_message):
        ScenarioPlan(scenario_id, requirement_id, "Invalid stable ID")


@pytest.mark.parametrize(
    "outcome,exception_type,http_status,text,expected_code,expected_status",
    [
        (
            "failed",
            None,
            None,
            "[TEST DATA ISSUE] only 1200 rows",
            FailureCode.DATA_NOT_READY,
            ScenarioStatus.DATA_NOT_READY,
        ),
        ("failed", None, None, "数据不足", FailureCode.DATA_NOT_READY, ScenarioStatus.DATA_NOT_READY),
        (
            "failed",
            None,
            None,
            "[SOURCE INCOMPLETE] one source is unavailable",
            FailureCode.SOURCE_INCOMPLETE,
            ScenarioStatus.PARTIAL,
        ),
        ("failed", None, None, "来源不完整", FailureCode.SOURCE_INCOMPLETE, ScenarioStatus.PARTIAL),
        (
            "failed",
            "requests.exceptions.HTTPError",
            None,
            "403 Client Error: Forbidden",
            FailureCode.AUTHENTICATION,
            ScenarioStatus.BLOCKED,
        ),
        ("failed", None, 401, "", FailureCode.AUTHENTICATION, ScenarioStatus.BLOCKED),
        ("failed", None, None, "未经授权", FailureCode.AUTHENTICATION, ScenarioStatus.BLOCKED),
        ("failed", "ConnectionError", None, "connection failed", FailureCode.ENVIRONMENT, ScenarioStatus.BLOCKED),
        ("failed", "AssertionError", None, "total 2401 != 2402", FailureCode.ASSERTION, ScenarioStatus.FAIL),
        (
            "failed",
            None,
            None,
            "assert response.status_code == 200; actual 503",
            FailureCode.ASSERTION,
            ScenarioStatus.FAIL,
        ),
        (
            "failed",
            "AssertionError",
            None,
            "status_code=503 expected 200",
            FailureCode.ENVIRONMENT,
            ScenarioStatus.BLOCKED,
        ),
        ("failed", "TimeoutError", None, "page wait exceeded", FailureCode.TIMEOUT, ScenarioStatus.ERROR),
        ("failed", None, None, "unhandled exception", FailureCode.AUTOMATION_ERROR, ScenarioStatus.ERROR),
        ("skipped", None, None, "optional path", FailureCode.SKIPPED, ScenarioStatus.SKIP),
    ],
)
def test_failure_observations_map_to_structured_reasons_without_copying_raw_text(
    outcome, exception_type, http_status, text, expected_code, expected_status
):
    reason = failure_reason_from_observation(
        outcome=outcome,
        phase="call",
        exception_type=exception_type,
        http_status=http_status,
        text=text,
    )

    assert reason.code == expected_code
    assert scenario_status_for_observation(outcome, reason) == expected_status
    assert not text or text not in reason.message


def test_scenario_result_serializes_attempt_and_defect_retest_links():
    reason = failure_reason_from_observation(
        outcome="failed", phase="call", exception_type="AssertionError", text="total 2401 != 2402"
    )
    result = ScenarioResult(
        run_id="run-1",
        worker_id="gw0",
        scenario_id="1004106:S01",
        requirement_id="1004106",
        title="Sales order pagination",
        status=ScenarioStatus.FAIL,
        attempt=1,
        started_at="2026-12-14T00:00:00+00:00",
        finished_at="2026-12-14T00:00:01+00:00",
        duration_seconds=1.0,
        attempt_id="attempt-1",
        attempt_events=("event-1",),
        evidence=("gw0/test-attempts.jsonl#event-1",),
        failure_reason=reason,
        case_id="CASE-1",
        case_version=2,
        defect_id="BUG-1",
    )

    data = result.to_dict()
    assert data["status"] == "FAIL"
    assert data["attempt"] == 1
    assert data["attempt_id"] == "attempt-1"
    assert data["attempt_events"] == ["event-1"]
    assert data["case_version"] == 2
    assert data["defect_id"] == "BUG-1"
    assert data["failure_reason"]["code"] == "ASSERTION"


def test_richer_statuses_map_to_legacy_report_without_false_passes():
    assert legacy_report_status(ScenarioStatus.PASS) == "PASS"
    assert legacy_report_status(ScenarioStatus.FAIL) == "FAIL"
    assert legacy_report_status(ScenarioStatus.SKIP) == "SKIP"
    assert legacy_report_status(ScenarioStatus.DATA_NOT_READY) == "BLOCKED"
    assert legacy_report_status(ScenarioStatus.PARTIAL) == "BLOCKED"
    assert legacy_report_status(ScenarioStatus.ERROR) == "BLOCKED"


def _marker(*args):
    return SimpleNamespace(args=args, kwargs={})


def _item(scenario_id="1004106:S01", requirement_id="1004106", priority="p0", defect_id=None, checkpoints=()):
    markers = {
        "scenario_id": _marker(scenario_id),
        "requirement": _marker(requirement_id),
    }
    if defect_id:
        markers["defect_retest"] = _marker(defect_id)
    checkpoint_markers = [_marker(checkpoint_id) for checkpoint_id in checkpoints]

    def iter_markers(name):
        if name == "checkpoint":
            return checkpoint_markers
        return [markers[name]] if name in markers else []

    return SimpleNamespace(
        name="test_sales_order_pagination",
        originalname="test_sales_order_pagination",
        nodeid="modules/auto_test/tests/test_pagination_requirement_1004106.py::test_sales_order_pagination",
        keywords={priority} if priority else set(),
        get_closest_marker=lambda name: markers.get(name),
        iter_markers=iter_markers,
    )


class _FakeConfig:
    def __init__(self, state, context):
        self._harness_state = state
        self._execution_context = context


def test_pytest_collection_writes_a_stable_plan_and_context(tmp_path, monkeypatch):
    monkeypatch.setattr(harness_plugin, "runtime_dir", lambda kind: tmp_path / kind)
    monkeypatch.setenv("TEST_RUN_ID", "run-1")
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw0")
    context = ExecutionContext("run-1", "gw0", "test", "pytest", "chromium", "local")
    state = {
        "execution_context": context,
        "execution_plan": None,
        "structured_evidence_error": None,
        "run_id": "run-1",
    }
    config = _FakeConfig(state, context)
    item = _item()
    item.config = config
    session = SimpleNamespace(config=config, items=[item])

    harness_plugin.pytest_collection_finish(session)

    root = tmp_path / "reports" / "runs" / "run-1" / "gw0"
    plan = json.loads((root / "execution-plan.json").read_text(encoding="utf-8"))
    saved_context = json.loads((root / "execution-context.json").read_text(encoding="utf-8"))
    assert plan["scenarios"][0]["scenario_id"] == "1004106:S01"
    assert plan["scenarios"][0]["requirement_id"] == "1004106"
    assert plan["scenarios"][0]["priority"] == "P0"
    assert saved_context["worker_id"] == "gw0"
    assert state["structured_evidence_error"] is None


def test_checkpoint_recorder_rejects_undeclared_duplicate_and_raw_evidence():
    item = _item(checkpoints=("PAGE_SIZE_OPTIONS",))
    recorder = harness_plugin.ExecutionCheckpointRecorder(item)
    recorder.record("PAGE_SIZE_OPTIONS", "PASS", evidence="response-summary#event-1")
    assert recorder.rows[0]["status"] == "PASS"
    with pytest.raises(ValueError, match="only once"):
        recorder.record("PAGE_SIZE_OPTIONS", "PASS", evidence="response-summary#event-2")
    with pytest.raises(ValueError, match="not declared"):
        recorder.record("PAGE_ROW_COUNTS", "PASS", evidence="response-summary#event-3")
    with pytest.raises(ValueError, match="safe reference"):
        harness_plugin.ExecutionCheckpointRecorder(_item(checkpoints=("PAGE_SIZE_OPTIONS",))).record(
            "PAGE_SIZE_OPTIONS", "PASS", evidence="customer@example.test"
        )


def test_pytest_result_adapter_distinguishes_data_failure_from_business_assertion():
    context = ExecutionContext("run-1", "gw0", "test", "pytest", "chromium", "local")
    config = _FakeConfig({"execution_context": context}, context)
    item = _item()
    item.config = config
    item.rep_setup = SimpleNamespace(outcome="passed", failed=False, skipped=False, start=1.0, stop=1.1, duration=0.1)
    item.rep_call = SimpleNamespace(
        outcome="failed",
        failed=True,
        skipped=False,
        longrepr="[TEST DATA ISSUE] need 2000 records",
        start=1.1,
        stop=1.4,
        duration=0.3,
    )
    item.rep_teardown = SimpleNamespace(
        outcome="passed", failed=False, skipped=False, start=1.4, stop=1.5, duration=0.1
    )

    result = harness_plugin._scenario_result_for_item(item, attempt=1, attempt_events=("event-1",))

    assert result.status == ScenarioStatus.DATA_NOT_READY
    assert result.failure_reason.code == FailureCode.DATA_NOT_READY
    assert "2000" not in result.failure_reason.message
    assert result.duration_seconds == pytest.approx(0.5)


def test_record_scenario_result_appends_one_attempt_event(tmp_path, monkeypatch):
    monkeypatch.setattr(harness_plugin, "runtime_dir", lambda kind: tmp_path / kind)
    monkeypatch.setenv("TEST_RUN_ID", "run-1")
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw0")
    scenario = ScenarioPlan("1004106:S01", "1004106", "Sales order pagination", "P0")
    plan = ExecutionPlan("run-1", "test", "pytest", (scenario,), 1)
    context = ExecutionContext("run-1", "gw0", "test", "pytest", "chromium", "local")
    state = {
        "run_id": "run-1",
        "execution_plan": plan,
        "execution_context": context,
        "scenario_attempts": {"node": 2},
        "scenario_attempt_ids": {"node": "attempt-2"},
        "scenario_attempt_events": {"attempt-2": ["event-1"]},
        "scenario_results": [],
    }
    config = _FakeConfig(state, context)
    item = _item(checkpoints=("C01",))
    item.config = config
    item.nodeid = "node"
    item.rep_setup = SimpleNamespace(outcome="passed", failed=False, skipped=False, start=1.0, stop=1.1, duration=0.1)
    item.rep_call = SimpleNamespace(
        outcome="passed",
        failed=False,
        skipped=False,
        start=1.1,
        stop=1.4,
        duration=0.3,
        user_properties=[
            (
                "harness_checkpoint_results",
                json.dumps(
                    [{"checkpoint_id": "C01", "status": "PASS", "required": True, "evidence": "unit-observation"}]
                ),
            ),
            ("harness_checkpoint_outcome", "PASS"),
            ("attempt_event_id", "event-1"),
        ],
    )
    item.rep_teardown = SimpleNamespace(
        outcome="passed", failed=False, skipped=False, start=1.4, stop=1.5, duration=0.1
    )

    harness_plugin._record_scenario_result(item)

    path = tmp_path / "reports" / "runs" / "run-1" / "gw0" / "scenario-results.jsonl"
    event = json.loads(path.read_text(encoding="utf-8").strip())
    assert event["scenario_id"] == "1004106:S01"
    assert event["attempt"] == 2
    assert event["status"] == "PASS"
    assert len(state["scenario_results"]) == 1


def test_scenario_quality_gate_does_not_hide_a_failed_retry():
    scenarios = (ScenarioPlan("1004106:S01", "1004106", "Sales order pagination", "P0"),)
    plan = ExecutionPlan("run-1", "test", "pytest", scenarios, 1)
    failure = failure_reason_from_observation(
        outcome="failed", phase="call", exception_type="AssertionError", text="expected 2"
    )
    failed_attempt = ScenarioResult(
        "run-1",
        "gw0",
        "1004106:S01",
        "1004106",
        "Sales order pagination",
        ScenarioStatus.FAIL,
        1,
        "2026-12-14T00:00:00+00:00",
        "2026-12-14T00:00:01+00:00",
        1.0,
        failure_reason=failure,
    ).to_dict()
    passed_attempt = ScenarioResult(
        "run-1",
        "gw0",
        "1004106:S01",
        "1004106",
        "Sales order pagination",
        ScenarioStatus.PASS,
        2,
        "2026-12-14T00:00:02+00:00",
        "2026-12-14T00:00:03+00:00",
        1.0,
    ).to_dict()

    decision = evaluate_scenario_quality_gate(plan, [failed_attempt, passed_attempt])

    assert decision["status"] == "REQUIRES_REVIEW"
    assert decision["can_deliver"] is False


def test_scenario_quality_gate_accepts_a_complete_passing_slice():
    plan = ExecutionPlan(
        "run-1",
        "test",
        "pytest",
        (ScenarioPlan("1004106:S01", "1004106", "Sales order pagination", "P0"),),
        1,
    )
    result = ScenarioResult(
        "run-1",
        "gw0",
        "1004106:S01",
        "1004106",
        "Sales order pagination",
        ScenarioStatus.PASS,
        1,
        "2026-12-14T00:00:00+00:00",
        "2026-12-14T00:00:01+00:00",
        1.0,
    ).to_dict()

    decision = evaluate_scenario_quality_gate(plan, [result])

    assert decision["status"] == "READY_FOR_DELIVERY"
    assert decision["can_deliver"] is True


def test_collection_keeps_defect_retest_link():
    item = _item(defect_id="BUG-123")
    scenario = harness_plugin._scenario_plan_for_item(item)
    assert scenario.defect_id == "BUG-123"
    assert scenario.to_dict()["defect_id"] == "BUG-123"


def test_interrupted_run_lists_scenarios_without_results():
    scenarios = (
        ScenarioPlan("1004106:S01", "1004106", "Sales order pagination", "P0"),
        ScenarioPlan("1004106:S02", "1004106", "Platform exception pagination", "P0"),
    )
    plan = ExecutionPlan("run-1", "test", "pytest", scenarios, 2)
    context = ExecutionContext("run-1", "gw0", "test", "pytest", "chromium", "local")
    result = ScenarioResult(
        "run-1",
        "gw0",
        "1004106:S01",
        "1004106",
        "Sales order pagination",
        ScenarioStatus.PASS,
        1,
        "2026-12-14T00:00:00+00:00",
        "2026-12-14T00:00:01+00:00",
        1.0,
    ).to_dict()

    summary = build_execution_summary(plan, context, [result], 2)

    assert summary["not_executed_scenarios"] == ["1004106:S02"]
    assert summary["completed_scenarios"] == 1
    assert summary["quality_gate"]["status"] == "BLOCKED"


def test_execution_summary_requires_linked_events_and_reports_global_integrity_errors():
    scenario = ScenarioPlan("1004106:S01", "1004106", "Sales order pagination", "P0")
    plan = ExecutionPlan("run-1", "test", "pytest", (scenario,), 1)
    context = ExecutionContext("run-1", "master", "test", "pytest", "chromium", "local")

    complete = ScenarioResult(
        "run-1",
        "gw0",
        "1004106:S01",
        "1004106",
        "Sales order pagination",
        ScenarioStatus.PASS,
        1,
        "2026-12-14T00:00:00+00:00",
        "2026-12-14T00:00:01+00:00",
        1.0,
        call_observed=True,
        attempt_id="attempt-1",
        attempt_events=("event-1",),
        evidence=("gw0/test-attempts.jsonl#event-1",),
    ).to_dict()
    summary = build_execution_summary(plan, context, [complete], 0)
    assert summary["evidence_complete"] is True
    assert summary["executed_scenarios"] == 1
    assert summary["verification_state"] == "COMPLETE"
    assert summary["quality_gate"]["can_deliver"] is True

    missing_link = {**complete, "attempt_events": [], "evidence": []}
    incomplete = build_execution_summary(plan, context, [missing_link], 2)
    assert incomplete["evidence_complete"] is False
    assert incomplete["verification_state"] == "INCOMPLETE"
    assert incomplete["quality_gate"]["can_deliver"] is False

    lost_worker = build_execution_summary(plan, context, [complete], 2, worker_errors={"gw0": "worker_process_error"})
    assert lost_worker["worker_errors"] == {"gw0": "worker_process_error"}
    assert lost_worker["verification_state"] == "INCOMPLETE"
    assert lost_worker["quality_gate"]["can_deliver"] is False
