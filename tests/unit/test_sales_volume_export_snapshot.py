"""Offline full-scope SKU export query and snapshot contracts."""

import base64
from decimal import Decimal
from io import BytesIO

import pytest
from openpyxl import Workbook, load_workbook

from modules.auto_test.tests import test_sales_volume_regression as report

WINDOW = ("2026-11-01 00:00:00", "2026-11-30 23:59:59")


def test_export_snapshot_preserves_filters_and_all_pages():
    calls = []
    rows = [
        {"itemId": "A", "salesNumber": "0.1"},
        {"itemId": "B", "salesNumber": "0.2"},
        {"itemId": "C", "salesNumber": "0.3"},
    ]
    filters = {"pageNum": 1, "pageSize": 2, "supplierName": "local", "classIds": ["category"]}

    def query(endpoint, payload):
        assert endpoint == report.DIMENSIONS["sku"]
        calls.append(payload)
        start = (payload["pageNum"] - 1) * 2
        return {"code": 200, "total": 3, "rows": rows[start : start + 2]}

    values, count = report._sku_export_query_snapshot(query, filters)
    assert values == {"A": Decimal("0.1"), "B": Decimal("0.2"), "C": Decimal("0.3")}
    assert count == 3 and calls == [filters, {**filters, "pageNum": 2}]
    assert filters["pageNum"] == 1


@pytest.mark.parametrize(
    "second",
    [
        {"code": 200, "total": 4, "rows": []},
        {"code": 200, "total": 3, "rows": []},
        {"code": 200, "total": 3, "rows": [{"itemId": "A", "salesNumber": 1}]},
        {"code": 200, "total": 3, "rows": [{"itemId": "C", "salesNumber": None}]},
    ],
)
def test_export_snapshot_rejects_incomplete_or_invalid_pages(second):
    first = {"code": 200, "total": 3, "rows": [{"itemId": "A", "salesNumber": 1}, {"itemId": "B", "salesNumber": 1}]}
    with pytest.raises(report.OrderSourceScanLimitError, match="INCOMPLETE"):
        report._sku_export_query_snapshot(
            lambda _endpoint, payload: first if payload["pageNum"] == 1 else second,
            {"pageNum": 1, "pageSize": 2},
        )


@pytest.mark.parametrize("payload", [{"pageNum": 2}, {"pageNum": True}, {"pageSize": False}, {"pageSize": 0}])
def test_export_snapshot_rejects_ambiguous_query_scope(payload):
    with pytest.raises(ValueError):
        report._sku_export_query_snapshot(lambda *_: pytest.fail("unexpected query"), payload)


def test_export_snapshot_permission_denial_is_not_data_missing():
    with pytest.raises(PermissionError):
        report._sku_export_query_snapshot(lambda *_: {"code": 403}, {"pageNum": 1, "pageSize": 2})


def workbook_bytes(rows):
    book = Workbook()
    book.active.append(["库存SKU", "销量"])
    for row in rows:
        book.active.append(row)
    out = BytesIO()
    book.save(out)
    book.close()
    return out.getvalue()


def test_full_and_current_page_export_with_fewer_than_fifty_rows():
    content = workbook_bytes([["A", "0.1"], ["B", "0.2"]])
    calls = []

    class Client:
        def post(self, url, **kwargs):
            calls.append((url, kwargs))
            return self

        def raise_for_status(self):
            pass

        @property
        def content(self):
            return content

    def query(*_):
        return {
            "code": 200,
            "total": 2,
            "rows": [{"itemId": "A", "salesNumber": "0.1"}, {"itemId": "B", "salesNumber": "0.2"}],
        }

    report.test_search_content_export_covers_all_rows(Client(), "https://local.invalid", query, WINDOW)
    assert len(calls) == 2 and calls[1][1]["json"]["pageSize"] == 50


@pytest.mark.parametrize("export_last,expected", [("0.3", "pass"), ("0.4", "fail")])
def test_async_export_compares_later_pages(monkeypatch, export_last, expected):
    content = workbook_bytes([["A", "0.1"], ["B", "0.2"], ["C", export_last]])
    creates, queries = [], []

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"code": 200}

    class Client:
        def post(self, *args, **kwargs):
            creates.append((args, kwargs))
            return Response()

    def query(_endpoint, payload):
        queries.append(payload["pageNum"])
        rows = [
            {"itemId": "A", "salesNumber": "0.1"},
            {"itemId": "B", "salesNumber": "0.2"},
            {"itemId": "C", "salesNumber": "0.3"},
        ]
        start = (payload["pageNum"] - 1) * 2
        return {"code": 200, "total": 3, "rows": rows[start : start + 2]}

    monkeypatch.setattr(report, "_fetch_export_task_page", lambda *a: {"code": 200, "total": 0, "rows": []})
    monkeypatch.setattr(
        report,
        "find_new_export_task",
        lambda *a, **kw: {"id": "new", "status": "1", "fileUrl": "local", "taskName": "local"},
    )
    monkeypatch.setattr(
        report,
        "_download_export_workbook",
        lambda *a, **kw: (content, load_workbook(BytesIO(content), read_only=True, data_only=True)),
    )
    token = "x." + base64.urlsafe_b64encode(b'{"userId":"local"}').decode().rstrip("=") + ".x"

    def execute():
        report._assert_async_export_matches_query(
            Client(), "https://local.invalid", query, {"pageNum": 1, "pageSize": 2}, "sku", 1, token
        )

    if expected == "fail":
        with pytest.raises(AssertionError, match="stable same-filter"):
            execute()
    else:
        execute()
    assert queries == [1, 2, 1, 2] and len(creates) == 1


def test_changed_decimal_snapshots_have_a_reportable_incomplete_result():
    with pytest.raises(pytest.fail.Exception, match="INCOMPLETE: report data changed"):
        report._assert_async_export_matches_observed_snapshots(
            {"A": Decimal("0.3")},
            {"A": Decimal("0.1")},
            {"A": Decimal("0.2")},
            dimension="sku",
            report_type=1,
            task_id="local",
            task_name="local",
            filters={},
            task_conditions={},
            row_counts=(1, 1, 1),
        )
