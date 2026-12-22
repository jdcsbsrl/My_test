"""Offline evidence boundaries for visible order-source reconciliation."""

from decimal import Decimal

import pytest

from modules.auto_test.core.sales_volume_contract import (
    aggregate_orders,
    find_underreported_sku_metrics,
    group_sales_by_sku,
    iter_sku_report_rows,
    sku_report_metrics,
)
from modules.auto_test.tests import test_sales_volume_regression as report

WINDOW = ("2026-11-01 00:00:00", "2026-11-30 23:59:59")


def test_visible_orders_deduplicate_headers_and_preserve_bundle_quantities():
    orders = [{"orderNo": "one"}, {"orderNo": "one"}, {"orderNo": "void", "orderStatus": "6"}]
    details = {
        "one": [
            {"itemId": "parent", "detail": [{"itemId": "A", "quantity": "0.1"}, {"itemId": "A", "quantity": "0.2"}]},
            {"itemId": "A", "quantity": 9, "showRemoveTag": True},
            {"itemId": "B", "quantity": 1, "platformChangeType": "REMOVED"},
        ],
        "void": [{"itemId": "A", "quantity": 99}],
    }
    assert aggregate_orders(orders, details) == {"A": {"sales": Decimal("0.3"), "orders": 1}}


@pytest.mark.parametrize("quantity", [None, True, "", "NaN", "Infinity", "bad"])
def test_invalid_quantity_cannot_prove_a_lower_bound(quantity):
    with pytest.raises(ValueError):
        aggregate_orders([{"orderNo": "one"}], {"one": [{"itemId": "A", "quantity": quantity}]})


def test_conflicting_duplicate_order_is_incomplete():
    with pytest.raises(ValueError, match="Conflicting"):
        aggregate_orders([{"orderNo": "one"}, {"orderNo": "one", "orderStatus": "6"}], {"one": []})


def test_visible_lower_bound_accepts_extra_report_contribution_and_checks_fraction():
    source = {"A": {"sales": Decimal("0.3"), "orders": 1}}
    assert not find_underreported_sku_metrics({"A": {"sales": "0.4", "orders": 2}}, source)
    assert "A" in find_underreported_sku_metrics({"A": {"sales": "0.2", "orders": 2}}, source)
    assert "A" in find_underreported_sku_metrics({}, source)


@pytest.mark.parametrize("value", [None, "", True, "NaN", "Infinity"])
def test_missing_or_invalid_export_quantity_is_not_zero(value):
    with pytest.raises(ValueError):
        group_sales_by_sku([{"itemId": "A", "salesNumber": value}])


def test_sku_report_reads_all_pages_and_preserves_decimal():
    pages = [
        {
            "code": 200,
            "total": 3,
            "rows": [
                {"itemId": "A", "salesNumber": "0.1", "orderQuantity": 1},
                {"itemId": "B", "salesNumber": "0.2", "orderQuantity": 1},
            ],
        },
        {"code": 200, "total": 3, "rows": [{"itemId": "C", "salesNumber": "0.3", "orderQuantity": 2}]},
    ]
    assert sku_report_metrics(lambda n: pages[n - 1], page_size=2) == {
        "A": {"sales": Decimal("0.1"), "orders": 1},
        "B": {"sales": Decimal("0.2"), "orders": 1},
        "C": {"sales": Decimal("0.3"), "orders": 2},
    }


@pytest.mark.parametrize(
    "second,reason",
    [
        ({"code": 200, "total": 4, "rows": []}, "total changed"),
        ({"code": 200, "total": 3, "rows": []}, "Incomplete"),
        ({"code": 200, "total": 3, "rows": [{"itemId": "A", "salesNumber": 1, "orderQuantity": 1}]}, "Duplicate"),
        ({"code": 200, "total": 3, "rows": [{"itemId": " ", "salesNumber": 1, "orderQuantity": 1}]}, "identity"),
        ({"code": 200, "total": 3, "rows": [{"itemId": "C", "salesNumber": "NaN", "orderQuantity": 1}]}, "quantity"),
    ],
)
def test_sku_report_rejects_unreliable_pages(second, reason):
    first = {
        "code": 200,
        "total": 3,
        "rows": [
            {"itemId": "A", "salesNumber": 1, "orderQuantity": 1},
            {"itemId": "B", "salesNumber": 1, "orderQuantity": 1},
        ],
    }
    with pytest.raises(ValueError, match=reason):
        sku_report_metrics(lambda n: first if n == 1 else second, page_size=2)


def test_sku_report_budget_does_not_claim_completeness():
    with pytest.raises(ValueError, match="budget"):
        sku_report_metrics(
            lambda _: {"code": 200, "total": 2, "rows": [{"itemId": "A", "salesNumber": 1, "orderQuantity": 1}]},
            page_size=1,
            max_pages=1,
        )


def test_inventory_reconciliation_reads_later_sku_report_pages(monkeypatch):
    calls = []

    def query(_endpoint, payload):
        page = payload["pageNum"]
        calls.append(page)
        ids = ["A", "B"] if page == 1 else ["C"]
        return {"code": 200, "total": 3, "rows": [{"itemId": sku, "stockNum": "0.3"} for sku in ids]}

    class Inventory:
        def __init__(self, *_args):
            pass

        def list_page(self, payload):
            return {"rows": [{"itemId": payload["itemId"], "stockQty": "0.3"}], "total": 1}

        def assert_success(self, body):
            return body

        def rows(self, body):
            return body["rows"]

    monkeypatch.setattr(report, "InventorySKUAPI", Inventory)
    monkeypatch.setattr(report, "iter_sku_report_rows", lambda fetch: iter_sku_report_rows(fetch, page_size=2))
    report._assert_inventory_matches_report(object(), "https://local.invalid", query, WINDOW, ["store"])
    assert calls == [1, 2]


def test_report_excess_is_not_a_business_failure(capsys):
    def query(_endpoint, _payload):
        return {"code": 200, "total": 1, "rows": [{"itemId": "A", "salesNumber": 5, "orderQuantity": 3}]}

    report._assert_sku_sales_match_order_source(
        query,
        WINDOW,
        ["store"],
        [{"orderNo": "one"}],
        {"one": [{"itemId": "A", "quantity": 2}]},
        object(),
        "https://local.invalid",
    )
    assert '"fullSource": "UNCONFIRMED"' in capsys.readouterr().out


@pytest.mark.parametrize("changed", [False, True])
def test_underreport_is_rechecked_before_confirming_failure(monkeypatch, changed):
    orders = [{"orderNo": "one"}]
    details = {"one": [{"itemId": "A", "quantity": "2.1"}]}
    monkeypatch.setattr(report, "_fetch_order_data", lambda *a, **kw: (orders, details))
    calls = []

    def query(_endpoint, payload):
        calls.append(payload)
        amount = "0.2" if changed and len(calls) > 1 else "0.1"
        return {"code": 200, "total": 1, "rows": [{"itemId": "A", "salesNumber": amount, "orderQuantity": 1}]}

    with pytest.raises((AssertionError, pytest.fail.Exception)) as error:
        report._assert_sku_sales_match_order_source(
            query,
            WINDOW,
            ["store"],
            orders,
            details,
            object(),
            "https://local.invalid",
        )
    assert len(calls) == 2
    assert ("INCOMPLETE" in str(error.value)) is changed


def test_unconfirmed_cross_role_scope_cannot_pass_or_fail_as_business():
    def query(_endpoint, _payload):
        return {"code": 200, "total": 0, "rows": []}

    with pytest.raises(pytest.skip.Exception, match="PARTIAL"):
        report._assert_sku_sales_match_order_source(
            query,
            WINDOW,
            ["store"],
            [{"orderNo": "one"}],
            {"one": [{"itemId": "A", "quantity": 2}]},
            object(),
            "https://local.invalid",
            source_scope_verified=False,
        )


@pytest.mark.parametrize("reference_sales,partial", [(5, False), (6, True)])
def test_cross_role_reconciliation_requires_matching_scoped_report(reference_sales, partial, capsys):
    def query(sales):
        return lambda _endpoint, _payload: {
            "code": 200,
            "total": 1,
            "rows": [{"itemId": "A", "salesNumber": sales, "orderQuantity": 3}],
        }

    def execute():
        report._assert_sku_sales_match_order_source(
            query(5),
            WINDOW,
            ["store"],
            [{"orderNo": "one"}],
            {"one": [{"itemId": "A", "quantity": 2}]},
            object(),
            "https://local.invalid",
            source_scope_verified=False,
            reference_report_query=query(reference_sales),
        )

    if partial:
        with pytest.raises(pytest.skip.Exception, match="PARTIAL"):
            execute()
    else:
        execute()
        assert '"fullSource": "UNCONFIRMED"' in capsys.readouterr().out


@pytest.mark.parametrize("reported,under", [(0, True), (1, False), (2, False)])
def test_category_order_count_is_a_visible_lower_bound(monkeypatch, reported, under):
    class Stores:
        def post(self, *_args, **_kwargs):
            return self

        def raise_for_status(self):
            pass

        def json(self):
            return {"code": 200, "data": [{"id": "store", "storeName": "local"}]}

    def query(endpoint, _payload, **_kwargs):
        if endpoint == report.DIMENSIONS["store"]:
            return {"code": 200, "rows": [{"itemId": "A"}]}
        if endpoint == "queryStoreSalesDimensionExpand":
            return {"code": 200, "data": [{"storeName": "local"}]}
        if endpoint == report.DIMENSIONS["sku"]:
            return {"code": 200, "total": 2, "rows": [{"itemId": "A", "classId": "C"}, {"itemId": "B", "classId": "C"}]}
        return {"code": 200, "total": 1, "rows": [{"classId": "C", "orderNumber": reported}]}

    monkeypatch.setattr(
        report,
        "_fetch_order_data",
        lambda *a, **kw: (
            [{"orderNo": "one"}],
            {"one": [{"itemId": "A", "quantity": 1}, {"itemId": "B", "quantity": 1}]},
        ),
    )
    if under:
        with pytest.raises(pytest.fail.Exception, match="lower bound"):
            report.test_category_distinct_orders_against_order_source(Stores(), "https://local.invalid", query, WINDOW)
    else:
        report.test_category_distinct_orders_against_order_source(Stores(), "https://local.invalid", query, WINDOW)
