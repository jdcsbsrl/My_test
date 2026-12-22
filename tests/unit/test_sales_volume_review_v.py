"""Offline regression cases for per-SKU stability and asynchronous row identity."""

import base64
import json
from io import BytesIO

import pytest
from openpyxl import Workbook, load_workbook

from modules.auto_test.tests import test_sales_volume_regression as report

WINDOW = ("2026-11-01 00:00:00", "2026-11-30 23:59:59")


@pytest.mark.parametrize(
    "case", ["stable", "report", "source", "all_changed", "cross_role", "scope", "role_drift", "excess", "orders"]
)
def test_per_sku_recheck(case, monkeypatch, capsys):
    orders = [{"orderNo": "one"}, {"orderNo": "two"}]
    details = {
        "one": [{"itemId": "A", "quantity": 2}, {"itemId": "B", "quantity": 2}],
        "two": [{"itemId": "A", "quantity": 1}, {"itemId": "B", "quantity": 1}],
    }
    rechecked = {key: [dict(row) for row in rows] for key, rows in details.items()}
    if case == "source":
        rechecked["one"][1]["quantity"] = 3
    if case == "all_changed":
        rechecked["one"][0]["quantity"] = 3
        rechecked["one"][1]["quantity"] = 3
    monkeypatch.setattr(report, "_fetch_order_data", lambda *a, **kw: (orders, rechecked))
    calls = []

    def query(_endpoint, _payload):
        calls.append(1)
        second = len(calls) > 1
        a = 4 if case == "excess" else 3 if case == "orders" else 1
        b = 2 if second and case in ("report", "cross_role", "all_changed") else 1
        return {
            "code": 200,
            "total": 2,
            "rows": [
                {"itemId": "A", "salesNumber": a, "orderQuantity": 1 if case == "orders" else 2},
                {"itemId": "B", "salesNumber": b, "orderQuantity": 2},
            ],
        }

    def reference(endpoint, payload):
        if case == "role_drift":
            return {
                "code": 200,
                "total": 2,
                "rows": [
                    {"itemId": "A", "salesNumber": 1, "orderQuantity": 2},
                    {"itemId": "B", "salesNumber": 1 if len(calls) == 1 else 7, "orderQuantity": 2},
                ],
            }
        if case == "scope":
            return {
                "code": 200,
                "total": 2,
                "rows": [
                    {"itemId": "A", "salesNumber": 7, "orderQuantity": 2},
                    {"itemId": "B", "salesNumber": 7, "orderQuantity": 2},
                ],
            }
        return (
            query(endpoint, payload)
            if case != "cross_role"
            else {
                "code": 200,
                "total": 2,
                "rows": [
                    {"itemId": "A", "salesNumber": 1, "orderQuantity": 2},
                    {"itemId": "B", "salesNumber": 1 if len(calls) == 1 else 2, "orderQuantity": 2},
                ],
            }
        )

    def execute():
        report._assert_sku_sales_match_order_source(
            query,
            WINDOW,
            ["store"],
            orders,
            details,
            object(),
            "https://local.invalid",
            source_scope_verified=case not in ("cross_role", "scope", "role_drift"),
            reference_report_query=reference if case in ("cross_role", "scope", "role_drift") else None,
        )

    if case == "excess":
        # A is above its bound; B remains below it.
        with pytest.raises(AssertionError):
            execute()
    elif case in ("all_changed",):
        with pytest.raises(pytest.fail.Exception, match="INCOMPLETE"):
            execute()
    elif case in ("scope", "role_drift"):
        with pytest.raises(pytest.skip.Exception, match="PARTIAL"):
            execute()
    else:
        with pytest.raises(AssertionError, match="STABLE_SOURCE_REPORT_MISMATCH"):
            execute()
        output = capsys.readouterr().out
        diagnostic = json.loads(output.split("SALES_VOLUME_RECONCILIATION_MISMATCH ", 1)[1].splitlines()[0])
        assert diagnostic["mismatches"]["A"]["decision"]["confirmed"]
        if case in ("report", "source", "cross_role"):
            assert not diagnostic["mismatches"]["B"]["decision"]["confirmed"]


def _workbook(rows):
    book = Workbook()
    book.active.append(["库存SKU", "销量"])
    for row in rows:
        book.active.append(row)
    stream = BytesIO()
    book.save(stream)
    book.close()
    return stream.getvalue()


@pytest.mark.parametrize(
    "case", ["zero_duplicate", "split", "stable", "changed_match", "changed_after", "changed_split"]
)
def test_async_sku_export_requires_row_identity_and_count(case, monkeypatch):
    before = [("A", "0.1"), ("B", "0.2"), ("C", "0.3")]
    after = before if not case.startswith("changed") else [("A", "0.2"), ("B", "0.2"), ("C", "0.3")]
    rows = list(before)
    if case == "changed_after":
        rows = list(after)
    if case == "zero_duplicate":
        rows.append(("A", "0"))
    if case in ("split", "changed_split"):
        rows = [("A", "0.05"), ("A", "0.05"), *before[1:]]
    content = _workbook(rows)
    queries, creates = [], []

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"code": 200}

    class Client:
        def post(self, *args, **kwargs):
            creates.append(1)
            return Response()

    def query(_endpoint, payload):
        if payload["pageNum"] == 1:
            queries.append(1)
        snapshot = before if len(queries) == 1 else after
        start = (payload["pageNum"] - 1) * 2
        return {
            "code": 200,
            "total": len(snapshot),
            "rows": [{"itemId": sku, "salesNumber": value} for sku, value in snapshot[start : start + 2]],
        }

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

    if case in ("zero_duplicate", "split", "changed_split"):
        with pytest.raises((AssertionError, pytest.fail.Exception)):
            execute()
    else:
        execute()
    assert len(creates) == 1 and len(queries) == 2


def test_other_dimensions_do_not_assume_unique_sku_rows():
    result = report._assert_async_export_matches_observed_snapshots(
        {"A": 3},
        {"A": 3},
        {"A": 3},
        dimension="store",
        report_type=2,
        task_id="local",
        task_name="local",
        filters={},
        task_conditions={},
        row_counts=(2, 1, 1),
    )
    assert result["status"] == "stable_snapshot_match"


def test_normal_export_rejects_duplicate_zero_row(monkeypatch):
    content = _workbook([("A", "1"), ("A", "0")])

    class Client:
        def post(self, *args, **kwargs):
            return self

        def raise_for_status(self):
            pass

        @property
        def content(self):
            return content

    def query(*args):
        return {"code": 200, "total": 1, "rows": [{"itemId": "A", "salesNumber": "1"}]}

    with pytest.raises(AssertionError, match="not full result"):
        report.test_search_content_export_covers_all_rows(Client(), "https://local.invalid", query, WINDOW)
