"""Run the original content-check entry with isolated verified artifacts."""

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CASE = """
import hashlib
import os
from pathlib import Path
import pytest
from openpyxl import Workbook
from modules.auto_test.tests.test_export_requirement_1003531 import test_sales_export_content_reconciliation
from modules.auto_test.core.sales_order_export_lifecycle import SalesExportResult
from modules.auto_test.core.sales_order_export_reconciliation import (
    ComparisonField, ComparisonScope, SalesExportComparison,
)

@pytest.fixture
def sales_export_verified_artifact(tmp_path):
    p = tmp_path / "synthetic.xlsx"
    book = Workbook()
    book.active.append(["Order", "Amount"])
    book.active.append(["local-order", "bad" if os.environ["CONTENT_MODE"] == "missing" else "12.30"])
    book.save(p)
    digest = hashlib.sha256(p.read_bytes()).hexdigest()
    if os.environ["CONTENT_MODE"] == "tampered":
        p.write_bytes(b"not-a-workbook")
    return SalesExportResult("PASS", "task_file_verified", "local-task", p, digest)

@pytest.fixture
def sales_export_comparison_evidence(sales_export_verified_artifact):
    artifact = sales_export_verified_artifact
    mode = os.environ["CONTENT_MODE"]
    scope = ComparisonScope("test", "local-role", "filter", "snapshot", "order")
    source = [{"id": "local-order", "amount": "99" if mode == "fail" else "12.3"}]
    if mode == "missing":
        source.append({"id": "local-missing", "amount": "1"})
    return SalesExportComparison(scope, scope, "independent", "export", True, mode != "partial", True,
        (ComparisonField("Order", "id"),), (ComparisonField("Amount", "amount", "decimal"),),
        source, artifact.sha256, artifact.task_id)
"""


@pytest.mark.parametrize(
    "mode,exit_code,status",
    [
        ("pass", 0, "PASS"),
        ("fail", 1, "FAIL"),
        ("partial", 2, "PARTIAL"),
        ("tampered", 2, "BLOCKED"),
        ("missing", 1, "FAIL"),
    ],
)
def test_original_content_entry(mode, exit_code, status):
    run_id = "phase3b4b-content-" + uuid.uuid4().hex[:12]
    work = ROOT / ".runtime" / "cache" / run_id
    work.mkdir(parents=True)
    case = work / "test_local.py"
    case.write_text(CASE, encoding="utf-8")
    junit = ROOT / ".runtime" / "reports" / (run_id + ".xml")
    env = os.environ.copy()
    env.update(
        AUTO_TEST_AUTHORIZED="true",
        TEST_ENV="test",
        TEST_RUN_ID=run_id,
        PYTEST_ADDOPTS="",
        CONTENT_MODE=mode,
        PYTHONPATH=str(ROOT),
        PYTHONIOENCODING="utf-8",
    )
    p = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-c",
            str(ROOT / "pytest.ini"),
            str(case),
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
    )
    assert p.returncode == exit_code, p.stdout + p.stderr
    report = ROOT / ".runtime" / "reports" / "runs" / run_id / "master"
    rows = [json.loads(line) for line in (report / "scenario-results.jsonl").read_text(encoding="utf-8").splitlines()]
    summary = json.loads((report / "execution-summary.json").read_text(encoding="utf-8"))
    assert rows[0]["status"] == status
    assert summary["quality_gate"]["can_deliver"] is (status == "PASS")
    if mode == "missing":  # E18
        import xml.etree.ElementTree as ET

        root = ET.parse(junit)
        prop = root.find(".//property[@name='sales_export_content']")
        assert prop is not None
        comparison = json.loads(prop.attrib["value"])
        assert (comparison["status"], comparison["missing_rows"], comparison["unverifiable_rows"]) == ("FAIL", 1, 1)
        assert root.find(".//failure") is not None
    with (work / "result.json").open("x", encoding="utf-8") as f:
        json.dump(
            {"mode": mode, "exit_code": p.returncode, "status": status, "junit": str(junit), "report": str(report)},
            f,
            indent=2,
        )
