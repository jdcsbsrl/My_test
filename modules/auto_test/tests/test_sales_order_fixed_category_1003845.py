"""UI regression for sales-order fixed-category requirement 1003845."""

from __future__ import annotations

import json

import pytest
from playwright.sync_api import Error as PlaywrightError, Page, TimeoutError as PlaywrightTimeoutError

from modules.auto_test.core.execution_reporting import checkpoint_execution_status
from modules.auto_test.core.sales_order_delivery_status_regression import ResponseShapeError
from modules.auto_test.core.sales_order_quantity_filter import (
    OrderFilterPage,
    QuantityFilter,
    assess_quantity_filter,
)
from modules.auto_test.pages.sales_order_fixed_category_page import (
    FilterRequestMismatch,
    SalesOrderFixedCategoryPage,
    verify_filter_request,
)

GREATER_VALUES = [1, 2, 3, 4, 5, 6, 10, 15, 20, 30]
EQUAL_VALUES = list(range(1, 11))
MULTI_KIND_VALUES = [1, 2, 3, 4, 5, 6, 10, 15, 20, 30]
MULTI_KIND_EXACT_VALUES = [2, 3, 4, 5, 6]


def _page(logged_in_page: Page, config_manager) -> SalesOrderFixedCategoryPage:
    fixed = SalesOrderFixedCategoryPage(logged_in_page, config_manager.base_url)
    fixed.open()
    return fixed


class FilterBusinessMismatch(AssertionError):
    """A returned order violates a confirmed filter rule."""


def _read_json(response):
    try:
        return response.json()
    except PlaywrightError as exc:
        raise OSError("订单查询响应读取失败") from exc


def _check_response_data(order_response, item_response, condition, record_property):
    order_payload = _read_json(order_response)
    if not isinstance(order_payload, dict):
        raise ResponseShapeError("订单搜索响应结构异常")
    if order_payload.get("code") in (401, "401", 403, "403"):
        raise PermissionError("订单搜索权限不足")
    if order_payload.get("code") not in (200, "200"):
        raise ResponseShapeError("订单搜索业务响应异常")
    request = order_response.request_payload
    page = OrderFilterPage.from_response(request.get("pageNum", 0), order_payload)
    if item_response is None:
        items, read_issue = {"data": {}}, None
    elif item_response.status == 200:
        items, read_issue = _read_json(item_response), None
    else:
        items = {}
        read_issue = "PERMISSION_DENIED" if item_response.status in (401, 403) else "SOURCE_UNAVAILABLE"
    evidence = assess_quantity_filter(
        condition, [page], items, page_size=request.get("pageSize"), max_pages=1, read_issue=read_issue
    )
    # This UI path observes one filtered page. It has no independent candidate universe.
    record_property(f"quantity_filter_{condition.kind}_{condition.value}", json.dumps(evidence.to_report()))
    if evidence.status == "FAIL":
        raise FilterBusinessMismatch(f"固定分类筛选返回不符合条件的订单: {evidence.to_report()}")
    return evidence


def _require_observed_evidence(gaps):
    if gaps:
        pytest.skip(f"固定分类订单证据不足或来源不可用: {gaps}")


@pytest.mark.regression
@pytest.mark.ui
@pytest.mark.p0
@pytest.mark.requirement("1003845")
def test_fixed_category_names_and_options(logged_in_page: Page, config_manager) -> None:
    fixed = _page(logged_in_page, config_manager)
    dropdown_text = fixed.visible_dropdown_text()
    failures: list[str] = []
    if "多产品种类" not in dropdown_text:
        failures.append("缺少名称“多产品种类”")
    if "多产品种类数量" not in dropdown_text:
        failures.append("缺少名称“多产品种类数量”")
    if "多产品指定数量" in dropdown_text:
        failures.append("旧名称“多产品指定数量”仍在显示")
    multi_kind_values = fixed.option_values("多产品种类")
    expected_multi_kind_values = [f"{value}个以上" for value in MULTI_KIND_VALUES]
    if multi_kind_values != expected_multi_kind_values:
        failures.append(f"多产品种类选项错误: {multi_kind_values}")
    fixed.open_fixed_category()
    single_values = fixed.option_values("单产品单数量")
    if single_values != ["正选", "反选"]:
        failures.append(f"单产品单数量选项应为正选/反选，实际: {single_values}")
    fixed.open_fixed_category()
    greater_values = fixed.option_values("产品个数大于")
    if greater_values != [f"{value}个" for value in GREATER_VALUES]:
        failures.append(f"产品个数大于选项错误: {greater_values}")
    fixed.open_fixed_category()
    equal_values = fixed.option_values("产品个数等于")
    if equal_values != [f"{value}个" for value in EQUAL_VALUES]:
        failures.append(f"产品个数等于选项错误: {equal_values}")
    fixed.open_fixed_category()
    exact_values = fixed.option_values("多产品种类数量")
    if exact_values != [f"{value}个" for value in MULTI_KIND_EXACT_VALUES]:
        failures.append(f"多产品种类数量选项错误: {exact_values}")
    assert not failures, "\n".join(failures)


def _run_quantity_filters(fixed, cases, record_property, checkpoints):
    """Verify the requested UI filters and returned rows within the observed page."""
    requests, results, completeness = [], [], []
    failures, read_events = [], []
    completeness_issues = set()
    try:
        for label, option, kind, value, select_type, flag in cases:
            request_checked = False
            try:
                fixed.select_filter(label, option)
                order_response, item_response = fixed.search_responses(select_type, flag)
                verify_filter_request(order_response.request_payload, select_type, flag)
                requests.append("PASS")
                request_checked = True
                evidence = _check_response_data(
                    order_response, item_response, QuantityFilter(kind, value), record_property
                )
                completeness.append(evidence.completeness)
                completeness_issues.update(evidence.issues)
                if evidence.status == "BLOCKED":
                    for event in evidence.issues:
                        if event in {"PERMISSION_DENIED", "SOURCE_UNAVAILABLE", "DETAIL_SOURCE_UNAVAILABLE"}:
                            read_events.append(event)
                            record_property("quantity_filter_read_event", event)
                    results.append("BLOCKED")
                    break
                identity_gaps = {"DUPLICATE_ORDER_NO", "MISSING_ORDER_NO", "PAGE_SIZE_EXCEEDED"}
                observed = evidence.observed_status
                if observed == "PASS" and identity_gaps.intersection(evidence.issues):
                    observed = "PARTIAL"
                if observed in {"PARTIAL", "DATA_NOT_READY"}:
                    # Persist only diagnostic codes and the selected threshold.
                    # Order identities and detail values remain outside the report.
                    codes = [
                        code
                        for code in evidence.issues
                        if isinstance(code, str)
                        and len(code) <= 64
                        and code.isascii()
                        and code.replace("_", "").isalpha()
                        and code.isupper()
                    ]
                    read_events.append(f"filter={kind}/{value} {observed}: {','.join(codes) or 'UNCONFIRMED'}")
                results.append(observed)
            except FilterRequestMismatch as exc:
                requests.append("FAIL")
                results.append("PARTIAL")
                completeness.append("UNCONFIRMED")
                failures.append(str(exc))
            except FilterBusinessMismatch as exc:
                results.append("FAIL")
                completeness.append("UNCONFIRMED")
                failures.append(str(exc))
            except (PermissionError, OSError, PlaywrightTimeoutError, ResponseShapeError, json.JSONDecodeError) as exc:
                if isinstance(exc, PermissionError):
                    event = "PERMISSION_DENIED"
                elif isinstance(exc, (TimeoutError, PlaywrightTimeoutError)):
                    event = "QUERY_TIMEOUT"
                elif isinstance(exc, (ResponseShapeError, json.JSONDecodeError)):
                    event = "RESPONSE_INVALID"
                else:
                    event = "SOURCE_UNAVAILABLE"
                read_events.append(event)
                if not request_checked:
                    requests.append("PARTIAL")
                results.append("PARTIAL" if isinstance(exc, (ResponseShapeError, json.JSONDecodeError)) else "BLOCKED")
                completeness.append("UNCONFIRMED")
                completeness_issues.add(event)
                record_property("quantity_filter_read_event", event)
                break
    finally:
        # A single UI page cannot establish an independent result universe.
        # Preserve this evidence outside the required UI conformity checkpoints.
        record_property(
            "quantity_filter_result_completeness",
            json.dumps(
                {
                    "scope": "independent_result_set",
                    "status": "UNCONFIRMED",
                    "required_for_ui_conformance": False,
                    "observations": len(completeness),
                    "issues": sorted(completeness_issues | {"INDEPENDENT_UNIVERSE_UNAVAILABLE"}),
                }
            ),
        )
        for checkpoint_id, statuses in (
            ("FILTER_REQUEST", requests),
            ("RETURNED_ORDERS", results),
        ):
            ids = tuple(str(i) for i in range(len(statuses)))
            rows = [{"checkpoint_id": key, "status": status} for key, status in zip(ids, statuses)]
            status = checkpoint_execution_status(ids, rows)
            checkpoints.record(
                checkpoint_id,
                status,
                evidence=f"ui:1003845:{checkpoint_id.lower()}",
                reason=(
                    None
                    if status == "PASS"
                    else (
                        " | ".join(
                            (failures if status == "FAIL" else ["UI evidence is incomplete or unavailable"])
                            + read_events
                        )[:1800]
                    )
                ),
            )
    assert not failures, "\n".join(failures)


# These identifiers identify local technical checkpoints. Formal case mapping remains unconfirmed.
@pytest.mark.regression
@pytest.mark.ui
@pytest.mark.p0
@pytest.mark.requirement("1003845")
@pytest.mark.scenario_id("1003845:UI_MULTI_KIND")
@pytest.mark.checkpoint("FILTER_REQUEST")
@pytest.mark.checkpoint("RETURNED_ORDERS")
def test_multi_product_kind_boundaries(logged_in_page: Page, config_manager, record_property, execution_checkpoints):
    fixed = _page(logged_in_page, config_manager)
    cases = [("多产品种类", f"{value}个以上", "multi_kind", value, "28", str(value)) for value in MULTI_KIND_VALUES]
    _run_quantity_filters(fixed, cases, record_property, execution_checkpoints)


@pytest.mark.regression
@pytest.mark.ui
@pytest.mark.p0
@pytest.mark.requirement("1003845")
@pytest.mark.scenario_id("1003845:UI_MULTI_KIND_EXACT")
@pytest.mark.checkpoint("FILTER_REQUEST")
@pytest.mark.checkpoint("RETURNED_ORDERS")
def test_multi_product_kind_exact_counts(logged_in_page: Page, config_manager, record_property, execution_checkpoints):
    fixed = _page(logged_in_page, config_manager)
    cases = [("多产品种类数量", f"{value}个", "35", value, "35", str(value)) for value in MULTI_KIND_EXACT_VALUES]
    _run_quantity_filters(fixed, cases, record_property, execution_checkpoints)


@pytest.mark.regression
@pytest.mark.ui
@pytest.mark.p0
@pytest.mark.requirement("1003845")
@pytest.mark.scenario_id("1003845:UI_COUNT_EQUAL")
@pytest.mark.checkpoint("FILTER_REQUEST")
@pytest.mark.checkpoint("RETURNED_ORDERS")
def test_product_count_equal_all_values(logged_in_page: Page, config_manager, record_property, execution_checkpoints):
    fixed = _page(logged_in_page, config_manager)
    cases = [("产品个数等于", f"{value}个", "52", value, "52", str(value)) for value in EQUAL_VALUES]
    _run_quantity_filters(fixed, cases, record_property, execution_checkpoints)


@pytest.mark.regression
@pytest.mark.ui
@pytest.mark.p0
@pytest.mark.requirement("1003845")
@pytest.mark.scenario_id("1003845:UI_COUNT_GREATER")
@pytest.mark.checkpoint("FILTER_REQUEST")
@pytest.mark.checkpoint("RETURNED_ORDERS")
def test_product_count_greater_all_values(logged_in_page: Page, config_manager, record_property, execution_checkpoints):
    fixed = _page(logged_in_page, config_manager)
    cases = [("产品个数大于", f"{value}个", "51", value, "51", str(value)) for value in GREATER_VALUES]
    _run_quantity_filters(fixed, cases, record_property, execution_checkpoints)


@pytest.mark.regression
@pytest.mark.ui
@pytest.mark.p0
@pytest.mark.requirement("1003845")
@pytest.mark.scenario_id("1003845:UI_SINGLE")
@pytest.mark.checkpoint("FILTER_REQUEST")
@pytest.mark.checkpoint("RETURNED_ORDERS")
def test_single_product_single_quantity_semantics(
    logged_in_page: Page, config_manager, record_property, execution_checkpoints
):
    fixed = _page(logged_in_page, config_manager)
    cases = [("单产品单数量", option, "50", int(flag), "50", flag) for option, flag in (("正选", "1"), ("反选", "0"))]
    _run_quantity_filters(fixed, cases, record_property, execution_checkpoints)
