"""Regression tests for online product stock queries in the TEST environment."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import allure
import pytest

from modules.auto_test.api.inventory_variant_stock_api import InventoryVariantStockAPI

DATA_FILE = Path(__file__).resolve().parents[3] / "fixtures" / "inventory_variant_stock_test_data.json"
REQUIRED_FIELDS = ("productId", "variantId", "title")
NUMERIC_FIELDS = (
    "availableStock",
    "inboundStock",
    "pendingFulfillment",
    "actualAvailableStock",
    "projectedStock",
)
STOCK_STATES = {"0", "1", "2", "3", "4"}
SORT_CASES = (
    ("availableStock", "asc"),
    ("availableStock", "desc"),
    ("inboundStock", "asc"),
    ("inboundStock", "desc"),
    ("projectedStock", "asc"),
    ("projectedStock", "desc"),
)
STOCK_QUERY_ASSERTION = "[STOCK QUERY ASSERTION]"


@pytest.fixture(scope="module")
def stock_test_data() -> dict[str, Any]:
    with DATA_FILE.open(encoding="utf-8") as stream:
        data = json.load(stream)
    assert isinstance(data, dict)
    assert data.get("storeId") and data.get("customerId") and data.get("productId")
    return data


@pytest.fixture(scope="function")
def stock_api(authenticated_http_client, api_base_url: str) -> InventoryVariantStockAPI:
    return InventoryVariantStockAPI(authenticated_http_client, api_base_url)


def _base_params(data: dict[str, Any]) -> dict[str, str]:
    # The recorded requirement describes storeId or customerId filtering. Keep
    # the primary product checks on one filter so stale/mismatched IDs cannot
    # silently intersect to an empty result.
    return {"storeId": str(data["storeId"])}


def _product_params(data: dict[str, Any]) -> dict[str, str]:
    return {**_base_params(data), "productId": str(data["productId"]), "pageSize": "100", "pageNum": "1"}


def _row_fingerprint(row: dict[str, Any]) -> tuple[str, ...]:
    """Identify one returned stock row without assuming variant-to-SKU uniqueness."""
    return tuple(
        str(row.get(field, ""))
        for field in ("storeId", "productId", "variantId", "platformSku", "stockSku", "skuColorSize")
    )


def _first_product_page(
    stock_api: InventoryVariantStockAPI,
    data: dict[str, Any],
    page_size: int = 100,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Read the current first page; pagination for this endpoint lacks a confirmed API contract."""
    params = {
        **_base_params(data),
        "productId": str(data["productId"]),
        "pageSize": str(page_size),
        "pageNum": "1",
    }
    body = stock_api.query_page(params)
    envelope = stock_api.assert_success(body)
    rows = list(stock_api.rows(body))
    assert len(rows) <= page_size, (
        f"{STOCK_QUERY_ASSERTION} 商品库存首屏超过请求页大小: "
        f"page_size={page_size}, rows={len(rows)}, total={envelope['total']}"
    )
    assert len(rows) == len(
        {_row_fingerprint(row) for row in rows}
    ), f"{STOCK_QUERY_ASSERTION} 商品库存首屏存在重复记录: rows={len(rows)}"
    return envelope, rows


def _assert_product_page_contract(rows: list[dict[str, Any]]) -> None:
    for row in rows:
        for field in REQUIRED_FIELDS:
            assert row.get(field) not in (None, ""), f"{field} 不应为空: {row}"
            assert isinstance(row[field], str), f"{field} 应为字符串: {row}"

        for field in ("stockSku", "platformSku", "skuColorSize", "stockState", "warehouse"):
            if field in row and row[field] is not None:
                assert isinstance(row[field], str), f"{field} 应为字符串: {row}"

        for field in NUMERIC_FIELDS:
            assert field in row, f"响应缺少库存字段 {field}: {row}"
            assert isinstance(row[field], (int, float)), f"{field} 应为数值: {row}"

        assert str(row.get("stockState")) in STOCK_STATES, f"stockState 非法: {row}"
        actual_available = Decimal(str(row["availableStock"])) - Decimal(str(row["pendingFulfillment"]))
        projected_stock = (
            Decimal(str(row["availableStock"]))
            + Decimal(str(row["inboundStock"]))
            - Decimal(str(row["pendingFulfillment"]))
        )
        assert Decimal(str(row["actualAvailableStock"])) == actual_available
        assert Decimal(str(row["projectedStock"])) == projected_stock


@pytest.mark.regression
@pytest.mark.api
@pytest.mark.smoke
@pytest.mark.p0
def test_query_by_product_returns_the_expected_variants(stock_api, stock_test_data) -> None:
    """商品精确查询首屏只返回目标商品，当前页总数与行数一致。"""
    envelope, rows = _first_product_page(stock_api, stock_test_data)

    assert rows, "商品查询应至少返回一条变体"
    assert envelope["total"] >= len(rows)

    for row in rows:
        assert str(row["productId"]) == stock_test_data["productId"]
        assert row["title"] == stock_test_data["title"]
    _assert_product_page_contract(rows)
    allure.attach(
        json.dumps({"total": envelope["total"], "sample": rows[:2]}, ensure_ascii=False, indent=2),
        name="库存查询响应样例",
        attachment_type=allure.attachment_type.JSON,
    )


@pytest.mark.regression
@pytest.mark.api
@pytest.mark.p1
def test_query_by_title_is_case_insensitive(stock_api, stock_test_data) -> None:
    """标题查询应支持忽略大小写的模糊匹配。"""
    body = stock_api.query_page({**_base_params(stock_test_data), "title": "inventory_sync"})
    stock_api.assert_success(body)
    rows = stock_api.rows(body)

    assert rows, f"{STOCK_QUERY_ASSERTION} title=inventory_sync 应有匹配数据"
    assert all("inventory_sync" in str(row.get("title", "")).lower() for row in rows)


@pytest.mark.regression
@pytest.mark.api
@pytest.mark.p1
@pytest.mark.parametrize("stock_status", sorted(STOCK_STATES))
def test_query_by_stock_status_only_returns_the_requested_state(
    stock_api,
    stock_test_data,
    stock_status: str,
) -> None:
    """库存状态过滤只允许返回请求的状态；某状态无数据时保留为空结果。"""
    body = stock_api.query_page(
        {
            **_base_params(stock_test_data),
            "stockStatus": stock_status,
            "pageSize": "100",
            "pageNum": "1",
        }
    )
    stock_api.assert_success(body)
    rows = stock_api.rows(body)

    assert all(str(row.get("stockState")) == stock_status for row in rows)


@pytest.mark.regression
@pytest.mark.api
@pytest.mark.p1
@pytest.mark.parametrize("order_by_column,direction", SORT_CASES)
def test_query_sorting_honors_supported_field_and_direction(
    stock_api,
    stock_test_data,
    order_by_column: str,
    direction: str,
) -> None:
    """支持的库存字段和升降序参数应影响返回行的数值顺序。"""
    body = stock_api.query_page(
        {
            **_product_params(stock_test_data),
            "orderByColumn": [order_by_column],
            "isAsc": [direction],
        }
    )
    envelope = stock_api.assert_success(body)
    rows = stock_api.rows(body)
    assert rows, (
        f"{STOCK_QUERY_ASSERTION} 排序查询没有返回样本: column={order_by_column}, direction={direction}, "
        f"total={envelope['total']}, msg={envelope['msg']}"
    )

    values = [Decimal(str(row[order_by_column])) for row in rows]
    expected = sorted(values, reverse=direction == "desc")
    assert values == expected, f"{order_by_column} {direction} 排序不符合预期: {values}"


@pytest.mark.regression
@pytest.mark.api
@pytest.mark.p1
def test_query_first_page_has_no_duplicate_variants(stock_api, stock_test_data) -> None:
    """The current API contract verifies the returned page without assuming later-page semantics."""
    _, rows = _first_product_page(stock_api, stock_test_data, page_size=20)
    assert rows, "商品库存首屏应返回至少一条变体记录"
    assert all(str(row["productId"]) == stock_test_data["productId"] for row in rows)


@pytest.mark.regression
@pytest.mark.api
@pytest.mark.p1
def test_query_nonexistent_product_returns_empty_rows(stock_api, stock_test_data) -> None:
    """不存在的商品不应返回其他商品数据。"""
    body = stock_api.query_page({**_base_params(stock_test_data), "productId": "999999999999999999"})
    envelope = stock_api.assert_success(body)
    assert envelope["rows"] == []
    assert envelope["total"] == 0


@pytest.mark.regression
@pytest.mark.api
@pytest.mark.smoke
@pytest.mark.p0
def test_query_by_store_id_returns_success_envelope(stock_api, stock_test_data) -> None:
    """Store-only query returns a valid page without intersecting another filter."""
    body = stock_api.query_page({**_base_params(stock_test_data), "pageSize": "100", "pageNum": "1"})
    envelope = stock_api.assert_success(body)

    assert envelope["total"] >= 0
    for row in stock_api.rows(body):
        assert str(row.get("storeId")) == stock_test_data["storeId"]


@pytest.mark.regression
@pytest.mark.api
@pytest.mark.smoke
def test_query_by_customer_id_returns_success_envelope(stock_api, stock_test_data) -> None:
    """Customer-only query returns a valid page independently of storeId."""
    body = stock_api.query_page({"customerId": str(stock_test_data["customerId"]), "pageSize": "100", "pageNum": "1"})
    envelope = stock_api.assert_success(body)
    assert envelope["total"] >= 0
