"""Phase 2 销售订单本地模拟试点，所有字段及业务条件均为模拟。"""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

from modules.auto_test.core.data_selection import (
    DataCondition,
    DataRequest,
    DataRequirementNotMet,
    DataSample,
    DataScope,
    MemorySampleSource,
    SampleRef,
)
from modules.auto_test.core.execution_auth import ExecutionAuthorizationError, check_authorization
from modules.auto_test.core.test_data_factory import EnhancedTestDataFactory as Factory
from modules.auto_test.core.test_data_lifecycle import (
    CleanupOwnershipError,
    DataOperationGrant,
    TestDataLifecycleManager as Lifecycle,
)


@pytest.fixture
def pilot():
    scope = DataScope("role-a", "permissions-1", ("W1",), ("SHOP1",))
    request = DataRequest(
        "sales_order",
        "test",
        scope,
        (
            DataCondition("warehouse", "eq", "W1"),
            DataCondition("status", "eq", "ready"),
            DataCondition("bundle_skus", "contains", "BUNDLE"),
            DataCondition("created_at", "gte", "2026-12-01"),
            DataCondition("created_at", "lte", "2026-12-31"),
        ),
        ("orders",),
        "snapshot-1",
        required_fields=("order_id",),
        minimum=2,
    )
    now = datetime.now(timezone.utc)
    samples = [
        DataSample(
            SampleRef("orders", f"private-order-{i}"),
            "sales_order",
            "test",
            scope,
            "snapshot-1",
            now + timedelta(hours=1),
            {
                "order_id": f"private-order-{i}",
                "warehouse": "W1",
                "status": "ready",
                "bundle_skus": ["BUNDLE"],
                "created_at": "2026-12-15",
            },
            visibility_verified=True,
            complete=True,
            warehouse="W1",
            store="SHOP1",
        )
        for i in range(2)
    ]
    source = MemorySampleSource("orders", samples)
    factory = Factory()
    factory.register_sample_source(source)
    return factory, source, request


def test_all_conditions_and_report_redaction(pilot):
    factory, _, request = pilot
    result = factory.require(request)
    assert result.status == "MATCH" and len(result.samples) == 2
    assert result.queries == 1 and not result.cache_hit
    report = str(result.to_report())
    for secret in ("private-order", "role-a", "SHOP1", "BUNDLE", "snapshot-1"):
        assert secret not in report
    assert factory.validate(result.samples[0].ref, request).status == "VALID"


def test_insufficient_count_never_creates(pilot, monkeypatch):
    factory, source, request = pilot
    source.samples.pop()
    create = Mock(side_effect=AssertionError("find must not create"))
    monkeypatch.setattr(factory.sample_lifecycle, "create_simulated", create)
    with pytest.raises(DataRequirementNotMet) as error:
        factory.require(request)
    assert error.value.result.status == "INSUFFICIENT_COUNT"
    assert error.value.result.missing_count == 1
    assert error.value.result.missing_fields == ()
    gap = factory.analyze_gap(error.value.result, request, {"C_ORDER": ("order_id",)})
    assert gap["preparation_steps"] == ["补充至少 1 个满足全部必要条件的样本"]
    assert gap["unverifiable_checkpoints"] == ["C_ORDER"]
    create.assert_not_called()


def test_partial_conditions_and_independent_checkpoints(pilot):
    factory, source, request = pilot
    source.samples = [replace(s, fields={**s.fields, "bundle_skus": []}) for s in source.samples]
    result = factory.find(request)
    assert result.status == "PARTIAL_MATCH" and result.missing_fields == ("bundle_skus",)
    gap = factory.analyze_gap(result, request, {"C_WAREHOUSE": ("warehouse",), "C_BUNDLE": ("bundle_skus",)})
    assert gap["continue_checkpoints"] == ["C_WAREHOUSE"]
    assert gap["unverifiable_checkpoints"] == ["C_BUNDLE"]
    assert gap["preparation_steps"] and not result.samples


def test_no_matching_conditions_is_scoped_no_match(pilot):
    factory, source, request = pilot
    source.samples = [
        replace(
            s,
            fields={
                "order_id": "x",
                "warehouse": "W2",
                "status": "other",
                "bundle_skus": [],
                "created_at": "2020-01-01",
            },
        )
        for s in source.samples
    ]
    result = factory.find(request)
    assert result.status == "NO_MATCH" and result.exhaustive
    source.samples = []
    assert factory.find(request).status == "NO_MATCH"


def test_cache_revalidates_changed_status_and_relationship(pilot):
    factory, source, request = pilot
    first = factory.require(request)
    source.samples[0] = replace(source.samples[0], fields={**source.samples[0].fields, "bundle_skus": []})
    source.samples.append(replace(first.samples[0], ref=SampleRef("orders", "replacement")))
    result = factory.require(request)
    assert result.cache_hit and result.rejections["PARTIAL_MATCH"] >= 1
    assert {s.ref.reference for s in result.samples} == {"private-order-1", "replacement"}
    assert factory.validate(first.samples[0].ref, request).status == "PARTIAL_MATCH"


def test_removed_cached_sample_reports_current_count(pilot):
    factory, source, request = pilot
    factory.require(request)
    source.samples.pop()
    result = factory.find(request)
    assert result.cache_hit and result.status == "INSUFFICIENT_COUNT"
    assert result.missing_count == 1 and result.rejections["STALE"] == 1
    assert factory.analyze_gap(result, request, {})["preparation_steps"] == ["补充至少 1 个满足全部必要条件的样本"]


@pytest.mark.parametrize("change", ["expired", "future", "version", "incomplete"])
def test_sample_validity_is_rechecked(pilot, change):
    factory, source, request = pilot
    first = factory.require(request)
    sample = source.samples[0]
    changes = {
        "expired": {"valid_until": datetime.now(timezone.utc) - timedelta(seconds=1)},
        "future": {"valid_from": datetime.now(timezone.utc) + timedelta(hours=1)},
        "version": {"data_version": "snapshot-2"},
        "incomplete": {"complete": False},
    }
    source.samples[0] = replace(sample, **changes[change])
    assert factory.validate(sample.ref, request).status == ("INCOMPLETE" if change == "incomplete" else "STALE")
    result = factory.find(request)
    assert result.status != "MATCH" and result.cache_hit
    assert first.samples[0].ref not in {s.ref for s in result.samples}


def test_environment_role_scope_and_conditions_are_isolated(pilot):
    factory, source, request = pilot
    factory.require(request)
    assert factory.find(replace(request, environment="uat")).status == "NO_MATCH"
    for scope in (
        DataScope("role-b", "permissions-1", ("W1",), ("SHOP1",)),
        DataScope("role-a", "permissions-2", ("W1",), ("SHOP1",)),
        DataScope("role-a", "permissions-1", ("W2",), ("SHOP1",)),
        DataScope("role-a", "permissions-1", ("W1",), ("SHOP2",)),
    ):
        result = factory.find(replace(request, scope=scope))
        assert result.status == "ACCESS_INSUFFICIENT" and not result.cache_hit
    changed = replace(request, required=request.required + (DataCondition("status", "eq", "shipped"),))
    assert factory.find(changed).status == "PARTIAL_MATCH"
    source.samples = [replace(s, visibility_verified=False) for s in source.samples]
    assert factory.find(request).status == "ACCESS_INSUFFICIENT"


def test_budget_timeout_and_source_unavailable(pilot, monkeypatch):
    factory, source, request = pilot
    source.samples = [
        replace(source.samples[0], ref=SampleRef("orders", f"bad-{i}"), fields={"status": "wrong"}) for i in range(25)
    ]
    result = factory.find(replace(request, max_queries=1))
    assert result.status == "BUDGET_EXHAUSTED" and not result.exhaustive
    with monkeypatch.context() as patch:
        patch.setattr(source, "fetch_page", Mock(side_effect=TimeoutError))
        assert factory.find(request).status == "TIMEOUT"
    source.available = False
    assert factory.find(request).status == "SOURCE_UNAVAILABLE"
    assert factory.validate(SampleRef("orders", "x"), request).status == "SOURCE_UNAVAILABLE"
    with pytest.raises(DataRequirementNotMet):
        factory.require(request)


def test_incomplete_visibility_cannot_prove_no_match(pilot):
    factory, source, request = pilot
    source.samples = []
    source.visibility_complete = False
    result = factory.find(request)
    assert result.status == "ACCESS_INSUFFICIENT" and not result.exhaustive


def test_source_timeout_can_fall_back_within_budget(pilot, monkeypatch):
    factory, _, request = pilot
    first = MemorySampleSource("history", [])
    monkeypatch.setattr(first, "fetch_page", Mock(side_effect=TimeoutError))
    factory.register_sample_source(first)
    result = factory.require(replace(request, sources=("history", "orders")))
    assert result.status == "MATCH" and result.queries == 2
    assert result.source_status["history"] == "TIMEOUT"


def test_readiness_records_only_safe_counts_and_preserves_other_checks(pilot):
    factory, source, request = pilot
    recorder = Mock()
    factory.require(request).record_readiness(recorder, "C_READY", evidence_ref="local:sample-readiness")
    assert recorder.record.call_args.args == ("C_READY", "PASS")
    source.available = False
    factory.find(request).record_readiness(recorder, "C_READY")
    assert recorder.record.call_args.args == ("C_READY", "BLOCKED")
    source.available = True
    source.samples = []
    factory.find(request).record_readiness(recorder, "C_READY")
    assert recorder.record.call_args.args == ("C_READY", "DATA_NOT_READY")


def test_simulated_writes_require_separate_grants_and_ownership(monkeypatch):
    monkeypatch.setattr("modules.auto_test.core.test_data_lifecycle.check_authorization", lambda: None)
    lifecycle = Lifecycle(env="test", run_id="run", worker_id="worker", tenant_id="tenant", simulation_only=True)
    grant = DataOperationGrant("test", "run", "worker", "tenant", frozenset({"create", "cleanup"}), "local")
    create, cleanup, modify = Mock(return_value="sim-1"), Mock(return_value=True), Mock()
    with pytest.raises(CleanupOwnershipError):
        lifecycle.create_simulated("order", create, cleanup, replace(grant, operations=frozenset({"create"})))
    create.assert_not_called()
    data_id = lifecycle.create_simulated("order", create, cleanup, grant)
    with pytest.raises(CleanupOwnershipError):
        lifecycle.modify_simulated("order", data_id, modify, grant)
    with pytest.raises(CleanupOwnershipError):
        lifecycle.cleanup_simulated("order", "foreign", grant)
    lifecycle.modify_simulated("order", data_id, modify, replace(grant, operations=frozenset({"modify"})))
    modify.assert_called_once_with(data_id)
    lifecycle.cleanup_simulated("order", data_id, grant)
    cleanup.assert_called_once_with(data_id)
    lifecycle.execute_cleanup()
    assert cleanup.call_count == 1 and lifecycle.db_helper is None


def test_database_fallback_requires_separate_real_grant(monkeypatch):
    monkeypatch.setattr("modules.auto_test.core.test_data_lifecycle.check_authorization", lambda: None)
    lifecycle = Lifecycle(env="test", run_id="run", worker_id="worker", tenant_id="tenant")
    lifecycle.db_helper = Mock()
    target = {"type": "order", "id": "sim-1", "run_id": "run", "worker_id": "worker", "tenant_id": "tenant"}
    with pytest.raises(CleanupOwnershipError):
        lifecycle._db_fallback_cleanup(target)
    lifecycle.db_helper.connect.assert_not_called()
    grant = DataOperationGrant("test", "run", "worker", "tenant", frozenset({"db_fallback"}), "local", False)
    lifecycle.db_fallback_grant = grant
    with pytest.raises(CleanupOwnershipError):
        lifecycle._db_fallback_cleanup({**target, "run_id": "other"})
    lifecycle.db_helper.connect.assert_not_called()


def test_authorization_is_rechecked_after_revocation(pilot, monkeypatch):
    factory, source, request = pilot
    source.simulation = False  # 仍使用内存来源验证授权分支。
    monkeypatch.setenv("AUTO_TEST_AUTHORIZED", "true")
    lifecycle = Lifecycle("test", run_id="r", worker_id="w", tenant_id="t")
    factory._sample_lifecycle = lifecycle
    with pytest.raises(CleanupOwnershipError):
        factory.require(request)
    lifecycle.operation_grants["read:orders"] = DataOperationGrant(
        "test", "r", "other-worker", "t", frozenset({"read"}), "local", False
    )
    with pytest.raises(CleanupOwnershipError):
        factory.validate(source.samples[0].ref, request)
    lifecycle.operation_grants["read:orders"] = DataOperationGrant(
        "test", "r", "w", "t", frozenset({"read"}), "local", False
    )
    check_authorization()
    factory.require(request)
    monkeypatch.delenv("AUTO_TEST_AUTHORIZED")
    with pytest.raises(ExecutionAuthorizationError):
        factory.require(request)
    with pytest.raises(ExecutionAuthorizationError):
        factory.validate(source.samples[0].ref, request)


def test_optional_conditions_rank_without_relaxing_required(pilot):
    factory, source, request = pilot
    source.samples[1] = replace(source.samples[1], fields={**source.samples[1].fields, "priority": "high"})
    request = replace(request, minimum=1, optional=(DataCondition("priority", "eq", "high"),))
    result = factory.require(request)
    assert result.samples[0].ref == source.samples[1].ref
    source.samples[1] = replace(source.samples[1], fields={**source.samples[1].fields, "status": "wrong"})
    assert factory.validate(source.samples[1].ref, request).status == "PARTIAL_MATCH"


def test_setup_and_cleanup_require_distinct_owned_grants(monkeypatch, tmp_path):
    monkeypatch.setattr("modules.auto_test.core.test_data_lifecycle.check_authorization", lambda: None)
    monkeypatch.setattr(
        "modules.auto_test.core.test_data_lifecycle._cleanup_failure_path",
        lambda *args: tmp_path / "cleanup-failures.jsonl",
    )
    lifecycle = Lifecycle(env="test", run_id="run", worker_id="worker", tenant_id="tenant", simulation_only=True)
    target = {
        "type": "order",
        "id": "sim-1",
        "run_id": "run",
        "worker_id": "worker",
        "tenant_id": "tenant",
        "environment": "test",
    }
    create = Mock()
    lifecycle.register_setup_task(create, operation_target=target)
    with pytest.raises(CleanupOwnershipError):
        lifecycle.execute_setup()
    create.assert_not_called()
    grant = DataOperationGrant("test", "run", "worker", "tenant", frozenset({"create"}), "local")
    lifecycle.operation_grants["create"] = grant
    lifecycle.execute_setup()
    create.assert_called_once()
    cleanup = Mock()
    with pytest.raises(CleanupOwnershipError, match="未登记"):
        lifecycle.register_cleanup_task(cleanup, data_type="order", data_id="sim-1")
    cleanup.assert_not_called()


def test_existing_failure_and_later_data_shortage_remain_blocked(pilot, tmp_path):
    from tools.requirement_history import restore
    from tools.run_regression import _cumulative_requirement_gate

    factory, source, request = pilot
    workspace = tmp_path / "workspace"
    (workspace / "需求/2026/12_模拟").mkdir(parents=True)
    reports = tmp_path / ".runtime/reports"
    reports.mkdir(parents=True)
    name = "requirement_12_pilot.json"
    (reports / name).write_text("{}", encoding="utf-8")
    scenes = [{"id": "S1", "signature": "sim", "priority": "P0", "fields": {}}]
    for index, state in enumerate(("失败", "数据不足")):
        if index:
            source.samples.clear()
            result = factory.find(request)
            assert result.status == "NO_MATCH"
        row = {"场景": "S1", "结果": state, "方式": "自动化", "摘要": "模拟", "依据": [name], "下一步": "核实样本"}
        ledger = restore(
            workspace,
            "12",
            [],
            scenes,
            {
                "需求": "12",
                "环境": "test",
                "时间": f"2026-12-16 09:00:0{index}",
                "轮次": str(index),
                "明细": [row],
            },
        )
    assert ledger["未关闭"] == 1 and ledger["未解决失败"][0]["原始失败"]["结果"] == "失败"
    gate, _, _ = _cumulative_requirement_gate(
        {"requirement_id": "12", "scenarios": [{"scenario_id": "S1", "priority": "P0"}]},
        {"测试档案": ledger},
        "test",
        tmp_path,
        "sim-version",
    )
    assert not gate["can_deliver"]
    assert any(issue["code"] == "UNRESOLVED_FAILURES" for issue in gate["blocking_issues"])
