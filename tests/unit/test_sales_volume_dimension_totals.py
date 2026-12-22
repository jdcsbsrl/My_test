"""Offline category-detail aggregation checks."""

import pytest

from modules.auto_test.tests import test_sales_volume_regression as report

WINDOW = ("2026-11-01 00:00:00", "2026-11-30 23:59:59")


def test_category_detail_sales_uses_decimal_arithmetic():
    def query(endpoint, payload):
        if endpoint == report.DIMENSIONS["category"]:
            return {
                "code": 200,
                "total": 1,
                "rows": [{"classId": "C", "salesNumber": "0.3", "stockNumber": "0.3", "orderNumber": 1}],
            }
        assert payload["classIds"] == ["C"]
        return {
            "code": 200,
            "data": [
                {"itemId": "A", "salesNumber": "0.1", "stockNumber": "0.1", "orderNumber": 1},
                {"itemId": "B", "salesNumber": "0.2", "stockNumber": "0.2", "orderNumber": 1},
            ],
        }

    report.test_multistore_category_detail_sales(query, WINDOW, ["store"])


def test_category_detail_rejects_confirmed_sales_difference():
    def query(endpoint, payload):
        if endpoint == report.DIMENSIONS["category"]:
            return {
                "code": 200,
                "total": 1,
                "rows": [{"classId": "C", "salesNumber": "1", "stockNumber": "2", "orderNumber": 1}],
            }
        return {"code": 200, "data": [{"itemId": "A", "salesNumber": "2", "stockNumber": "2", "orderNumber": 1}]}

    with pytest.raises(AssertionError):
        report.test_multistore_category_detail_sales(query, WINDOW, ["store"])
