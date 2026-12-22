"""Phase 2 第八轮复审的本地授权和清理绑定反向测试。"""

from dataclasses import replace
from unittest.mock import Mock

import pytest

from modules.auto_test.core.execution_auth import ExecutionAuthorizationError
from modules.auto_test.core.test_data_lifecycle import (
    CleanupFailureError,
    CleanupOwnershipError,
    DataOperationGrant,
    TestDataLifecycleManager as Lifecycle,
)
from tests.unit.test_data_selection import pilot as _pilot


@pytest.fixture
def source_access(monkeypatch):
    factory, source, request = _pilot.__wrapped__()
    monkeypatch.setenv("AUTO_TEST_AUTHORIZED", "true")
    manager = Lifecycle("test", run_id="r", worker_id="w", tenant_id="t")
    manager.operation_grants["read:orders"] = DataOperationGrant(
        "test", "r", "w", "t", frozenset({"read"}), "local", False
    )
    factory._sample_lifecycle = manager
    source.simulation = False
    return factory, source, request, manager


@pytest.mark.parametrize("change", ["base", "grant", "tenant", "none", "late"], ids=["R27", "R28", "R29", "R30", "R32"])
def test_paged_read_rechecks_authorization(source_access, monkeypatch, change):
    factory, source, request, manager = source_access
    original = source.fetch_page
    calls = []

    def page(req, cursor, limit, deadline):
        calls.append(cursor)
        if (not cursor and change == "base") or (cursor and change == "late"):
            monkeypatch.setenv("AUTO_TEST_AUTHORIZED", "false")
        if not cursor and change == "grant":
            manager.operation_grants.pop("read:orders")
        if not cursor and change == "tenant":
            manager.operation_grants["read:orders"] = replace(
                manager.operation_grants["read:orders"], tenant_id="other"
            )
        return original(req, cursor, min(limit, 1), deadline)

    monkeypatch.setattr(source, "fetch_page", page)
    if change == "none":
        assert factory.require(request).status == "MATCH"
        assert calls == [None, "1"]
    else:
        with pytest.raises((ExecutionAuthorizationError, CleanupOwnershipError)):
            factory.find(request)
        assert calls == ([None, "1"] if change == "late" else [None])


def test_R31_revocation_during_cache_revalidation_prevents_search(source_access, monkeypatch):
    factory, source, request, manager = source_access
    factory.require(request)
    original = source.fetch_sample
    reads = []

    def fetch(req, ref, deadline):
        reads.append(ref)
        manager.operation_grants.pop("read:orders")
        return original(req, ref, deadline)

    page = Mock(side_effect=AssertionError("no further pages"))
    monkeypatch.setattr(source, "fetch_sample", fetch)
    monkeypatch.setattr(source, "fetch_page", page)
    with pytest.raises(CleanupOwnershipError):
        factory.find(request)
    assert len(reads) == 1
    page.assert_not_called()


@pytest.mark.parametrize("mode", ["page", "cache", "validate"])
@pytest.mark.parametrize("error", [TimeoutError, OSError])
def test_read_errors_do_not_hide_revoked_authorization(source_access, monkeypatch, mode, error):
    factory, source, request, manager = source_access
    if mode == "cache":
        factory.require(request)

    def fail(*args):
        manager.operation_grants.pop("read:orders")
        raise error("simulated source failure")

    monkeypatch.setattr(source, "fetch_page" if mode == "page" else "fetch_sample", fail)
    with pytest.raises(CleanupOwnershipError):
        if mode == "validate":
            factory.validate(source.samples[0].ref, request)
        else:
            factory.find(request)


@pytest.fixture
def cleanup_manager(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTO_TEST_AUTHORIZED", "true")
    monkeypatch.setattr(
        "modules.auto_test.core.test_data_lifecycle._cleanup_failure_path", lambda *args: tmp_path / "failures.jsonl"
    )
    manager = Lifecycle("test", run_id="r", worker_id="w", tenant_id="t")
    manager.operation_grants["cleanup"] = DataOperationGrant(
        "test", "r", "w", "t", frozenset({"cleanup"}), "local", False
    )
    return manager


def register(manager, target, callback):
    manager.register_created_data(
        "order", target, callback, owner_run_id="r", owner_worker_id="w", owner_tenant_id="t", owner_environment="test"
    )


@pytest.mark.parametrize("args,kwargs", [(("B",), {}), ((), {"target_id": "B"})], ids=["R33", "R34"])
def test_reject_caller_supplied_target(cleanup_manager, args, kwargs):
    callback = Mock()
    register(cleanup_manager, "A", callback)
    with pytest.raises(CleanupOwnershipError):
        cleanup_manager.register_cleanup_task(
            callback, *args, data_type="order", data_id="A", bind_target=True, **kwargs
        )
    callback.assert_not_called()
    assert [r["id"] for r in cleanup_manager._created_data] == ["A"]


def test_R35_R39_bound_target_and_idempotence(cleanup_manager):
    register(cleanup_manager, "A", Mock())
    callback = Mock(return_value=True)
    cleanup_manager.register_cleanup_task(callback, data_type="order", data_id="A", bind_target=True)
    cleanup_manager.execute_cleanup()
    cleanup_manager.execute_cleanup()
    callback.assert_called_once_with("A")
    assert not cleanup_manager._created_data


def test_R36_both_registered_does_not_allow_mismatch(cleanup_manager):
    callback = Mock()
    for target in ("A", "B"):
        register(cleanup_manager, target, Mock())
    with pytest.raises(CleanupOwnershipError):
        cleanup_manager.register_cleanup_task(callback, "B", data_type="order", data_id="A", bind_target=True)
    callback.assert_not_called()
    assert len(cleanup_manager._created_data) == 2


def test_R37_fallback_cannot_change_bound_target(cleanup_manager):
    for target in ("A", "B"):
        register(cleanup_manager, target, Mock())
    cleanup_manager.db_fallback_grant = DataOperationGrant(
        "test", "r", "w", "t", frozenset({"db_fallback"}), "local", False
    )
    fallback = Mock()

    def failing_api(target):
        assert target == "A"
        cleanup_manager._cleanup_tasks[0]["id"] = "B"
        raise RuntimeError("API failed")

    cleanup_manager.register_cleanup_task(
        failing_api, fallback=fallback, bind_target=True, data_type="order", data_id="A"
    )
    with pytest.raises(CleanupFailureError):
        cleanup_manager.execute_cleanup()
    fallback.assert_not_called()
    assert {r["id"] for r in cleanup_manager._created_data} == {"A"}
    assert ("order", "A") not in cleanup_manager._retired_targets


def test_R38_invalid_binding_keeps_original_pending(cleanup_manager):
    callback = Mock()
    register(cleanup_manager, "A", callback)
    cleanup_manager.register_cleanup_task(callback, data_type="order", data_id="A")
    cleanup_manager._cleanup_tasks[0]["id"] = "B"
    with pytest.raises(CleanupFailureError):
        cleanup_manager.execute_cleanup()
    callback.assert_not_called()
    assert [r["id"] for r in cleanup_manager._created_data] == ["A"]
    assert not cleanup_manager._retired_targets


def test_R40_only_registered_no_argument_callback_is_trusted(cleanup_manager):
    trusted, other = Mock(), Mock()
    register(cleanup_manager, "A", trusted)
    with pytest.raises(CleanupOwnershipError):
        cleanup_manager.register_cleanup_task(other, data_type="order", data_id="A")
    cleanup_manager.register_cleanup_task(trusted, data_type="order", data_id="A")
    cleanup_manager.execute_cleanup()
    trusted.assert_called_once_with()
    other.assert_not_called()
