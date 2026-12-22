"""Offline workbook parsing and resource ownership checks."""

from decimal import Decimal
from io import BytesIO

import pytest
from openpyxl import Workbook

from modules.auto_test.tests import test_sales_volume_regression as report


def workbook_bytes(headers=("库存SKU", "销量")):
    workbook = Workbook()
    workbook.active.append(headers)
    workbook.active.append(["A", "0.1"])
    sheet = workbook.create_sheet("second")
    sheet.append(["SKU编码", "销量"])
    sheet.append(["A", "0.2"])
    sheet.append(["B", 2])
    stream = BytesIO()
    workbook.save(stream)
    workbook.close()
    return stream.getvalue()


def test_export_sums_decimal_values_across_sheets():
    totals, count = report._read_sku_export(workbook_bytes())
    assert dict(totals) == {"A": Decimal("0.3"), "B": Decimal("2")}
    assert count == 3


def test_export_closes_workbook_when_headers_are_invalid(monkeypatch):
    content = workbook_bytes(("unknown", "销量"))
    load = report.load_workbook
    closed = []

    def tracked_load(*args, **kwargs):
        workbook = load(*args, **kwargs)
        close = workbook.close

        def tracked_close():
            closed.append(True)
            close()

        workbook.close = tracked_close
        return workbook

    monkeypatch.setattr(report, "load_workbook", tracked_load)
    with pytest.raises(ValueError, match="SKU"):
        report._read_sku_export(content)
    assert closed == [True]
