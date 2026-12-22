"""Exercise the two original sales export tests in isolated pytest processes."""

import json
import os
import shlex
import subprocess
import sys
import uuid
from pathlib import Path
from xml.etree import ElementTree

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
ORIGINAL_CASE = """
import os
import socket
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from openpyxl import Workbook
from modules.auto_test.tests import test_export_requirement_1003531 as ui
from modules.auto_test.tests.test_export_requirement_1003531 import (
    sales_export_lifecycle_manager,
    test_sales_current_search_async_equals_realtime,
    test_sales_list_task_submits_filters_without_ids,
)
from modules.auto_test.core.sales_order_export_lifecycle import DownloadedExport

def event(name):
    with Path(os.environ["EXPORT_LOCAL_EVENTS"]).open("a", encoding="utf-8") as f:
        f.write(name + "\\n")

def workbook():
    book = Workbook()
    book.active.append(["header"])
    book.active.append(["local-order"])
    out = BytesIO()
    book.save(out)
    return out.getvalue()

class Target:
    url = "https://local.invalid/index/exportPage"
    def __init__(self):
        self.listeners = []
        self.created = 0
        self.context = SimpleNamespace(pages=[self])
    @property
    def first(self):
        return self
    def locator(self, selector):
        self.selector = selector
        return self
    def get_by_text(self, text):
        return self
    def wait_for(self, **kwargs):
        pass
    def fill(self, value):
        self.name = value
        if os.environ.get("EXPORT_LOCAL_CASE", "").startswith("revoke"):
            os.environ["TEST_RUN_ID"] = "revoked"
    def on(self, kind, callback):
        self.listeners.append(callback)
    def remove_listener(self, kind, callback):
        self.listeners.remove(callback)
    def click(self, **kwargs):
        if "button:has-text" not in getattr(self, "selector", ""):
            return
        self.created += 1
        event("create")
        request = SimpleNamespace(method="POST", resource_type="xhr",
            url="https://local.invalid/base/exportTask",
            post_data_json={"taskName": self.name, "exportType": "sales", "taskConditions": {"store": "local"}})
        for callback in self.listeners:
            callback(request)
    @contextmanager
    def expect_response(self, predicate):
        request = SimpleNamespace(method="POST", url="https://local.invalid/base/exportTask")
        code = "403" if os.environ.get("EXPORT_LOCAL_CASE", "").startswith("denied") else 200
        response = SimpleNamespace(request=request, url=request.url, status=200, ok=True,
                                   json=lambda: {"code": code, "data": {"taskId": "new"}})
        assert predicate(response)
        yield SimpleNamespace(value=response)

class Sales:
    def __init__(self, page):
        self.page = page
    def navigate_to(self, route):
        pass
    def select_export_current_search(self):
        pass
    def click_export_button(self):
        pass

class Export:
    def __init__(self, page):
        pass
    def create_task_button(self):
        return SimpleNamespace(click=lambda: None)

class Tasks:
    def __init__(self, page):
        self.page = page
    def current_creator_id(self):
        return "local-user"
    def fetch_sales_task_page(self, root, name, number, size):
        event("read")
        rows = [] if not self.page.created else [{"id": "new", "taskName": name,
            "createBy": "local-user", "exportType": "sales", "taskConditions": {"store": "local"},
            "status": "1", "fileUrl": "local"}]
        return {"code": 200, "total": len(rows), "rows": rows}
    def download_sales_task(self, task):
        event("download")
        return DownloadedExport("new", workbook())

@pytest.fixture
def config_manager():
    return SimpleNamespace(env="test", api_base_url="https://local.invalid", base_url="https://local.invalid/index")

@pytest.fixture
def logged_in_page():
    event("browser")
    return Target()

@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
    def denied(*args, **kwargs):
        raise AssertionError("Network access forbidden in local simulation")
    monkeypatch.setattr(socket.socket, "connect", denied)
    monkeypatch.setattr(ui, "SalesOrderPage", Sales)
    monkeypatch.setattr(ui, "SalesOrderExportPage", Export)
    monkeypatch.setattr(ui, "ExportTaskPage", Tasks)
    monkeypatch.setattr(ui, "_search_bounded_sales_store", lambda *args: ("local", 1))
    path = tmp_path / "realtime.xlsx"
    path.write_bytes(workbook())
    monkeypatch.setattr(ui, "_download", lambda *args: path)
"""


@pytest.mark.parametrize(
    "case,entry,operations,exit_code,status",
    [
        ("D35", "test_sales_current_search_async_equals_realtime", ("create", "read"), 0, "PASS"),
        ("D36", "test_sales_list_task_submits_filters_without_ids", ("create",), 0, "PASS"),
        ("D37-async", "test_sales_current_search_async_equals_realtime", (), 2, "BLOCKED"),
        ("D37-list", "test_sales_list_task_submits_filters_without_ids", (), 2, "BLOCKED"),
        ("D38", "test_sales_current_search_async_equals_realtime", ("create",), 2, "BLOCKED"),
        ("revoke-async", "test_sales_current_search_async_equals_realtime", ("create", "read"), 2, "BLOCKED"),
        ("revoke-list", "test_sales_list_task_submits_filters_without_ids", ("create",), 2, "BLOCKED"),
        ("denied-async", "test_sales_current_search_async_equals_realtime", ("create", "read"), 2, "BLOCKED"),
        ("denied-list", "test_sales_list_task_submits_filters_without_ids", ("create",), 2, "BLOCKED"),
    ],
    ids=["D35", "D36", "D37-async", "D37-list", "D38", "revoke-async", "revoke-list", "denied-async", "denied-list"],
)
def test_original_export_entry(case, entry, operations, exit_code, status):
    run_id = "phase3b4a-auth-" + uuid.uuid4().hex[:12]
    work = ROOT / ".runtime" / "cache" / run_id
    work.mkdir(parents=True)
    local = work / "test_local.py"
    local.write_text(ORIGINAL_CASE, encoding="utf-8")
    grants = []
    for operation in operations:
        action = "create:export:sales_order" if operation == "create" else "read"
        grants.append(
            {
                "environment": "test",
                "run_id": run_id,
                "worker_id": "master",
                "tenant_id": "local",
                "operations": [action],
                "authorized_by": "local simulation",
                "simulation_only": False,
            }
        )
    grant_path = work / "grants.json"
    grant_path.write_text(json.dumps(grants), encoding="utf-8")
    event_path = work / "events.txt"
    junit = ROOT / ".runtime" / "reports" / (run_id + ".xml")
    env = os.environ.copy()
    env.update(
        AUTO_TEST_AUTHORIZED="true",
        TEST_ENV="test",
        TEST_RUN_ID=run_id,
        PYTEST_XDIST_WORKER="master",
        TEST_TENANT_ID="local",
        AUTO_TEST_TENANT_ID="local",
        TENANT_ID="local",
        SALES_EXPORT_GRANTS_FILE=str(grant_path),
        EXPORT_LOCAL_EVENTS=str(event_path),
        EXPORT_LOCAL_CASE=case,
        PYTEST_ADDOPTS="",
        PYTHONPATH=str(ROOT),
        PYTHONIOENCODING="utf-8",
    )
    env.pop("AUTO_TEST_SIMULATION", None)
    process = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-c",
            str(ROOT / "pytest.ini"),
            str(local) + "::" + entry,
            "-q",
            "--basetemp",
            str(work / "temp"),
            "--junitxml",
            str(junit),
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert process.returncode == exit_code, process.stdout + process.stderr
    events = event_path.read_text(encoding="utf-8").splitlines() if event_path.exists() else []
    assert events.count("create") == (1 if status == "PASS" or case.startswith("denied") else 0)
    if status == "BLOCKED" and not case.startswith(("revoke", "denied")):
        assert not events
    if status == "BLOCKED":
        assert "download" not in events
    report = ROOT / ".runtime" / "reports" / "runs" / run_id / "master"
    rows = [json.loads(line) for line in (report / "scenario-results.jsonl").read_text(encoding="utf-8").splitlines()]
    summary = json.loads((report / "execution-summary.json").read_text(encoding="utf-8"))
    assert len(rows) == 1 and rows[0]["status"] == status
    assert summary["quality_gate"]["can_deliver"] is (status == "PASS")
    assert ElementTree.parse(junit).find(".//testcase") is not None
    with (work / "result.json").open("x", encoding="utf-8") as f:
        json.dump(
            {
                "case": case,
                "exit_code": process.returncode,
                "status": status,
                "events": events,
                "junit": str(junit),
                "report": str(report),
            },
            f,
            indent=2,
        )


def test_d40_ci_selection_and_explicit_opt_in():
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci-cd.yml").read_text(encoding="utf-8"))
    matrix = workflow["jobs"]["sales-ui-tests"]["strategy"]["matrix"]["include"]
    shard = next(item for item in matrix if item["shard"] == 14)
    args = shlex.split(shard["test_files"])
    env = os.environ.copy()
    env.update(AUTO_TEST_AUTHORIZED="true", TEST_ENV="test", TEST_RUN_ID="phase3b4a-collect-" + uuid.uuid4().hex)

    def collect(arguments):
        p = subprocess.run(
            [sys.executable, "-m", "pytest", "--collect-only", "-q", *arguments],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )
        assert p.returncode == 0, p.stdout + p.stderr
        return p.stdout

    default = collect(args)
    assert "test_sales_list_task_submits_filters_without_ids" not in default
    assert "test_sales_current_search_async_equals_realtime" not in default
    assert "test_inventory_paged_current_search_and_fixed_footer" in default
    opted_in = collect([args[0], "-m", "sales_export_create"])
    assert "test_sales_list_task_submits_filters_without_ids" in opted_in
    assert "test_sales_current_search_async_equals_realtime" in opted_in
