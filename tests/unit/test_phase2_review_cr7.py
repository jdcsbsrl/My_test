"""Phase 2 第七轮审核的本地反向契约。"""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

from modules.auto_test.core.data_selection import DataCondition, SampleRef
from modules.auto_test.core.execution_auth import ExecutionAuthorizationError, check_authorization
from modules.auto_test.core.test_data_lifecycle import (
    CleanupFailureError,
    CleanupOwnershipError,
    DataOperationGrant,
    TestDataLifecycleManager as Lifecycle,
)
from tests.unit.test_data_selection import pilot as _pilot


@pytest.fixture
def pilot():
    return _pilot.__wrapped__()


@pytest.mark.parametrize(
    "value,allowed",
    [
        ("true", True),
        ("false", False),
        ("0", False),
        ("unknown", False),
        ("", False),
        (None, False),
    ],
    ids=["R01", "R02", "R03", "R04", "empty", "unset"],
)
def test_authorization_values(monkeypatch, value, allowed):
    if value is None:
        monkeypatch.delenv("AUTO_TEST_AUTHORIZED", raising=False)
    else:
        monkeypatch.setenv("AUTO_TEST_AUTHORIZED", value)
    if allowed:
        check_authorization()
    else:
        with pytest.raises(ExecutionAuthorizationError):
            check_authorization()


def test_R05_R06_revocation_and_separate_operation(monkeypatch):
    monkeypatch.setenv("AUTO_TEST_AUTHORIZED", "true")
    check_authorization()
    manager = Lifecycle("test", run_id="r", worker_id="w", tenant_id="t", simulation_only=True)
    grant = DataOperationGrant("test", "r", "w", "t", frozenset({"create", "cleanup"}), "local")
    monkeypatch.setenv("AUTO_TEST_AUTHORIZED", "false")
    with pytest.raises(ExecutionAuthorizationError):
        manager.create_simulated("order", Mock(), Mock(), grant)
    monkeypatch.setenv("AUTO_TEST_AUTHORIZED", "true")
    with pytest.raises(CleanupOwnershipError):
        manager.create_simulated("order", Mock(), Mock(), replace(grant, operations=frozenset({"create"})))


@pytest.fixture
def lifecycle(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTO_TEST_AUTHORIZED", "true")
    monkeypatch.setattr(
        "modules.auto_test.core.test_data_lifecycle._cleanup_failure_path", lambda *args: tmp_path / "cleanup.jsonl"
    )
    manager = Lifecycle("test", run_id="r", worker_id="w", tenant_id="t")
    manager.operation_grants["cleanup"] = DataOperationGrant(
        "test", "r", "w", "t", frozenset({"cleanup"}), "local", False
    )
    return manager


def register(manager, callback):
    manager.register_created_data(
        "order", "1", callback, owner_run_id="r", owner_worker_id="w", owner_tenant_id="t", owner_environment="test"
    )


def test_R07_R08_unregistered_cannot_claim_ownership(lifecycle):
    callback = Mock()
    with pytest.raises(CleanupOwnershipError):
        lifecycle.register_cleanup_task(
            callback, data_type="order", data_id="1", owner_run_id="r", owner_worker_id="w", owner_tenant_id="t"
        )
    with pytest.raises(CleanupOwnershipError):
        lifecycle.register_created_data("order", "1", callback)
    callback.assert_not_called()


@pytest.mark.parametrize(
    "field,value",
    [
        ("owner_run_id", "other"),
        ("owner_worker_id", "other"),
        ("owner_tenant_id", "other"),
        ("owner_environment", "uat"),
    ],
    ids=["R10", "R11-worker", "R11-tenant", "environment"],
)
def test_foreign_registration_rejected(lifecycle, field, value):
    owner = dict(owner_run_id="r", owner_worker_id="w", owner_tenant_id="t", owner_environment="test")
    owner[field] = value
    with pytest.raises(CleanupOwnershipError):
        lifecycle.register_created_data("order", "1", Mock(), **owner)


def test_R09_R12_registered_task_executes_once(lifecycle):
    callback = Mock(return_value=True)
    register(lifecycle, callback)
    lifecycle.register_cleanup_task(callback, data_type="order", data_id="1")
    lifecycle.execute_cleanup()
    lifecycle.execute_cleanup()
    callback.assert_called_once()
    with pytest.raises(CleanupOwnershipError):
        register(lifecycle, callback)


def test_R13_failure_retried_on_next_call_with_audit(lifecycle, tmp_path):
    callback = Mock(side_effect=[RuntimeError("failed"), True])
    register(lifecycle, callback)
    with pytest.raises(CleanupFailureError):
        lifecycle.execute_cleanup()
    lifecycle.execute_cleanup()
    lifecycle.execute_cleanup()
    assert callback.call_count == 2
    assert len(lifecycle.cleanup_failures) == 1
    assert (tmp_path / "cleanup.jsonl").exists()


def test_R14_R15_fallback_requires_grant_and_registered_target(lifecycle):
    callback, fallback = Mock(side_effect=RuntimeError()), Mock()
    register(lifecycle, Mock())
    lifecycle.register_cleanup_task(callback, fallback=fallback, bind_target=True, data_type="order", data_id="1")
    with pytest.raises(CleanupFailureError):
        lifecycle.execute_cleanup()
    fallback.assert_not_called()
    lifecycle.db_fallback_grant = DataOperationGrant("test", "r", "w", "t", frozenset({"db_fallback"}), "local", False)
    lifecycle.db_helper = Mock()
    target = dict(type="order", id="foreign", run_id="r", worker_id="w", tenant_id="t", environment="test")
    with pytest.raises(CleanupOwnershipError):
        lifecycle._db_fallback_cleanup(target)
    lifecycle.db_helper.connect.assert_not_called()


@pytest.mark.parametrize(
    "mode,extra,budget,expected",
    [
        ("page", False, 10, "INSUFFICIENT_COUNT"),
        ("cache", False, 10, "INSUFFICIENT_COUNT"),
        ("page", True, 10, "MATCH"),
        ("page", True, 2, "BUDGET_EXHAUSTED"),
        ("stable", False, 10, "MATCH"),
    ],
    ids=["R16", "R17", "R18", "R20", "R21"],
)
def test_expiration_during_lookup(pilot, monkeypatch, mode, extra, budget, expected):
    factory, source, request = pilot
    base = datetime.now(timezone.utc)
    clock = [base]
    monkeypatch.setattr("modules.auto_test.core.data_selection._now", lambda: clock[0])
    source.samples[0] = replace(source.samples[0], valid_until=base + timedelta(seconds=1))
    if extra:
        source.samples.append(replace(source.samples[1], ref=SampleRef("orders", "replacement")))
    request = replace(request, max_queries=budget)
    if mode == "cache":
        factory.require(request)
        original = source.fetch_sample

        def fetch(req, ref, deadline):
            if ref.endswith("1"):
                clock[0] = base + timedelta(seconds=2)
            return original(req, ref, deadline)

        monkeypatch.setattr(source, "fetch_sample", fetch)
    elif mode == "page":
        original = source.fetch_page

        def page(req, cursor, limit, deadline):
            if cursor:
                clock[0] = base + timedelta(seconds=2)
            return original(req, cursor, min(limit, 1), deadline)

        monkeypatch.setattr(source, "fetch_page", page)
    result = factory.find(request)
    assert result.status == expected
    if mode != "stable":
        assert result.rejections["STALE"] >= 1
        assert source.samples[0].ref not in {s.ref for s in result.samples}
    if expected == "MATCH":
        assert len({s.ref for s in result.samples}) == request.minimum


def test_R19_expired_without_replacement(pilot, monkeypatch):
    factory, source, request = pilot
    base = datetime.now(timezone.utc)
    clock = [base]
    monkeypatch.setattr("modules.auto_test.core.data_selection._now", lambda: clock[0])
    source.samples[0] = replace(source.samples[0], valid_until=base + timedelta(seconds=1))
    original = source.fetch_page

    def page(req, cursor, limit, deadline):
        if cursor:
            clock[0] = base + timedelta(seconds=2)
        return original(req, cursor, min(limit, 1), deadline)

    monkeypatch.setattr(source, "fetch_page", page)
    result = factory.find(request)
    assert result.status != "MATCH" and result.missing_count == 1
    assert result.rejections["STALE"] == 1


@pytest.mark.parametrize(
    "incomplete,multiple", [(False, False), (False, True), (True, False)], ids=["R22", "R23", "R24"]
)
def test_gap_requires_verified_conditions(pilot, incomplete, multiple):
    factory, source, request = pilot
    request = replace(request, required_fields=(*request.required_fields, "status"))
    if multiple:
        request = replace(request, required=(*request.required, DataCondition("status", "eq", "shipped")))
    source.samples = [
        replace(
            s,
            fields={**s.fields, "status": "ready" if multiple else "cancelled"},
            complete=not incomplete,
            verified_fields=frozenset({"warehouse"}),
        )
        for s in source.samples
    ]
    result = factory.find(request)
    gap = factory.analyze_gap(result, request, {"C_STATUS": ("status",), "C_WAREHOUSE": ("warehouse",)})
    assert "status" in result.missing_fields
    assert gap["continue_checkpoints"] == ["C_WAREHOUSE"]
    assert gap["unverifiable_checkpoints"] == ["C_STATUS"]


def test_R25_R26_partial_independent_evidence(pilot):
    factory, source, request = pilot
    source.samples = [replace(s, complete=False, verified_fields=frozenset({"warehouse"})) for s in source.samples]
    result = factory.find(request)
    gap = factory.analyze_gap(result, request, {"C_WAREHOUSE": ("warehouse",), "C_BUNDLE": ("bundle_skus",)})
    assert result.status != "MATCH"
    assert gap["continue_checkpoints"] == ["C_WAREHOUSE"]
    assert gap["unverifiable_checkpoints"] == ["C_BUNDLE"]
    assert "bundle_skus" in result.missing_fields
