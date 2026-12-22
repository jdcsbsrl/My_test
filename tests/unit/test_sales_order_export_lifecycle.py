"""D01–D25: isolated sales export task and workbook contracts."""

import json
from contextlib import contextmanager
from dataclasses import replace
from io import BytesIO
from unittest.mock import Mock

import pytest
from openpyxl import Workbook

from modules.auto_test.core.sales_order_export_lifecycle import (
    DownloadedExport,
    SalesExportRun,
    SalesExportScope,
    authorize_sales_export_creation,
    authorize_sales_export_read,
    load_sales_export_grants,
    run_sales_export,
)
from modules.auto_test.core.execution_models import ExecutionContext
from modules.auto_test.core.test_data_lifecycle import DataOperationGrant, TestDataLifecycleManager as LifecycleManager


@pytest.fixture
def make_run(monkeypatch):
    def make(run_id="run", worker="master", tenant="tenant", env="test", simulation=True):
        monkeypatch.setenv("TEST_RUN_ID", run_id)
        monkeypatch.setenv("PYTEST_XDIST_WORKER", worker)
        for key in ("TEST_TENANT_ID", "AUTO_TEST_TENANT_ID", "TENANT_ID"):
            monkeypatch.setenv(key, tenant)
        context = ExecutionContext(run_id, worker, env, "pytest", "chromium", "local", simulation=simulation)
        return SalesExportRun.from_harness(context)

    return make


@pytest.fixture
def workbook_bytes():
    book = Workbook()
    book.active.append(["synthetic_order", "quantity"])
    book.active.append(["local-1", 2])
    output = BytesIO()
    book.save(output)
    return output.getvalue()


class Simulation:
    def __init__(self, content):
        self.content = content
        self.scope = SalesExportScope("test", "user-1", "sales", {"store": "local"}, "unique-run", "run-1")
        self.old = self.task("old", createTime="2099-01-01")
        self.snapshots = [[self.old, self.task("new")]]
        self.response = {"code": 200, "data": {"taskId": "new"}}
        self.create_error = self.list_error = self.download_error = None
        self.created = self.polls = self.downloads = 0
        self.download_id = "new"
        self.content_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        self.download_contents = []

    def task(self, identity, **changes):
        return {
            "id": identity,
            "taskName": "unique-run",
            "createBy": "user-1",
            "exportType": "sales",
            "taskConditions": json.dumps({"store": "local"}),
            "status": "1",
            "fileUrl": "local-file",
            **changes,
        }

    def create(self):
        self.created += 1
        if self.create_error:
            raise self.create_error
        return self.response

    def fetch(self, number, size):
        if self.list_error:
            raise self.list_error
        if not self.created:
            rows = [self.old]
        else:
            if number == 1:
                self.polls += 1
            rows = self.snapshots[min(self.polls - 1, len(self.snapshots) - 1)]
        return {"code": 200, "total": len(rows), "rows": rows[(number - 1) * size : number * size]}

    def download(self, task):
        self.downloads += 1
        if self.download_error:
            raise self.download_error
        content = self.download_contents.pop(0) if self.download_contents else self.content
        return DownloadedExport(self.download_id, content, self.content_type)

    def run(self, **kwargs):
        return run_sales_export(
            self.scope,
            authorize_create=lambda: None,
            create=self.create,
            authorize_read=lambda: None,
            fetch_page=self.fetch,
            download=self.download,
            page_size=2,
            max_pages=4,
            max_polls=3,
            poll_seconds=0,
            sleep=lambda _: None,
            status_map={"0": "processing", "1": "success", "2": "failed"},
            **kwargs,
        )


@pytest.fixture
def simulation(workbook_bytes, tmp_path, monkeypatch):
    monkeypatch.setattr("modules.auto_test.core.sales_order_export_lifecycle.runtime_dir", lambda _: tmp_path)
    return Simulation(workbook_bytes)


@pytest.mark.parametrize(
    "case,status,reason",
    [
        ("D01", "PASS", "task_file_verified"),
        ("D02", "PASS", "task_file_verified"),
        ("D03", "PARTIAL", "ambiguous_task"),
        ("D04", "PASS", "task_file_verified"),
        ("D05", "PARTIAL", "poll_budget_exhausted"),
        ("D06", "PASS", "task_file_verified"),
        ("D07", "PARTIAL", "poll_budget_exhausted"),
        ("D08", "PARTIAL", "ambiguous_task"),
        ("D09", "PASS", "task_file_verified"),
        ("D10", "PARTIAL", "poll_budget_exhausted"),
        ("D11", "PASS", "task_file_verified"),
        ("D12", "FAIL", "task_failed"),
        ("D13", "PARTIAL", "poll_budget_exhausted"),
        ("D14", "PARTIAL", "poll_budget_exhausted"),
        ("D15", "BLOCKED", "download_permission_denied"),
        ("D16", "FAIL", "task_failed"),
        ("D17", "PASS", "task_file_verified"),
        ("D18", "PARTIAL", "not_xlsx"),
        ("D19", "PARTIAL", "corrupt_xlsx"),
        ("D20", "PARTIAL", "not_xlsx"),
        ("D21", "PARTIAL", "not_xlsx"),
        ("D22", "PASS", "task_file_verified"),
        ("D23", "PARTIAL", "file_task_mismatch"),
        ("D24", "PASS", "task_file_verified"),
    ],
)
def test_export_contract_cases(simulation, tmp_path, case, status, reason):
    sim = simulation
    new = sim.task("new")
    if case not in {"D01", "D17", "D18", "D19", "D20", "D21", "D23", "D24"}:
        sim.response = {"code": 200}
    if case in {"D03", "D08"}:
        sim.snapshots = [[sim.old, new, sim.task("other")]]
    elif case == "D04":
        sim.snapshots = [[sim.task("other", createBy="user-2"), new]]
    elif case == "D05":
        sim.snapshots = [[sim.task("new", taskConditions={"store": "other"})]]
    elif case == "D06":
        sim.snapshots = [[sim.old, new]]
    elif case == "D07":
        sim.snapshots = [[sim.old, new, new]]
    elif case in {"D09", "D10"}:
        sim.create_error = TimeoutError()
        if case == "D10":
            sim.snapshots = [[sim.old]]
    elif case == "D11":
        sim.snapshots = [[sim.task("new", status="0")], [new]]
    elif case in {"D12", "D16"}:
        sim.snapshots = [[sim.task("new", status="2")]]
    elif case == "D13":
        sim.snapshots = [[sim.task("new", status="0")]]
    elif case == "D14":
        sim.snapshots = [[sim.task("new", fileUrl=None)]]
    elif case == "D15":
        sim.download_error = PermissionError()
    elif case == "D18":
        sim.content = b""
    elif case == "D19":
        sim.content = sim.content[:40]
    elif case == "D20":
        sim.content, sim.content_type = b"<html>login</html>", "text/html"
    elif case == "D21":
        sim.content, sim.content_type = b'{"error":"denied"}', "application/json"
    elif case == "D22":
        (tmp_path / "same.xlsx").write_bytes(b"old-file")
    elif case == "D23":
        sim.download_id = "old"
    elif case == "D24":
        sim.download_contents = [b"PK\x03\x04truncated", sim.content]
    outcome = sim.run()
    assert (outcome.status, outcome.reason) == (status, reason)
    assert sim.created == 1
    if status == "PASS":
        assert outcome.artifact.is_file() and len(outcome.sha256) == 64
        assert outcome.task_id == "new"
    else:
        assert outcome.artifact is None
    if case == "D16":
        assert sim.polls == 1 and sim.downloads == 0
    if case == "D22":
        assert (tmp_path / "same.xlsx").read_bytes() == b"old-file"
        assert outcome.artifact.name != "same.xlsx"
    if case == "D24":
        assert sim.downloads == 2


def test_d25_creation_grant_and_revocation(simulation, monkeypatch, make_run):
    monkeypatch.setenv("AUTO_TEST_AUTHORIZED", "true")
    manager = LifecycleManager("test", run_id="run-1", worker_id="master", tenant_id="tenant", simulation_only=True)
    operation = "create:export:sales_order"
    grant = DataOperationGrant("test", "run-1", "master", "tenant", frozenset({operation}), "local", True)
    run = make_run("run-1")
    with pytest.raises(PermissionError):
        authorize_sales_export_creation(manager, run)
    manager.operation_grants[operation] = grant
    authorize_sales_export_creation(manager, run)
    monkeypatch.setenv("AUTO_TEST_AUTHORIZED", "false")
    with pytest.raises(PermissionError):
        authorize_sales_export_creation(manager, run)
    assert simulation.created == 0


def test_d15_list_permission_and_d24_download_failure_do_not_create_twice(simulation):
    simulation.list_error = PermissionError()
    assert simulation.run().status == "BLOCKED" and simulation.created == 0
    simulation.list_error = None
    simulation.download_error = OSError()
    result = simulation.run()
    assert result.status == "PARTIAL" and simulation.created == 1 and simulation.downloads == 3


def test_d05_template_mismatch_is_not_associated(simulation):
    simulation.scope = replace(simulation.scope, template_fields={"templateId": "T1"})
    simulation.snapshots = [[simulation.task("new", templateId="T2")]]
    result = simulation.run()
    assert result.status == "PARTIAL" and "task_associated" not in result.events


def test_read_revocation_prevents_download(simulation):
    def authorize_read():
        if simulation.polls:
            raise PermissionError()

    result = run_sales_export(
        simulation.scope,
        authorize_create=lambda: None,
        authorize_read=authorize_read,
        create=simulation.create,
        fetch_page=simulation.fetch,
        download=simulation.download,
        page_size=2,
        poll_seconds=0,
    )
    assert result.status == "BLOCKED" and simulation.created == 1 and simulation.downloads == 0


def test_query_budget_includes_baseline_and_polls(simulation):
    simulation.snapshots = [[simulation.task("new", status="0")]]
    result = simulation.run(max_queries=2)
    assert result.status == "PARTIAL" and result.reason == "query_budget_exhausted"
    assert simulation.created == 1 and simulation.polls == 1


def test_application_permission_code_is_blocked(simulation):
    result = run_sales_export(
        simulation.scope,
        authorize_create=lambda: None,
        authorize_read=lambda: None,
        create=simulation.create,
        fetch_page=lambda *_: {"code": 403},
        download=simulation.download,
    )
    assert result.status == "BLOCKED" and simulation.created == 0


@pytest.mark.parametrize("state", ["cancelled", "expired"])
def test_only_confirmed_status_mapping_classifies_terminal_states(simulation, state):
    simulation.snapshots = [[simulation.task("new", status=state)]]
    result = run_sales_export(
        simulation.scope,
        authorize_create=lambda: None,
        authorize_read=lambda: None,
        create=simulation.create,
        fetch_page=simulation.fetch,
        download=simulation.download,
        status_map={state: state},
        poll_seconds=0,
    )
    assert result.status == "PARTIAL" and result.reason == "task_" + state
    assert simulation.downloads == 0


@pytest.mark.parametrize(
    "field,value", [("environment", "uat"), ("run_id", "other"), ("worker_id", "other"), ("tenant_id", "other")]
)
def test_d25_creation_grant_scope_must_match(monkeypatch, make_run, field, value):
    monkeypatch.setenv("AUTO_TEST_AUTHORIZED", "true")
    manager = LifecycleManager("test", run_id="run", worker_id="worker", tenant_id="tenant", simulation_only=True)
    operation = "create:export:sales_order"
    grant = DataOperationGrant("test", "run", "worker", "tenant", frozenset({operation}), "local", True)
    manager.operation_grants[operation] = replace(grant, **{field: value})
    with pytest.raises(PermissionError):
        authorize_sales_export_creation(manager, make_run(worker="worker"))


@pytest.mark.parametrize("case", ["D30", "D31", "D32-env", "D32-tenant", "D33", "D34"])
def test_current_harness_identity_is_required(monkeypatch, make_run, case):
    monkeypatch.setenv("AUTO_TEST_AUTHORIZED", "true")
    run = make_run("current", simulation=False)
    manager = LifecycleManager("test", run_id="current", worker_id="master", tenant_id="tenant")
    if case in {"D30", "D33"}:
        manager.run_id = "old-run"
    if case in {"D31", "D33"}:
        manager.worker_id = "other"
    if case == "D32-env":
        manager.env = "uat"
    if case == "D32-tenant":
        manager.tenant_id = "other"
    for key, action in (
        ("create:export:sales_order", "create:export:sales_order"),
        ("read:sales_order_export_tasks", "read"),
    ):
        manager.operation_grants[key] = DataOperationGrant(
            manager.env, manager.run_id, manager.worker_id, manager.tenant_id, frozenset({action}), "local", False
        )
    for authorize in (authorize_sales_export_creation, authorize_sales_export_read):
        if case == "D34":
            authorize(manager, run)
        else:
            with pytest.raises(PermissionError):
                authorize(manager, run)


def test_runtime_tenant_and_worker_revocation(monkeypatch, make_run):
    monkeypatch.setenv("AUTO_TEST_AUTHORIZED", "true")
    run = make_run()
    manager = LifecycleManager("test", run_id="run", worker_id="master", tenant_id="tenant", simulation_only=True)
    manager.operation_grants["create:export:sales_order"] = DataOperationGrant(
        "test", "run", "master", "tenant", frozenset({"create:export:sales_order"}), "local", True
    )
    monkeypatch.setenv("TEST_TENANT_ID", "other")
    with pytest.raises(PermissionError):
        authorize_sales_export_creation(manager, run)
    monkeypatch.setenv("TEST_TENANT_ID", "tenant")
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "other")
    with pytest.raises(PermissionError):
        authorize_sales_export_creation(manager, run)


@pytest.mark.parametrize("code", [401, 403, "401", "403"])
def test_d41_d43_permission_response_prevents_association_and_download(simulation, code):
    simulation.response = {"code": code}
    result = simulation.run()
    assert result.status == "BLOCKED" and result.reason == "creation_permission_denied"
    assert simulation.created == 1 and simulation.polls == 0 and simulation.downloads == 0
    assert "task_associated" not in result.events


@pytest.mark.parametrize("code", [False, True])
def test_d44_boolean_response_is_invalid(simulation, code):
    simulation.response = {"code": code}
    result = simulation.run()
    assert result.status == "PARTIAL" and result.reason == "invalid_creation_code"
    assert simulation.created == 1 and simulation.polls == 0 and simulation.downloads == 0


@pytest.mark.parametrize("code", [None, 500, "500", "invalid"])
def test_d45_unknown_creation_only_reconciles_once(simulation, code):
    simulation.response = {"code": code}
    result = simulation.run()
    assert result.status == "PASS" and "creation_outcome_unknown" in result.events
    assert simulation.created == 1


@pytest.mark.parametrize(
    "field,value",
    [
        ("taskConditions", {"store": True}),
        ("taskConditions", {"store": "1"}),
        ("templateId", True),
    ],
)
def test_task_association_preserves_json_types(simulation, field, value):
    simulation.scope = replace(simulation.scope, conditions={"store": 1}, template_fields={"templateId": 1})
    row = simulation.task("new", taskConditions={"store": 1}, templateId=1)
    row[field] = value
    simulation.snapshots = [[row]]
    result = simulation.run()
    assert result.status == "PARTIAL" and simulation.downloads == 0


@pytest.mark.parametrize("identity", [True, False, " ", " padded ", [], {}])
def test_invalid_task_identity_never_associates(simulation, identity):
    simulation.snapshots = [[simulation.task(identity)]]
    result = simulation.run()
    assert result.status == "PARTIAL" and simulation.downloads == 0


@pytest.mark.parametrize(
    "contents",
    [
        "null",
        "{}",
        "[]",
        "not-json",
        '[{"environment":"test","run_id":"r","worker_id":"w","tenant_id":"t",'
        '"operations":["read","create:export:sales_order"],"authorized_by":"local","simulation_only":false}]',
    ],
)
def test_invalid_grant_file_fails_closed(tmp_path, monkeypatch, contents):
    path = tmp_path / "grants.json"
    path.write_text(contents, encoding="utf-8")
    monkeypatch.setenv("SALES_EXPORT_GRANTS_FILE", str(path))
    with pytest.raises(PermissionError):
        load_sales_export_grants()


def test_missing_grant_file_setting_does_not_grant(monkeypatch):
    monkeypatch.delenv("SALES_EXPORT_GRANTS_FILE", raising=False)
    assert load_sales_export_grants() == {}


def test_d22_legacy_download_never_reuses_existing_file(tmp_path, monkeypatch):
    from modules.auto_test.pages.sales_order_export_page import SalesOrderExportPage

    old = tmp_path / "old_target.xlsx"
    old.write_bytes(b"old")
    destination = tmp_path / "target.xlsx"
    page = SalesOrderExportPage.__new__(SalesOrderExportPage)
    page.page = Mock()
    page.click_realtime_export = Mock()
    page.wait_for_page_settle = Mock()
    monkeypatch.setattr(page, "_resolve_download_path", lambda _: destination)

    @contextmanager
    def no_download(**kwargs):
        yield
        raise TimeoutError("local timeout")

    page.page.expect_download = no_download
    result = page.download_to(str(destination))
    assert result["success"] is False and not destination.exists() and old.read_bytes() == b"old"
    monkeypatch.setattr(page, "_resolve_download_path", lambda _: old)
    with pytest.raises(FileExistsError):
        page.download_to(str(old))


def test_browser_resource_rejects_other_origin_before_request():
    from modules.auto_test.pages.export_task_page import ExportTaskPage

    browser = Mock(url="https://local.invalid/ui")
    page = ExportTaskPage(browser)
    with pytest.raises(PermissionError):
        page._read_task_resource("https://other.invalid/file.xlsx?signature=secret", binary=True)
    browser.evaluate.assert_not_called()


def test_legacy_download_checks_workbook_and_redacts_url(tmp_path, workbook_bytes):
    from modules.auto_test.pages.sales_order_export_page import SalesOrderExportPage

    page = SalesOrderExportPage.__new__(SalesOrderExportPage)
    path = tmp_path / "download.xlsx"
    path.write_bytes(b"<html>login</html>")
    assert page._checked_export_file(path, "download.xlsx", "https://local.invalid/file?secret=x")["success"] is False
    path.write_bytes(workbook_bytes)
    result = page._checked_export_file(path, "download.xlsx", "https://local.invalid/file?secret=x")
    assert result["success"] and len(result["sha256"]) == 64 and "secret=x" not in result["url"]


def test_legacy_download_accepts_only_current_verified_response(tmp_path, workbook_bytes, monkeypatch):
    from modules.auto_test.pages.sales_order_export_page import SalesOrderExportPage

    page = SalesOrderExportPage.__new__(SalesOrderExportPage)
    page.page = Mock()
    target = tmp_path / "new.xlsx"
    monkeypatch.setattr(page, "_resolve_download_path", lambda _: target)
    page.wait_for_page_settle = Mock()
    response = Mock(
        url="https://local.invalid/sales/order/batch/orderExportNew?signature=secret",
        status=200,
        headers={"content-type": "application/octet-stream"},
    )
    response.json.side_effect = ValueError()
    response.body.return_value = workbook_bytes
    page.page.on.side_effect = lambda _, callback: setattr(page, "capture", callback)
    page.click_realtime_export = lambda: page.capture(response)

    @contextmanager
    def no_download(**kwargs):
        yield
        raise TimeoutError("local timeout")

    page.page.expect_download = no_download
    result = page.download_to(str(target))
    assert result["success"] and target.read_bytes() == workbook_bytes
    assert "signature=secret" not in result["url"]


def test_legacy_report_omits_response_secrets():
    from modules.auto_test.tests.test_sales_order_export_field_validation import _response_summary

    summary = _response_summary(
        {
            "ok": False,
            "status": 401,
            "filename": "private.xlsx",
            "json": {"code": 401, "token": "secret", "orderNo": "private"},
        }
    )
    assert summary["json"] == {"code": 401, "bodyType": "dict"}
    assert "private" not in json.dumps(summary) and "secret" not in json.dumps(summary)


@pytest.mark.parametrize(
    "data,reason",
    [
        ({"taskId": True}, "invalid_task_id"),  # E01
        ({"taskId": "   "}, "invalid_task_id"),  # E02
        ({"taskId": "new", "id": "old"}, "conflicting_task_ids"),  # E03
        ({"taskId": False, "id": "new"}, "invalid_task_id"),  # E04
        ({"taskId": None, "id": "new"}, "invalid_task_id"),
    ],
)
def test_creation_identity_rejects_invalid_aliases(simulation, data, reason):
    simulation.response = {"code": 200, "data": data}
    result = simulation.run()
    assert (result.status, result.reason) == ("PARTIAL", reason)
    assert simulation.created == 1 and simulation.polls == simulation.downloads == 0


@pytest.mark.parametrize(
    "data",
    [
        {"taskId": "new", "id": "new", "exportTaskId": "new"},  # E05
        {},  # E06
    ],
)
def test_creation_identity_consistent_or_absent(simulation, data):
    simulation.response = {"code": 200, "data": data}
    result = simulation.run()
    assert result.status == "PASS" and result.task_id == "new"
    assert simulation.created == simulation.downloads == 1


def test_task_list_conflicting_aliases_cannot_be_associated(simulation):
    simulation.snapshots = [[simulation.task("new", taskId="other")]]  # E07
    result = simulation.run()
    assert result.status == "PARTIAL" and simulation.downloads == 0
    assert "task_list_unavailable:conflicting_task_ids" in result.events
    assert simulation.created == 1


@pytest.mark.parametrize(
    "response,status,reason,downloads",
    [
        ({"code": 500, "data": {"taskId": True}}, "PARTIAL", "invalid_task_id", 0),  # E19
        ({"code": 500, "data": {"taskId": "new", "id": "old"}}, "PARTIAL", "conflicting_task_ids", 0),  # E20
        ({"code": "unknown", "data": {"taskId": []}}, "PARTIAL", "invalid_task_id", 0),  # E21
        ({"code": 500}, "PASS", "task_file_verified", 1),  # E22
        ({"code": 401, "data": {"taskId": True}}, "BLOCKED", "creation_permission_denied", 0),  # E23
        ({"code": "403", "data": {"taskId": True}}, "BLOCKED", "creation_permission_denied", 0),
    ],
)
def test_creation_identity_validated_for_unknown_codes(simulation, response, status, reason, downloads):
    simulation.response = response
    result = simulation.run()
    assert (result.status, result.reason) == (status, reason)
    assert simulation.created == 1 and simulation.downloads == downloads


def test_unknown_creation_with_valid_id_cannot_associate_different_task(simulation):
    simulation.response = {"code": 500, "data": {"taskId": "different"}}
    result = simulation.run()
    assert result.status == "PARTIAL" and simulation.created == 1 and simulation.downloads == 0
