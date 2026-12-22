"""Independent review counterexamples for Phase 3C/3D/4, using local data only."""

import json
import subprocess
import sys
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest
from openpyxl import Workbook, load_workbook

from modules.auto_test.core.ci_impact_selection import plan_ci_impact
from modules.auto_test.core.execution_advice import build_execution_advice, build_execution_advice_report
from modules.auto_test.core.execution_metrics import summarize_execution_metrics
from modules.auto_test.core.execution_models import ScenarioPlan
from modules.auto_test.core.sales_volume_contract import export_task_id, find_new_export_task
from modules.auto_test.tests import test_sales_volume_regression as report


@pytest.mark.parametrize("stock,reported", [(1.9, 1.1), (None, 0), (0, None), (True, 1), ("NaN", 0)])
def test_inventory_rejects_unknown_or_unequal_quantities(monkeypatch, stock, reported):
    class Inventory(report.InventorySKUAPI):
        def list_page(self, payload):
            return {"code": 200, "data": {"tableDataInfo": {"total": 1, "rows": [{"itemId": "A", "stockQty": stock}]}}}

    monkeypatch.setattr(report, "InventorySKUAPI", Inventory)

    def query(*_):
        return {"code": 200, "total": 1, "rows": [{"itemId": "A", "stockNum": reported}]}

    with pytest.raises((AssertionError, ValueError)):
        report._assert_inventory_matches_report(
            None, "offline", query, ("2026-11-01 00:00:00", "2026-11-30 23:59:59"), []
        )


def sku_workbook(value):
    book = Workbook()
    book.active.append(["库存SKU", "销量"])
    book.active.append(["A", value])
    stream = BytesIO()
    book.save(stream)
    book.close()
    return stream.getvalue()


@pytest.mark.parametrize("value", ["=2+3", None, "invalid", "NaN", True])
def test_sku_export_rejects_invalid_or_uncached_sales(value):
    with pytest.raises(ValueError):
        report._read_sku_export(sku_workbook(value))


def test_shared_parser_cannot_treat_data_only_formula_as_zero():
    book = load_workbook(BytesIO(sku_workbook("=2+3")), read_only=True, data_only=True)
    try:
        with pytest.raises(ValueError):
            report._sum_sku_export_workbook(book)
    finally:
        book.close()


def test_cached_formula_and_explicit_zero_are_valid():
    workbook = Workbook()
    workbook.active.append(["库存SKU", "销量"])
    workbook.active.append(["A", "=2+3"])
    workbook.active.append(["B", 1])
    workbook.active.append(["C", "=2+3"])
    stream = BytesIO()
    workbook.save(stream)
    workbook.close()
    original = stream.getvalue()
    output = BytesIO()
    with ZipFile(BytesIO(original)) as source, ZipFile(output, "w") as target:
        for item in source.infolist():
            data = source.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                assert b"<f>2+3</f><v />" in data
                data = data.replace(b"<f>2+3</f><v />", b"<f>2+3</f><v>5</v>")
            target.writestr(item, data)
    assert dict(report._read_sku_export(output.getvalue())[0]) == {"A": Decimal(5), "B": Decimal(1), "C": Decimal(5)}
    assert dict(report._read_sku_export(sku_workbook(0))[0]) == {"A": Decimal(0)}


def test_ordinary_export_uses_strict_shared_parser():
    class Response:
        content = sku_workbook("=2+3")

        def raise_for_status(self):
            pass

    class Client:
        def post(self, *args, **kwargs):
            return Response()

    def query(*_):
        return {"code": 200, "total": 1, "rows": [{"itemId": "A", "salesNumber": 0}]}

    with pytest.raises(ValueError):
        report.test_multistore_realtime_export_matches_query(
            Client(),
            "offline",
            query,
            ("2026-11-01 00:00:00", "2026-11-30 23:59:59"),
            [],
            "exportOmsInventoryReportCurrentPage",
            {},
        )


def test_async_export_uses_strict_shared_parser(monkeypatch):
    import base64

    content = sku_workbook("=2+3")
    token = "x." + base64.urlsafe_b64encode(b'{"userId":"u"}').decode().rstrip("=") + ".x"

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"code": 200}

    class Client:
        def post(self, *args, **kwargs):
            return Response()

    monkeypatch.setattr(report, "_fetch_export_task_page", lambda *a: {"code": 200, "total": 0, "rows": []})
    monkeypatch.setattr(
        report,
        "find_new_export_task",
        lambda *a, **k: {"id": "new", "status": "1", "fileUrl": "offline", "taskName": "test"},
    )
    monkeypatch.setattr(
        report,
        "_download_export_workbook",
        lambda *a, **k: (content, load_workbook(BytesIO(content), read_only=True, data_only=True)),
    )

    def query(*_):
        return {"code": 200, "total": 1, "rows": [{"itemId": "A", "salesNumber": 0}]}

    with pytest.raises(ValueError):
        report._assert_async_export_matches_query(Client(), "offline", query, {"pageNum": 1}, "sku", 1, token)


def test_advice_invalid_inputs_are_observable_without_raw_values():
    result = build_execution_advice_report(
        [
            None,
            {"scenario_id": "secret"},
            {"scenario_id": "123:S1", "status": "BAD"},
            {"scenario_id": "123:S2", "status": "FAIL", "failure_reason": {"code": "secret"}},
        ]
    )
    assert result["input_counts"] == {
        "invalid_record": 1,
        "invalid_scenario_id": 1,
        "invalid_status": 1,
        "unknown_failure_code": 1,
    }
    assert len(result["advice"]) == 1 and "secret" not in str(result)


@pytest.mark.parametrize("task", [{"id": True}, {"id": "new", "taskId": "old"}, {"id": "new", "exportTaskId": None}])
def test_sales_task_identity_rejects_invalid_aliases(task):
    with pytest.raises(ValueError):
        export_task_id(task)
    task = {**task, "taskName": "prefix"}
    with pytest.raises(ValueError):
        find_new_export_task(lambda *_: {"code": 200, "total": 1, "rows": [task]}, "prefix", {"old"})


def test_valid_model_scenario_identity_is_consumed_and_unsafe_identity_is_redacted():
    ScenarioPlan(scenario_id="123:S1.1", requirement_id="123", title="synthetic")
    row = {
        "run_id": "run",
        "scenario_id": "123:S1.1",
        "attempt": 1,
        "status": "FAIL",
        "duration_seconds": 1,
        "failure_reason": {"code": "ASSERTION"},
    }
    assert build_execution_advice([row])[0]["scenario_id"] == "123:S1.1"
    assert summarize_execution_metrics([row])["first_failure_rate"] == 1
    sensitive = {**row, "scenario_id": "123:password=secret"}
    advice = build_execution_advice([sensitive])
    assert len(advice) == 1 and "secret" not in str(advice)


@pytest.mark.parametrize("mode", ["single", "newline", "multi", "array", "object"])
def test_metrics_cli_accepts_jsonl_and_arrays(mode):
    script = Path(__file__).resolve().parents[2] / "tools" / "execution_metrics.py"
    row = {"run_id": "run", "scenario_id": "123:S1.1", "attempt": 1, "status": "PASS", "duration_seconds": 1}
    second = {**row, "attempt": 2}
    data = {
        "single": json.dumps(row),
        "newline": json.dumps(row) + "\n",
        "multi": json.dumps(row) + "\n" + json.dumps(second) + "\n",
        "array": json.dumps([row]),
        "object": '{"invalid": true}',
    }[mode]
    result = subprocess.run([sys.executable, str(script)], input=data, capture_output=True, text=True, encoding="utf-8")
    assert result.returncode == (2 if mode == "object" else 0)
    if mode != "object":
        assert json.loads(result.stdout)["eligible_scenarios"] == 1


def test_p0_and_dependency_completeness_are_independent():
    result = plan_ci_impact(
        [{"case_id": "A", "script_id": "a.py::test_a", "content": {"优先级": "P0"}}], {}, ["src.py"]
    )
    assert result["selected"]["A"] == "required_p0"
    assert result["dependency_status"]["A"] == "unknown"
    assert "A" in result["offline_review"]
