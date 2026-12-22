"""D26–D29: real pytest/Harness process through the sales UI export adapter."""

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path
from xml.etree import ElementTree

import pytest

ROOT = Path(__file__).resolve().parents[2]

LOCAL_CASE = """
import json
import os
from contextlib import contextmanager
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from openpyxl import Workbook
from modules.auto_test.tests import test_export_requirement_1003531 as ui
from modules.auto_test.core.sales_order_export_lifecycle import DownloadedExport
from modules.auto_test.core.sales_order_export_lifecycle import SalesExportRun
from modules.auto_test.core.test_data_lifecycle import DataOperationGrant, TestDataLifecycleManager

mode = os.environ["EXPORT_LOCAL_MODE"]

class Target:
    def __init__(self):
        self.created = 0
        self.listeners = []
    def on(self, kind, callback):
        self.listeners.append(callback)
    def remove_listener(self, kind, callback):
        self.listeners.remove(callback)
    def locator(self, selector):
        return self
    def fill(self, value):
        self.name = value
    def click(self):
        self.created += 1
        request = SimpleNamespace(method="POST", url="https://local.invalid/base/exportTask",
            post_data_json={"taskName": self.name, "exportType": "sales", "taskConditions": {"store": "local"}})
        for callback in self.listeners:
            callback(request)
    @contextmanager
    def expect_response(self, predicate):
        request = SimpleNamespace(method="POST", url="https://local.invalid/base/exportTask")
        def response_json():
            if mode == "malformed":
                raise ValueError("invalid JSON")
            return {"code": 200, "data": {"taskId": "new"}}
        response = SimpleNamespace(request=request, status=200, ok=True,
                                   json=response_json)
        assert predicate(response)
        yield SimpleNamespace(value=response)

class ExportPage:
    def __init__(self, target):
        pass
    def create_task_button(self):
        return SimpleNamespace(click=lambda: None)

class Tasks:
    def __init__(self, target):
        self.target = target
        self.reads = 0
    def current_creator_id(self):
        return "local-user"
    def fetch_sales_task_page(self, root, name, page, size):
        self.reads += 1
        if mode == "blocked" or (mode == "failure_later" and self.reads > 2):
            raise PermissionError("local permission denied")
        rows = [] if not self.target.created else [{"id": "new", "taskName": name,
            "createBy": "local-user", "exportType": "sales", "taskConditions": {"store": "local"},
            "status": "2" if mode in {"failure", "failure_later"} else "1", "fileUrl": "local-file"}]
        return {"code": 200, "total": len(rows), "rows": rows}
    def download_sales_task(self, task):
        book = Workbook()
        book.active.append(["local", 1])
        data = BytesIO()
        book.save(data)
        return DownloadedExport("new", data.getvalue())

@pytest.mark.p0
@pytest.mark.requirement("1003531")
@pytest.mark.scenario_id("1003531:LOCAL_SALES_ASYNC_LIFECYCLE")
@pytest.mark.checkpoint("TASK_ASSOCIATION")
@pytest.mark.checkpoint("TASK_LIFECYCLE")
@pytest.mark.checkpoint("FILE_TRUST")
def test_local(execution_checkpoints, record_property, request):
    manager = TestDataLifecycleManager("test", run_id=os.environ["TEST_RUN_ID"], worker_id="master", tenant_id="local")
    for operation in ("create:export:sales_order", "read:sales_order_export_tasks"):
        actions = frozenset({operation if operation.startswith("create:") else "read"})
        manager.operation_grants[operation] = DataOperationGrant("test", manager.run_id, "master", "local",
                                                                  actions, "local simulation", False)
    target = Target()
    with patch.object(ui, "ExportTaskPage", Tasks), patch.object(ui, "SalesOrderExportPage", ExportPage):
        run = SalesExportRun.from_harness(request.config._execution_context)
        path = ui._sales_async_export(target, SimpleNamespace(env="test", api_base_url="local"),
                                      manager, run, "unique-run", record_property, execution_checkpoints)
    assert mode in {"normal", "malformed"} and path.is_file() and target.created == 1
"""


@pytest.mark.parametrize(
    "mode,exit_code,status",
    [
        ("normal", 0, "PASS"),
        ("failure", 1, "FAIL"),
        ("blocked", 2, "BLOCKED"),
        ("failure_later", 1, "FAIL"),
        ("malformed", 0, "PASS"),
    ],
    ids=["D26", "D27", "D28", "D29", "D09-malformed"],
)
def test_local_export_entry(mode, exit_code, status):
    run_id = "phase3b4a-" + uuid.uuid4().hex[:12]
    work = ROOT / ".runtime" / "cache" / run_id
    work.mkdir(parents=True)
    case = work / "test_local_export.py"
    case.write_text(LOCAL_CASE, encoding="utf-8")
    junit = ROOT / ".runtime" / "reports" / (run_id + ".xml")
    env = os.environ.copy()
    env.update(
        AUTO_TEST_AUTHORIZED="true",
        TEST_ENV="test",
        TEST_RUN_ID=run_id,
        TEST_TENANT_ID="local",
        AUTO_TEST_TENANT_ID="local",
        TENANT_ID="local",
        PYTEST_XDIST_WORKER="master",
        EXPORT_LOCAL_MODE=mode,
        PYTEST_ADDOPTS="",
        PYTHONIOENCODING="utf-8",
        PYTHONPATH=str(ROOT),
    )
    process = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-c",
            str(ROOT / "pytest.ini"),
            str(case),
            "-q",
            "--basetemp",
            str(work / "pytest-temp"),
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
    report = ROOT / ".runtime" / "reports" / "runs" / run_id / "master"
    rows = [json.loads(line) for line in (report / "scenario-results.jsonl").read_text(encoding="utf-8").splitlines()]
    summary = json.loads((report / "execution-summary.json").read_text(encoding="utf-8"))
    assert len(rows) == 1 and rows[0]["status"] == status
    checkpoints = {row["checkpoint_id"]: row["status"] for row in rows[0]["checkpoint_results"]}
    assert set(checkpoints) == {"TASK_ASSOCIATION", "TASK_LIFECYCLE", "FILE_TRUST"}
    assert summary["quality_gate"]["can_deliver"] is (status == "PASS")
    assert ElementTree.parse(junit).find(".//testcase") is not None
    if status == "FAIL":
        assert checkpoints["TASK_LIFECYCLE"] == "FAIL"
    if status == "BLOCKED":
        assert "BLOCKED" in checkpoints.values()
    if mode == "malformed":
        properties = ElementTree.parse(junit).findall(".//property")
        lifecycle = next(p for p in properties if p.get("name") == "sales_export_lifecycle")
        assert "creation_outcome_unknown" in json.loads(lifecycle.get("value"))["events"]
