"""Offline inventory reconciliation pagination checks."""

import pytest

from modules.auto_test.tests import test_sales_volume_regression as report


def install_inventory(monkeypatch, pages):
    calls = []

    class Inventory(report.InventorySKUAPI):
        def list_page(self, payload):
            calls.append(payload["pageNum"])
            return {"code": 200, "data": {"tableDataInfo": pages[payload["pageNum"] - 1]}}

    monkeypatch.setattr(report, "InventorySKUAPI", Inventory)
    return calls


def check_inventory(stock):
    def query(endpoint, payload):
        return {"code": 200, "total": 1, "rows": [{"itemId": "A", "stockNum": stock}]}

    report._assert_inventory_matches_report(
        None, "offline", query, ("2026-11-01 00:00:00", "2026-11-30 23:59:59"), ["store"]
    )


def test_inventory_includes_matching_sku_on_later_pages(monkeypatch):
    calls = install_inventory(
        monkeypatch,
        [
            {"total": 501, "rows": [{"itemId": "B", "stockQty": 1}] * 499 + [{"itemId": "A", "stockQty": 2}]},
            {"total": 501, "rows": [{"itemId": "A", "stockQty": 3}]},
        ],
    )
    check_inventory(5)
    assert calls == [1, 2]


def test_inventory_rejects_total_change_after_matching_page(monkeypatch):
    install_inventory(
        monkeypatch,
        [
            {"total": 501, "rows": [{"itemId": "B", "stockQty": 1}] * 499 + [{"itemId": "A", "stockQty": 2}]},
            {"total": 502, "rows": [{"itemId": "A", "stockQty": 3}]},
        ],
    )
    with pytest.raises(AssertionError, match="total changed"):
        check_inventory(5)


def test_inventory_rejects_empty_page_before_total(monkeypatch):
    install_inventory(monkeypatch, [{"total": 1, "rows": []}])
    with pytest.raises(AssertionError, match="incomplete"):
        check_inventory(0)
