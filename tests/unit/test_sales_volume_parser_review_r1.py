"""Independent-review counterexamples for report quantities and SKU headers."""

import base64
from decimal import Decimal
from io import BytesIO

import pytest
from openpyxl import Workbook, load_workbook

from modules.auto_test.core.sales_volume_contract import require_report_decimal
from modules.auto_test.tests import test_sales_volume_regression as report


def workbook_bytes(header, values):
    workbook = Workbook()
    workbook.active.append(header)
    workbook.active.append(values)
    stream = BytesIO()
    workbook.save(stream)
    workbook.close()
    return stream.getvalue()


@pytest.mark.parametrize("value", ["1__2", "_0_", "1_.2", "1_", "1,2", "1 2", "１２", "1e_2"])
def test_rejects_non_business_numeric_formats(value):
    with pytest.raises(ValueError):
        require_report_decimal(value)


@pytest.mark.parametrize(
    "value,expected",
    [
        ("12", "12"),
        ("-1.25", "-1.25"),
        ("+.5", ".5"),
        ("1.", "1"),
        (" 1.20e-2 ", ".0120"),
        ("-2E+3", "-2000"),
        (0, "0"),
        (1.9, "1.9"),
        (Decimal("1.2300"), "1.2300"),
    ],
)
def test_accepts_explicit_numeric_formats_without_losing_precision(value, expected):
    assert require_report_decimal(value) == Decimal(expected)


def test_inventory_rejects_underscores_in_actual_call_chain(monkeypatch):
    class Inventory(report.InventorySKUAPI):
        def list_page(self, payload):
            return {"code": 200, "data": {"tableDataInfo": {"total": 1, "rows": [{"itemId": "A", "stockQty": "1__2"}]}}}

    monkeypatch.setattr(report, "InventorySKUAPI", Inventory)

    def query(*_):
        return {"code": 200, "total": 1, "rows": [{"itemId": "A", "stockNum": 12}]}

    with pytest.raises(ValueError):
        report._assert_inventory_matches_report(
            None, "offline", query, ("2026-11-01 00:00:00", "2026-11-30 23:59:59"), []
        )


def test_export_rejects_underscores_in_sales_cell():
    with pytest.raises(ValueError):
        report._read_sku_export(workbook_bytes(["库存SKU", "销量"], ["A", "1__2"]))


@pytest.mark.parametrize(
    "header,values",
    [
        (["库存SKU", "销量", "销量"], ["A", 12, 13]),
        (["库存SKU", "销量", "销量"], ["A", 12, 12]),
        (["库存SKU", "销量", "销量"], ["A", 12, "=2+3"]),
        (["库存SKU", "销量", "销量"], ["A", 12, "1__2"]),
        (["库存SKU", "库存SKU", "销量"], ["A", "A", 12]),
        (["库存SKU", "SKU编码", "销量"], ["A", "B", 12]),
        (["SKU编码", "SKU编码", "销量"], ["A", "A", 12]),
        (["库存SKU", "销量", "销量\n"], ["A", 12, "=2+3"]),
        (["库存SKU", "库存\tSKU", "销量"], ["A", "A", 12]),
    ],
)
def test_duplicate_critical_headers_are_ambiguous(header, values):
    with pytest.raises(ValueError, match="[Aa]mbiguous|[Dd]uplicate"):
        report._read_sku_export(workbook_bytes(header, values))


@pytest.mark.parametrize("sku_header", ["库存SKU", "SKU编码"])
def test_unique_critical_columns_allow_unrelated_columns(sku_header):
    totals, count = report._read_sku_export(
        workbook_bytes(["备注", sku_header, "销量", "备注"], ["one", "A", "1.25e1", "two"])
    )
    assert dict(totals) == {"A": Decimal("12.5")}
    assert count == 1


def test_duplicate_critical_header_in_later_sheet_rejects_entire_workbook():
    workbook = Workbook()
    workbook.active.append(["库存SKU", "销量"])
    workbook.active.append(["A", 12])
    second = workbook.create_sheet("second")
    second.append(["SKU编码", "销量", " 销量 "])
    second.append(["B", 1, "=2+3"])
    stream = BytesIO()
    workbook.save(stream)
    workbook.close()
    with pytest.raises(ValueError, match="Ambiguous"):
        report._read_sku_export(stream.getvalue())


@pytest.mark.parametrize("mode", ["ordinary", "async"])
def test_export_entry_points_reject_ambiguous_headers(monkeypatch, mode):
    content = workbook_bytes(["库存SKU", "销量", "销量"], ["A", 12, "=2+3"])

    class Response:
        def __init__(self):
            self.content = content

        def raise_for_status(self):
            pass

        def json(self):
            return {"code": 200}

    class Client:
        def post(self, *args, **kwargs):
            return Response()

    def query(*_):
        return {"code": 200, "total": 1, "rows": [{"itemId": "A", "salesNumber": 12}]}

    window = ("2026-11-01 00:00:00", "2026-11-30 23:59:59")
    with pytest.raises(ValueError, match="Ambiguous"):
        if mode == "ordinary":
            report.test_multistore_realtime_export_matches_query(
                Client(), "offline", query, window, [], "exportOmsInventoryReportCurrentPage", {}
            )
        else:
            token = "x." + base64.urlsafe_b64encode(b'{"userId":"u"}').decode().rstrip("=") + ".x"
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
            report._assert_async_export_matches_query(Client(), "offline", query, {"pageNum": 1}, "sku", 1, token)
