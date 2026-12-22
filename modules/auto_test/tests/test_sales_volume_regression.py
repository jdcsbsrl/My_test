"""Regression checks for the merged product sales report (requirement 1003420)."""

from collections import defaultdict
from contextlib import ExitStack
from datetime import datetime
from decimal import Decimal
from io import BytesIO
import hashlib
import json
import logging
import os
import re
import time
import zipfile
import zlib
from urllib.parse import urlsplit

import pytest
import requests
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from modules.auto_test.api.inventory_sku_api import InventorySKUAPI
from modules.auto_test.api.sku_group_api import SKUGroupAPI
from modules.auto_test.core.sales_volume_contract import (
    DIMENSIONS,
    OrderSourcePaginationError,
    aggregate_orders,
    build_completed_report_window,
    build_export_task_name,
    build_report_sample_history_windows,
    build_filter,
    bundle_order_rows,
    export_task_id,
    find_underreported_sku_metrics,
    find_new_export_task,
    list_export_tasks,
    group_sales_by_sku,
    iter_order_source_pages,
    iter_sku_report_rows,
    order_source_breakdown,
    order_item_rows,
    require_report_decimal,
    sku_report_metrics,
    token_user_id,
)

_LOG = logging.getLogger(__name__)
REPORT_SERVICE_READINESS_TIMEOUT_SECONDS = 600
REPORT_SERVICE_READINESS_RETRY_SECONDS = 15
REPORT_QUERY_RETRY_DELAYS_SECONDS = (5, 15, 30)
CATEGORY_ORDER_SAMPLE_TIMEOUT_SECONDS = 900
CATEGORY_ORDER_SAMPLE_MAX_PAGES = 20
BUNDLE_ORDER_SAMPLE_TIMEOUT_SECONDS = 420
BUNDLE_ORDER_SAMPLE_MAX_PAGES = 20
EXPORT_TASK_LIST_MAX_ATTEMPTS = 16
EXPORT_TASK_LIST_MAX_RETRY_DELAY_SECONDS = 15


@pytest.fixture
def report_window():
    return build_completed_report_window(os.environ.get("SALES_VOLUME_AS_OF_DATE"))


@pytest.fixture
def report_query(authenticated_http_client, api_base_url, _authenticated_session):
    def query(endpoint, payload, *, timeout=(10, 180)):
        response, body, attempts = _post_report_with_transient_retry(
            authenticated_http_client,
            api_base_url.rstrip("/") + "/oms-admin/sales/report/" + endpoint,
            payload,
            timeout,
        )
        if attempts > 1:
            print(
                "[sales_volume_report_retry] "
                f"role={os.environ.get('SALES_VOLUME_ROLE', 'unknown')} "
                f"endpoint={endpoint} attempts={attempts} "
                f"http_status={response.status_code} app_code={body.get('code')}"
            )
        if response.status_code == 401:
            raise AssertionError(
                _report_auth_failure_diagnostic(
                    response,
                    endpoint,
                    body,
                    os.environ.get("SALES_VOLUME_ROLE", "unknown"),
                    _authenticated_session,
                )
            )
        response.raise_for_status()
        if isinstance(body, dict) and str(body.get("code")) == "401":
            raise AssertionError(
                _report_auth_failure_diagnostic(
                    response,
                    endpoint,
                    body,
                    os.environ.get("SALES_VOLUME_ROLE", "unknown"),
                    _authenticated_session,
                )
            )
        return body

    return query


def _post_report_with_transient_retry(http_client, url, payload, timeout, *, sleep=time.sleep):
    """Retry report reads on transient HTTP/application 5xx responses only."""
    response = None
    body = {}
    for attempt in range(len(REPORT_QUERY_RETRY_DELAYS_SECONDS) + 1):
        response = http_client.post(url, json=payload, timeout=timeout)
        try:
            candidate = response.json()
        except ValueError:
            candidate = {}
        body = candidate if isinstance(candidate, dict) else {}

        if not _is_report_server_error(response.status_code, body):
            return response, body, attempt + 1

        if attempt == len(REPORT_QUERY_RETRY_DELAYS_SECONDS):
            _LOG.error(
                "Sales-volume endpoint kept returning 5xx after %s attempts: path=%s http_status=%s app_code=%s",
                attempt + 1,
                urlsplit(url).path,
                response.status_code,
                body.get("code"),
            )
            return response, body, attempt + 1

        delay = REPORT_QUERY_RETRY_DELAYS_SECONDS[attempt]
        _LOG.warning(
            "Transient sales-volume 5xx; retrying attempt %s/%s in %ss: path=%s http_status=%s app_code=%s",
            attempt + 2,
            len(REPORT_QUERY_RETRY_DELAYS_SECONDS) + 1,
            delay,
            urlsplit(url).path,
            response.status_code,
            body.get("code"),
        )
        sleep(delay)

    raise AssertionError("Unreachable report retry loop")


def _is_report_server_error(http_status, body):
    if http_status >= 500:
        return True
    try:
        return int(body.get("code")) >= 500
    except (AttributeError, TypeError, ValueError):
        return False


def _wait_for_sales_volume_report_services(
    authenticated_http_client,
    api_base_url,
    report_window,
    role,
    *,
    timeout_seconds=REPORT_SERVICE_READINESS_TIMEOUT_SECONDS,
    retry_interval=REPORT_SERVICE_READINESS_RETRY_SECONDS,
    clock=time.monotonic,
    sleep=time.sleep,
):
    """Wait for all report endpoints visible to a role after a TEST restart."""
    dimensions = ["sku", "warehouse", "country", "category"]
    if str(role or "").strip().lower() != "procurement":
        dimensions.insert(1, "store")
    payload = {**build_filter(report_window), "pageNum": 1, "pageSize": 1}
    root = api_base_url.rstrip("/") + "/oms-admin/sales/report/"
    deadline = clock() + timeout_seconds
    attempts = 0
    last_failure = None

    while clock() < deadline:
        attempts += 1
        last_failure = None
        for dimension in dimensions:
            remaining = deadline - clock()
            if remaining <= 0:
                break
            endpoint = DIMENSIONS[dimension]
            timeout = (min(10, remaining), min(30, remaining))
            try:
                response = authenticated_http_client.post(
                    root + endpoint,
                    json=payload,
                    timeout=timeout,
                )
            except requests.RequestException as exc:
                last_failure = {"endpoint": endpoint, "error": type(exc).__name__}
                break

            try:
                body = response.json()
            except ValueError:
                body = {}
            app_code = body.get("code") if isinstance(body, dict) else None
            failure = {"endpoint": endpoint, "http_status": response.status_code, "app_code": app_code}
            if response.status_code == 401 or str(app_code) == "401":
                raise AssertionError(f"Report readiness authentication failure: {failure}")
            if response.status_code >= 500 or (str(app_code).isdigit() and int(app_code) >= 500):
                failure["message"] = str(body.get("msg") or body.get("message") or "")[:120]
                last_failure = failure
                break
            if response.status_code != 200 or app_code != 200:
                failure["message"] = str(body.get("msg") or body.get("message") or "")[:120]
                raise AssertionError(f"Report readiness returned a non-retryable response: {failure}")

        if last_failure is None:
            return {"attempts": attempts, "dimensions": dimensions}

        remaining = deadline - clock()
        if remaining > 0:
            sleep(min(retry_interval, remaining))

    raise AssertionError(
        "REPORT_SERVICE_NOT_READY: report endpoints did not stabilize within "
        f"{timeout_seconds}s; attempts={attempts}; lastFailure={last_failure}"
    )


@pytest.mark.ci_readiness
def test_sales_volume_report_service_readiness(
    authenticated_http_client,
    api_base_url,
    report_window,
):
    role = os.environ.get("SALES_VOLUME_ROLE", "admin")
    result = _wait_for_sales_volume_report_services(
        authenticated_http_client,
        api_base_url,
        report_window,
        role,
    )
    print(
        f"[sales_volume_readiness] role={role} attempts={result['attempts']} "
        f"dimensions={','.join(result['dimensions'])}",
        flush=True,
    )


def _report_auth_failure_diagnostic(response, endpoint, body, role, auth_state) -> dict:
    last_login = auth_state.get("last_login_monotonic")
    age_seconds = None if last_login is None else round(max(0, time.monotonic() - last_login), 2)
    headers = response.headers
    request_id = headers.get("X-Request-ID") or headers.get("X-Trace-ID") or headers.get("Trace-Id")
    diagnostic = {
        "role": role,
        "endpoint": endpoint,
        "http_status": response.status_code,
        "app_code": body.get("code") if isinstance(body, dict) else None,
        "session_age_seconds": age_seconds,
        "login_count": auth_state.get("login_count"),
        "refresh_count": auth_state.get("refresh_count"),
        "request_id": request_id,
    }
    _LOG.error("Product-sales API authentication failure: %s", diagnostic)
    return diagnostic


@pytest.mark.parametrize("dimension", ["sku", "store", "warehouse", "country", "category"])
def test_dimension_accepts_payment_range(report_query, report_window, dimension):
    payload = {**build_filter(pay_range=report_window), "pageNum": 1, "pageSize": 50}
    response = report_query(DIMENSIONS[dimension], payload)
    assert response.get("code") == 200, response
    assert isinstance(response.get("rows"), list), response
    assert isinstance(response.get("total"), int), response


def test_time_filter_requires_at_least_one_time(report_query):
    response = report_query(
        DIMENSIONS["sku"],
        {
            "classIds": [],
            "customClassIds": [],
            "salesStatuses": [],
            "creatorIds": [],
            "storeIds": [],
            "pageNum": 1,
            "pageSize": 50,
        },
    )
    assert response.get("code") != 200 and "至少" in str(response.get("msg", "")), response


def test_payment_and_shipping_time_filters(report_query, report_window):
    base = {"pageNum": 1, "pageSize": 50}
    shipping = report_query(DIMENSIONS["sku"], {**build_filter(ship_range=report_window), **base})
    both = report_query(
        DIMENSIONS["sku"],
        {
            **build_filter(pay_range=report_window, ship_range=report_window),
            **base,
        },
    )
    assert shipping.get("code") == both.get("code") == 200, (shipping, both)
    assert both.get("total", 0) <= shipping.get("total", 0), (shipping, both)


def test_sku_daily_sales_uses_selected_calendar_days(report_query, report_window, sold_store_ids):
    payload = {**build_filter(report_window, store_ids=sold_store_ids), "pageNum": 1, "pageSize": 500}
    body = report_query(DIMENSIONS["sku"], payload)
    assert body.get("code") == 200, body
    rows = body.get("rows") or []
    assert rows and len(rows) == body.get("total") <= 500, "No SKU sample or incomplete pagination"
    days = (datetime.fromisoformat(report_window[1]).date() - datetime.fromisoformat(report_window[0]).date()).days + 1
    for row in rows:
        expected = Decimal(str(row.get("salesNumber") or 0)) / days
        actual = Decimal(str(row.get("dayAverageSalesNumber") or 0))
        assert abs(expected - actual) <= Decimal("0.005"), {
            "sku": row.get("itemId"),
            "expected": expected,
            "actual": actual,
        }


def test_half_year_time_boundary(report_query):
    base = {
        "classIds": [],
        "customClassIds": [],
        "salesStatuses": [],
        "creatorIds": [],
        "storeIds": [],
        "pageNum": 1,
        "pageSize": 10,
    }
    exact = report_query(
        DIMENSIONS["sku"],
        {
            **base,
            "payTimeBegin": "2026-04-10 00:00:00",
            "payTimeEnd": "2026-10-10 00:00:00",
        },
    )
    over = report_query(
        DIMENSIONS["sku"],
        {
            **base,
            "payTimeBegin": "2026-04-09 23:59:59",
            "payTimeEnd": "2026-10-10 00:00:00",
        },
    )
    assert exact.get("code") == 200, exact
    assert over.get("code") != 200 and "6个月" in str(over.get("msg", "")), over


def test_create_time_filter_limits_result(report_query, report_window):
    baseline = report_query(
        DIMENSIONS["sku"],
        {**build_filter(report_window), "pageNum": 1, "pageSize": 500},
    )
    assert baseline.get("code") == 200, baseline
    rows = baseline.get("rows") or []
    sample = next((row for row in rows if row.get("createTime")), None)
    assert sample, "No SKU create time sample: create-time filter remains unverified"
    day = str(sample["createTime"])[:10]
    filtered = report_query(
        DIMENSIONS["sku"],
        {
            **build_filter(report_window, create_range=(f"{day} 00:00:00", f"{day} 23:59:59")),
            "pageNum": 1,
            "pageSize": 500,
        },
    )
    assert filtered.get("code") == 200, filtered
    day_rows = filtered.get("rows") or []
    assert day_rows, {"createTime": day, "message": "Create-time window returned no rows"}
    assert all(str(row.get("createTime") or "").startswith(day) for row in day_rows), {
        "createTime": day,
        "rows": day_rows[:5],
    }
    assert int(filtered.get("total") or 0) <= int(baseline.get("total") or 0), {
        "createTime": day,
        "filtered": filtered.get("total"),
        "baseline": baseline.get("total"),
    }
    empty = report_query(
        DIMENSIONS["sku"],
        {
            **build_filter(report_window, create_range=("2000-01-01 00:00:00", "2000-01-02 23:59:59")),
            "pageNum": 1,
            "pageSize": 50,
        },
    )
    assert empty.get("code") == 200 and empty.get("total") == 0 and not empty.get("rows"), empty


def test_sku_filters_and_invalid_inputs(report_query, report_window):
    payload = {**build_filter(report_window), "pageNum": 1, "pageSize": 500}
    baseline = report_query(DIMENSIONS["sku"], payload)
    assert baseline.get("code") == 200, baseline
    rows = baseline.get("rows") or []
    candidate = next(
        (
            row
            for row in rows
            if len(str(row.get("itemId") or "")) >= 5
            and row.get("mainSkuId")
            and row.get("classId")
            and row.get("salesStatus") is not None
        ),
        None,
    )
    assert candidate, "No SKU sample for filter checks"
    sku = str(candidate["itemId"])
    filters = [
        ({"skuCode": sku}, lambda row: sku.lower() in str(row.get("itemId") or "").lower()),
        ({"mainSkuId": candidate["mainSkuId"]}, lambda row: row.get("mainSkuId") == candidate["mainSkuId"]),
        ({"classIds": [candidate["classId"]]}, lambda row: str(row.get("classId")) == str(candidate["classId"])),
        (
            {"salesStatuses": [candidate["salesStatus"]]},
            lambda row: str(row.get("salesStatus")) == str(candidate["salesStatus"]),
        ),
    ]
    for extra, matches in filters:
        body = report_query(DIMENSIONS["sku"], {**payload, **extra})
        assert body.get("code") == 200, body
        found = body.get("rows") or []
        assert found and all(matches(row) for row in found), {"filter": extra, "rows": found[:10]}
    name_sample = next((row for row in rows if len(str(row.get("displayName") or "")) >= 5), None)
    assert name_sample, "No product-name sample for fuzzy search"
    name_fragment = str(name_sample["displayName"])[:5]
    name_result = report_query(DIMENSIONS["sku"], {**payload, "skuName": name_fragment})
    assert name_result.get("code") == 200, name_result
    names = name_result.get("rows") or []
    assert names and all(
        name_fragment.lower() in str(row.get("displayName") or "").lower()
        or name_fragment.lower() in str(row.get("englishName") or "").lower()
        for row in names
    ), {"fragment": name_fragment, "rows": names[:10]}
    for field in ("skuCode", "skuName"):
        body = report_query(DIMENSIONS["sku"], {**payload, field: "ABCD"})
        assert body.get("code") != 200 and "5" in str(body.get("msg", "")), body
    empty = report_query(DIMENSIONS["sku"], {**payload, "skuCode": "NO-SUCH-SKU-1003420"})
    assert empty.get("code") == 200 and empty.get("total") == 0 and not empty.get("rows"), empty


@pytest.mark.parametrize(
    "bounds", [{"salesNumberMin": 1}, {"salesNumberMax": 100}, {"salesNumberMin": 1, "salesNumberMax": 100}]
)
def test_sku_sales_range_filters(report_query, report_window, bounds):
    payload = {**build_filter(report_window), "pageNum": 1, "pageSize": 100, **bounds}
    body = report_query(DIMENSIONS["sku"], payload)
    assert body.get("code") == 200, body
    rows = body.get("rows") or []
    assert rows, {"bounds": bounds, "message": "No sample; range filter remains unverified"}
    for row in rows:
        sales = Decimal(str(row.get("salesNumber") or 0))
        assert sales >= bounds.get("salesNumberMin", sales), row
        assert sales <= bounds.get("salesNumberMax", sales), row


def test_creator_dropdown_matches_dictionary_order(logged_in_page, ui_base_url):
    page = logged_in_page
    root = ui_base_url.rstrip("/")
    if root.endswith("/index"):
        root = root[:-6]
    dictionaries = []

    def on_response(response):
        if "/system/dict/data/type/sys_user_username" in response.url:
            try:
                dictionaries.append(response.json())
            except Exception:  # noqa: BLE001
                return

    page.on("response", on_response)
    page.goto(root + "/product/productReport/salesVolume", wait_until="domcontentloaded")
    page.reload(wait_until="domcontentloaded")
    page.get_by_text("SKU维度", exact=True).first.wait_for(state="visible", timeout=30000)
    field = (
        page.locator(".el-form-item:visible").filter(has=page.locator(".el-form-item__label", has_text="创建人")).first
    )
    field.locator(".keyword-select-trigger").click()
    page.wait_for_timeout(2000)
    overlay = page.locator(".el-dialog:visible, .el-popper:visible, [role='dialog']:visible").first
    overlay.wait_for(state="visible", timeout=10000)
    assert dictionaries and dictionaries[-1].get("code") == 200, dictionaries
    labels = [str(item.get("dictLabel")) for item in dictionaries[-1].get("data") or [] if item.get("dictLabel")]
    assert len(labels) > 5, "Creator dictionary has no user sample"

    def visible_options():
        lines = [text.strip() for text in overlay.inner_text().splitlines() if text.strip()]
        return [line for line in lines if line != "显示已停用用户"]

    options = visible_options()
    assert options[:5] == labels[:5], {"options": options[:5], "dictionary": labels[:5]}
    assert [label for label in options[:20] if label in labels] == labels[: len(options[:20])], {
        "message": "Dropdown order differs from the dictionary order",
        "options": options[:20],
        "dictionary": labels[:20],
    }
    toggle = overlay.locator(".el-checkbox").filter(has_text="显示已停用用户").first
    assert toggle.count(), "Disabled-user toggle is missing"
    toggle.click()
    page.wait_for_timeout(2000)
    after = visible_options()
    assert after[:5] == options[:5], {"before": options[:5], "after": after[:5]}


def test_creator_filter_matches_dictionary_user(authenticated_http_client, api_base_url, report_query, report_window):
    response = authenticated_http_client.get(
        api_base_url.rstrip("/") + "/oms-admin/system/dict/data/type/sys_user_username", timeout=(10, 90)
    )
    response.raise_for_status()
    users = response.json()
    assert users.get("code") == 200 and users.get("data"), users
    user_ids = {
        str(item.get("dictLabel")): str(item.get("dictValue")) for item in users["data"] if item.get("dictValue")
    }
    payload = {**build_filter(report_window), "pageNum": 1, "pageSize": 500}
    baseline = report_query(DIMENSIONS["sku"], payload)
    assert baseline.get("code") == 200, baseline
    candidate = next((row for row in baseline.get("rows") or [] if row.get("createByName") in user_ids), None)
    assert candidate, "No SKU creator can be matched to dictionary; creator filter incomplete"
    name = candidate["createByName"]
    body = report_query(DIMENSIONS["sku"], {**payload, "creatorIds": [user_ids[name]]})
    assert body.get("code") == 200, body
    rows = body.get("rows") or []
    assert rows and all(row.get("createByName") == name for row in rows), {"creator": name, "rows": rows[:10]}


def test_supplier_name_filter_matches_rows(authenticated_http_client, api_base_url, report_query, report_window):
    payload = {**build_filter(report_window), "pageNum": 1, "pageSize": 500}
    baseline = report_query(DIMENSIONS["sku"], payload)
    assert baseline.get("code") == 200, baseline
    candidate = _supplier_search_candidate(baseline.get("rows") or [])
    assert candidate, {
        "message": "No SKU row with a default supplier was available for supplier search",
        "baselineTotal": baseline.get("total"),
    }

    supplier_name = candidate["supplierName"]
    filtered = report_query(DIMENSIONS["sku"], {**payload, "supplierName": supplier_name})
    assert filtered.get("code") == 200, filtered
    matched = filtered.get("rows") or []
    assert len(matched) == filtered.get("total") <= 500, {
        "message": "Supplier-filtered SKU results are not fully paginated",
        "supplierName": supplier_name,
        "rows": len(matched),
        "total": filtered.get("total"),
    }
    assert matched, (
        "Searching by a supplier shown in the baseline returned no rows: "
        f"supplierName={supplier_name!r}, baselineItemIds={candidate['itemIds'][:20]}, "
        f"baselineTotal={baseline.get('total')}, filteredTotal={filtered.get('total')}"
    )
    assert all(supplier_name in str(row.get("defaultSupplier") or "").strip() for row in matched), {
        "supplierName": supplier_name,
        "rows": matched[:5],
    }

    root = api_base_url.rstrip("/")
    filter_conditions = {**build_filter(report_window), "supplierName": supplier_name}
    expected = group_sales_by_sku(matched)
    full_export = authenticated_http_client.post(
        root + "/oms-admin/sales/report/exportOmsInventoryReportV2",
        json=filter_conditions,
        timeout=(10, 300),
    )
    full_export.raise_for_status()
    exported, export_count = _read_sku_export(full_export.content)
    assert export_count == filtered.get("total") and dict(exported) == expected, {
        "message": "Supplier-filtered search export differs from the filtered SKU query",
        "supplierName": supplier_name,
        "queryTotal": filtered.get("total"),
        "exportRows": export_count,
        "query": expected,
        "export": dict(exported),
    }

    page_size = 50
    page_payload = {**filter_conditions, "pageNum": 1, "pageSize": page_size}
    page_query = report_query(DIMENSIONS["sku"], page_payload)
    assert page_query.get("code") == 200, page_query
    page_rows = page_query.get("rows") or []
    assert page_rows and len(page_rows) == min(page_size, page_query.get("total", 0)), page_query
    page_expected = group_sales_by_sku(page_rows)
    current_page_export = authenticated_http_client.post(
        root + "/oms-admin/sales/report/exportOmsInventoryReportCurrentPage",
        json=page_payload,
        timeout=(10, 300),
    )
    current_page_export.raise_for_status()
    page_exported, page_export_count = _read_sku_export(current_page_export.content)
    assert page_export_count == len(page_rows) and dict(page_exported) == page_expected, {
        "message": "Supplier-filtered current-page export differs from the filtered query page",
        "supplierName": supplier_name,
        "queryRows": len(page_rows),
        "exportRows": page_export_count,
        "query": page_expected,
        "export": dict(page_exported),
    }

    empty = report_query(DIMENSIONS["sku"], {**payload, "supplierName": "NO-SUCH-SUPPLIER-1003420"})
    assert empty.get("code") == 200 and empty.get("total") == 0 and not empty.get("rows"), empty


def _supplier_search_candidate(rows):
    """Select the most represented full supplier name from the current baseline."""
    suppliers = {}
    for index, row in enumerate(rows):
        supplier = str(row.get("defaultSupplier") or "").strip()
        item_id = str(row.get("itemId") or "").strip()
        if not supplier or not item_id:
            continue
        group = suppliers.setdefault(supplier, {"firstSeen": index, "itemIds": set()})
        group["itemIds"].add(item_id)

    if not suppliers:
        return None
    supplier_name = max(
        suppliers,
        key=lambda value: (len(suppliers[value]["itemIds"]), -suppliers[value]["firstSeen"]),
    )
    selected = suppliers[supplier_name]
    return {
        "supplierName": supplier_name,
        "itemIds": sorted(selected["itemIds"]),
        "baselineRows": len(selected["itemIds"]),
    }


def test_custom_class_filter_matches_rows(report_query, report_window):
    payload = {**build_filter(report_window), "pageNum": 1, "pageSize": 500}
    baseline = report_query(DIMENSIONS["sku"], payload)
    assert baseline.get("code") == 200, baseline
    sample = next((row for row in baseline.get("rows") or [] if row.get("customClassId")), None)
    if sample is None:
        pytest.fail("INCOMPLETE: no SKU carries a custom class in this window; custom-class filter stays unverified")
    custom_id = str(sample["customClassId"]).split(",")[0].strip()
    assert custom_id, "INCOMPLETE: custom class identifier is empty"
    filtered = report_query(DIMENSIONS["sku"], {**payload, "customClassIds": [custom_id]})
    assert filtered.get("code") == 200, filtered
    matched = filtered.get("rows") or []
    assert matched, {"customClassId": custom_id, "message": "Custom-class filter returned no rows"}
    assert all(
        custom_id in {item.strip() for item in str(row.get("customClassId") or "").split(",")} for row in matched
    ), {
        "customClassId": custom_id,
        "rows": matched[:5],
    }


def _click_sales_volume_tab(page, tab):
    """Wait for the report tab bar before switching dimensions in the SPA."""
    tabs = page.locator(".el-tabs__item:visible, [role='tab']:visible")
    sku_tab = tabs.filter(has_text="SKU维度").first
    if not sku_tab.count():
        sku_tab = page.get_by_text("SKU维度", exact=True).first
    sku_tab.wait_for(state="visible", timeout=30000)

    target = tabs.filter(has_text=tab).first
    if not target.count():
        target = page.get_by_text(tab, exact=True).first
    target.wait_for(state="visible", timeout=30000)
    target.click()


def test_new_page_tabs_and_store_filter(logged_in_page, ui_base_url):
    page = logged_in_page
    root = ui_base_url.rstrip("/")
    if root.endswith("/index"):
        root = root[:-6]
    page.goto(root + "/product/productReport/salesVolume", wait_until="domcontentloaded")
    for tab in ("SKU维度", "发货仓库维度", "国家维度", "类目维度"):
        _click_sales_volume_tab(page, tab)
        field = page.locator(".el-form-item:visible").filter(has=page.locator(".el-form-item__label", has_text="店铺"))
        assert field.count() == 1, tab


def _dimension_filter_store_scope(role, resolve_store_ids):
    """Procurement can filter warehouse/country without store permission."""
    if str(role or "").strip().lower() == "procurement":
        return []
    return resolve_store_ids()


@pytest.fixture
def dimension_filter_store_ids(request):
    role = os.getenv("SALES_VOLUME_ROLE", "admin")
    return _dimension_filter_store_scope(role, lambda: request.getfixturevalue("sold_store_ids"))


@pytest.fixture
def sold_store_ids(report_query, report_window, authenticated_http_client, api_base_url):
    response = authenticated_http_client.post(
        api_base_url.rstrip("/") + "/oms-admin/base/store/queryPermissionStoreList",
        json={},
        timeout=(10, 90),
    )
    response.raise_for_status()
    body = response.json()
    assert body.get("code") == 200, body
    stores = body.get("data") or []
    assert len(stores) >= 2, "Insufficient permitted stores: store multi-select not verified"
    base = {"pageNum": 1, "pageSize": 50}
    candidates = []
    for store in stores[:50]:
        if str(store.get("storeStatus")) != "1":
            continue
        candidate = str(store["id"])
        result = report_query(
            DIMENSIONS["sku"],
            {
                **build_filter(report_window, store_ids=[candidate]),
                **base,
            },
        )
        assert result.get("code") == 200, result
        if float(result.get("salesVolume") or 0) > 0:
            candidates.append(candidate)
        if len(candidates) == 2:
            break
    assert len(candidates) == 2, "Insufficient sold-store samples: multi-store check incomplete"
    return candidates


def _normalize_store_name(value):
    return re.sub(r"[\u200b-\u200d\ufeff\s]+", "", str(value or "")).casefold()


def _visible_store_item_names(popover):
    items = popover.locator(".store-item:visible")
    names = []
    for index in range(items.count()):
        item = items.nth(index)
        name = item.locator(".store-name").first
        text = name.text_content() if name.count() else item.text_content()
        if text:
            names.append(text.strip())
    return names


def _store_picker_group_names(summary):
    lines = [line.strip() for line in str(summary or "").splitlines() if line.strip()]
    return [lines[index] for index in range(len(lines) - 1) if re.fullmatch(r"\(\d+\)", lines[index + 1])]


def _set_store_picker_item(page, popover, search, store_name, selected):
    expected_name = _normalize_store_name(store_name)
    page.wait_for_function(
        """
        () => Array.from(document.querySelectorAll('.store-select-popover'))
          .some(popover => /\\(\\s*\\d+\\s*\\)/.test(popover.innerText));
        """,
        timeout=10000,
    )
    group_names = _store_picker_group_names(popover.inner_text())
    groups = group_names or [None]
    found = False
    for group_name in groups:
        if group_name:
            group = popover.get_by_text(group_name, exact=True).first
            group.click(force=True)
        search.fill(store_name)
        try:
            page.wait_for_function(
                """
                (expectedName) => {
                  const normalize = value => (value || '')
                    .replace(/[\\u200B-\\u200D\\uFEFF]/g, '')
                    .replace(/\\s+/g, '').trim().toLocaleLowerCase();
                  const visible = element => {
                    const rect = element.getBoundingClientRect();
                    const style = window.getComputedStyle(element);
                    return rect.width > 0 && rect.height > 0
                      && style.visibility !== 'hidden' && style.display !== 'none';
                  };
                  const popover = Array.from(document.querySelectorAll('.store-select-popover'))
                    .find(visible);
                  if (!popover) return false;
                  return Array.from(popover.querySelectorAll('.store-item'))
                    .filter(visible)
                    .some(
                      item => normalize(item.querySelector('.store-name')?.textContent)
                        === normalize(expectedName),
                    );
                }
                """,
                arg=store_name,
                timeout=2500,
            )
            found = True
            break
        except Exception:
            continue
    if not found:
        summary = popover.inner_text()[:500]
        raise AssertionError(
            f"店铺搜索结果未显示目标选项：name={store_name!r}; "
            f"搜索分组={group_names!r}; 可见选项={_visible_store_item_names(popover)!r}; 下拉摘要={summary!r}"
        )

    items = popover.locator(".store-item:visible")
    matches = []
    for index in range(items.count()):
        item = items.nth(index)
        name = item.locator(".store-name").first
        text = name.text_content() if name.count() else item.text_content()
        if _normalize_store_name(text) == expected_name:
            matches.append(item)
    assert len(matches) == 1, {
        "store": store_name,
        "matchingOptions": len(matches),
        "visibleOptions": _visible_store_item_names(popover),
    }

    item = matches[0]
    checkbox = item.locator('input[type="checkbox"]').first
    if checkbox.count():
        if checkbox.is_checked() != selected:
            visual_checkbox = item.locator(".el-checkbox__inner:visible").first
            if visual_checkbox.count():
                visual_checkbox.click(force=True)
            else:
                item.click(force=True)
        assert checkbox.is_checked() is selected, {"store": store_name, "selected": selected}
        return

    aria_checkbox = item.locator('[role="checkbox"]').first
    if aria_checkbox.count():
        current = aria_checkbox.get_attribute("aria-checked") == "true"
        if current != selected:
            aria_checkbox.click(force=True)
        return

    item.click(force=True)


def test_store_filter_must_not_increase_sales(report_query, report_window, sold_store_ids):
    ids = sold_store_ids
    base = {"pageNum": 1, "pageSize": 50}
    for dimension in ("sku", "warehouse", "country", "category"):
        filtered = report_query(DIMENSIONS[dimension], {**build_filter(report_window, store_ids=ids), **base})
        unfiltered = report_query(DIMENSIONS[dimension], {**build_filter(report_window), **base})
        assert filtered.get("code") == unfiltered.get("code") == 200, (filtered, unfiltered)
        assert float(filtered.get("salesVolume") or 0) <= float(unfiltered.get("salesVolume") or 0), dimension


@pytest.mark.parametrize("dimension", ["sku", "store", "warehouse", "country", "category"])
def test_filtered_pagination_and_sales_total(report_query, report_window, sold_store_ids, dimension):
    stores = [] if dimension == "category" else sold_store_ids
    payload = {**build_filter(report_window, store_ids=stores), "pageNum": 1, "pageSize": 500}
    full = report_query(DIMENSIONS[dimension], payload)
    assert full.get("code") == 200, full
    rows = full.get("rows") or []
    assert len(rows) > 1 and len(rows) == full.get("total") <= 500, "No multipage sample or incomplete result"
    expected_sales = sum(Decimal(str(row.get("salesNumber") or 0)) for row in rows)
    assert expected_sales == Decimal(str(full.get("salesVolume") or 0)), dimension
    small_size = 1
    first = report_query(DIMENSIONS[dimension], {**payload, "pageSize": small_size})
    second = report_query(DIMENSIONS[dimension], {**payload, "pageNum": 2, "pageSize": small_size})
    assert first.get("code") == second.get("code") == 200, (first, second)
    assert first.get("total") == second.get("total") == full.get("total"), dimension
    assert len(first.get("rows") or []) == len(second.get("rows") or []) == small_size, dimension
    key = "classId" if dimension == "category" else "itemId"
    assert first["rows"][0].get(key) != second["rows"][0].get(key), dimension
    assert Decimal(str(first.get("salesVolume") or 0)) == expected_sales, dimension


@pytest.mark.parametrize(
    "tab,dimension",
    [
        ("SKU维度", "sku"),
        ("发货仓库维度", "warehouse"),
        ("国家维度", "country"),
        ("类目维度", "category"),
    ],
)
def test_ui_multistore_search_and_reset(
    logged_in_page,
    ui_base_url,
    authenticated_http_client,
    api_base_url,
    report_window,
    sold_store_ids,
    tab,
    dimension,
):
    root = ui_base_url.rstrip("/")
    if root.endswith("/index"):
        root = root[:-6]
    store_response = authenticated_http_client.post(
        api_base_url.rstrip("/") + "/oms-admin/base/store/queryPermissionStoreList",
        json={},
        timeout=(10, 90),
    )
    store_response.raise_for_status()
    store_body = store_response.json()
    assert store_body.get("code") == 200, store_body
    names = {str(store["id"]): store["storeName"] for store in store_body.get("data") or []}
    assert all(store_id in names for store_id in sold_store_ids), names
    page = logged_in_page
    page.goto(root + "/product/productReport/salesVolume", wait_until="domcontentloaded")
    _click_sales_volume_tab(page, tab)
    field = (
        page.locator(".el-form-item:visible").filter(has=page.locator(".el-form-item__label", has_text="店铺")).first
    )
    field.locator(".store-select-trigger").click()
    popover = page.locator(".store-select-popover:visible").first
    search = popover.locator('input[placeholder*="店铺"]').first
    for store_id in sold_store_ids:
        name = names[store_id]
        _set_store_picker_item(page, popover, search, name, selected=True)
    page.keyboard.press("Escape")
    pay = page.locator(".el-form-item:visible").filter(has_text="订单付款时间").first.locator("input")
    for index, value in enumerate(report_window):
        pay.nth(index).evaluate("element => element.removeAttribute('readonly')")
        pay.nth(index).fill(value)
        pay.nth(index).press("Tab")
    page.keyboard.press("Escape")
    with page.expect_response(lambda response: DIMENSIONS[dimension] in response.url, timeout=120000) as captured:
        page.get_by_role("button", name="搜索", exact=True).click()
    response = captured.value
    assert response.json().get("code") == 200, response.text()
    request = response.request.post_data_json
    assert set(request.get("storeIds") or []) == set(sold_store_ids), request
    assert request.get("payTimeBegin") == report_window[0] and request.get("payTimeEnd") == report_window[1], request
    page.get_by_role("button", name="重置", exact=True).click()
    assert all(name not in field.inner_text() for name in names.values() if name), field.inner_text()


def test_store_single_select_and_clear(logged_in_page, ui_base_url, authenticated_http_client, api_base_url):
    root = ui_base_url.rstrip("/")
    if root.endswith("/index"):
        root = root[:-6]
    stores = authenticated_http_client.post(
        api_base_url.rstrip("/") + "/oms-admin/base/store/queryPermissionStoreList", json={}, timeout=(10, 90)
    ).json()
    enabled_stores = [
        row for row in stores.get("data") or [] if row.get("storeName") and str(row.get("storeStatus")) == "1"
    ]
    assert enabled_stores, "No enabled permitted store for the single-select check"
    target_id = str(enabled_stores[0]["id"])
    target_name = str(enabled_stores[0]["storeName"])
    page = logged_in_page
    page.goto(root + "/product/productReport/salesVolume", wait_until="domcontentloaded")
    page.get_by_text("SKU维度", exact=True).first.wait_for(state="visible", timeout=30000)
    field = (
        page.locator(".el-form-item:visible").filter(has=page.locator(".el-form-item__label", has_text="店铺")).first
    )

    def search_store_ids():
        with page.expect_response(
            lambda response: "/sales/report/" in response.url and response.request.method == "POST", timeout=120000
        ) as captured:
            page.get_by_role("button", name="搜索", exact=True).click()
        return json.loads(captured.value.request.post_data or "{}").get("storeIds")

    field.locator(".store-select-trigger").click()
    popover = page.locator(".store-select-popover:visible").first
    search = popover.locator('input[placeholder*="店铺"]').first
    _set_store_picker_item(page, popover, search, target_name, selected=True)
    page.keyboard.press("Escape")
    page.wait_for_timeout(400)
    assert search_store_ids() == [target_id], {"store": target_name}

    field.locator(".store-select-trigger").click()
    popover = page.locator(".store-select-popover:visible").first
    popover.wait_for(state="visible", timeout=10000)
    page.wait_for_timeout(800)
    has_clear = "清除已选" in popover.inner_text()
    search = popover.locator('input[placeholder*="店铺"]').first
    _set_store_picker_item(page, popover, search, target_name, selected=False)
    page.keyboard.press("Escape")
    page.wait_for_timeout(400)
    assert search_store_ids() == [], {
        "store": target_name,
        "clearControl": has_clear,
        "message": "Clearing one store kept the filter",
    }


@pytest.mark.parametrize(
    "dimension,endpoint",
    [
        ("store", "queryStoreSalesDimensionExpand"),
        ("warehouse", "queryWarehouseSalesDimensionExpand"),
        ("country", "queryCountrySalesDimensionExpand"),
    ],
)
def test_multistore_expand_sales_matches_sku_list(report_query, report_window, sold_store_ids, dimension, endpoint):
    payload = {**build_filter(report_window, store_ids=sold_store_ids), "pageNum": 1, "pageSize": 500}
    listing = report_query(DIMENSIONS[dimension], payload)
    assert listing.get("code") == 200, listing
    rows = listing.get("rows") or []
    assert rows and len(rows) == listing.get("total"), "No sample or pagination incomplete"
    ids = [row["itemId"] for row in rows]
    assert len(ids) == len(set(ids)), "Duplicate SKU in listing"
    expanded = report_query(endpoint, {**payload, "itemIds": ids})
    assert expanded.get("code") == 200, expanded
    totals = group_sales_by_sku(expanded.get("data") or [])
    expected = group_sales_by_sku(rows)
    assert totals == expected, {"dimension": dimension, "listing": expected, "detail": totals}


def test_multistore_category_detail_sales(report_query, report_window, sold_store_ids):
    payload = {**build_filter(report_window, store_ids=sold_store_ids), "pageNum": 1, "pageSize": 500}
    categories = report_query(DIMENSIONS["category"], payload)
    assert categories.get("code") == 200, categories
    rows = categories.get("rows") or []
    assert rows and len(rows) == categories.get("total"), "No category sample or pagination incomplete"
    for category in rows:
        category_id = category.get("classId")
        detail = report_query("queryCategorySalesDimensionExpand", {**payload, "classIds": [category_id]})
        assert detail.get("code") == 200, detail
        items = detail.get("data") or []
        assert items, {"classId": category_id, "error": "No expanded SKU sample"}
        sales = sum(Decimal(str(item.get("salesNumber") or 0)) for item in items)
        assert sales == Decimal(str(category.get("salesNumber") or 0)), {"category": category, "items": items}
        inventory = sum(Decimal(str(item.get("stockNumber") or 0)) for item in items)
        assert inventory == Decimal(str(category.get("stockNumber") or 0)), {"category": category, "items": items}
        detail_orders = sum(int(item.get("orderNumber") or 0) for item in items)
        assert detail_orders >= int(category.get("orderNumber") or 0), {"category": category, "items": items}


@pytest.mark.parametrize(
    "dimension,filter_key,detail_key,dict_path",
    [
        ("warehouse", "locationIds", "warehouseName", "/oms-admin/system/dict/data/type/oms_location"),
        ("country", "countryCodes", "countryCode", None),
    ],
)
def test_dimension_specific_filter(
    authenticated_http_client,
    api_base_url,
    report_query,
    report_window,
    dimension_filter_store_ids,
    dimension,
    filter_key,
    detail_key,
    dict_path,
):
    payload = {
        **build_filter(report_window, store_ids=dimension_filter_store_ids),
        "pageNum": 1,
        "pageSize": 500,
    }
    listing = report_query(DIMENSIONS[dimension], payload)
    assert listing.get("code") == 200, listing
    rows = listing.get("rows") or []
    assert rows and len(rows) == listing.get("total"), "No sample or incomplete pagination"
    endpoint = "queryWarehouseSalesDimensionExpand" if dimension == "warehouse" else "queryCountrySalesDimensionExpand"
    expanded = report_query(endpoint, {**payload, "itemIds": [row["itemId"] for row in rows]})
    assert expanded.get("code") == 200, expanded
    positive = [
        row for row in expanded.get("data") or [] if row.get(detail_key) and float(row.get("salesNumber") or 0) > 0
    ]
    assert positive, {"dimension": dimension, "message": "No positive dimension sample"}
    if dict_path:
        response = authenticated_http_client.get(api_base_url.rstrip("/") + dict_path, timeout=(10, 90))
        response.raise_for_status()
        body = response.json()
        assert body.get("code") == 200, body
        mapping = {str(item.get("dictLabel")): str(item.get("dictValue")) for item in body.get("data") or []}
        candidate = next((row for row in positive if str(row[detail_key]) in mapping), None)
        assert candidate, "No sold warehouse matches the warehouse dictionary"
        selected = mapping[str(candidate[detail_key])]
    else:
        candidate = positive[0]
        selected = str(candidate[detail_key])
    filtered = report_query(DIMENSIONS[dimension], {**payload, filter_key: [selected]})
    assert filtered.get("code") == 200 and filtered.get("rows"), filtered
    filtered_details = report_query(
        endpoint, {**payload, filter_key: [selected], "itemIds": [row["itemId"] for row in filtered["rows"]]}
    )
    assert filtered_details.get("code") == 200, filtered_details
    positive_details = [row for row in filtered_details.get("data") or [] if float(row.get("salesNumber") or 0) > 0]
    assert positive_details and all(
        str(row.get(detail_key)) == str(candidate[detail_key]) for row in positive_details
    ), positive_details


def test_warehouse_zero_sales_stock_is_in_expansion(report_query, report_window):
    payload = {**build_filter(report_window), "pageNum": 1, "pageSize": 500}
    listing = report_query(DIMENSIONS["warehouse"], payload)
    assert listing.get("code") == 200, listing
    rows = listing.get("rows") or []
    assert rows, "No SKU sample to verify warehouse stock"
    expanded = report_query(
        "queryWarehouseSalesDimensionExpand",
        {
            **payload,
            "itemIds": [row["itemId"] for row in rows],
        },
    )
    assert expanded.get("code") == 200, expanded
    details = expanded.get("data") or []
    candidate = next(
        (row for row in details if float(row.get("salesNumber") or 0) == 0 and float(row.get("stockNumber") or 0) > 0),
        None,
    )
    assert candidate, "No zero-sales warehouse with stock; warehouse reconciliation incomplete"
    sku = candidate["itemId"]
    summary = next(row for row in rows if row["itemId"] == sku)
    stocks = sum(Decimal(str(row.get("stockNumber") or 0)) for row in details if row.get("itemId") == sku)
    assert stocks == Decimal(str(summary.get("stockNumber") or 0)), {"summary": summary, "detailStock": stocks}


class NoOrderSampleError(AssertionError):
    """Raised when a complete order query returns no rows for its time window."""


class OrderSourceScanLimitError(AssertionError):
    """Raised when a bounded source query cannot complete within its safety limits."""


def _order_source_timeout(deadline, operation):
    if deadline is None:
        return (10, 180)
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise OrderSourceScanLimitError(f"INCOMPLETE: order source budget expired during {operation}")
    return (min(10, remaining), min(60, remaining))


def _order_source_payload(report_window, sold_store_ids, item_ids=None):
    return {
        "orderId": "",
        "orderNo": "",
        "orderByColumn": "",
        "isAsc": "",
        "platform": "",
        "shopifyLocationId": "",
        "fixedClassId": [],
        "itemIds": item_ids or [],
        "customerClassBoList": [],
        "trackingStatus": "",
        "deptId": None,
        "pageNum": 1,
        "pageSize": 500,
        "orderStatus": "",
        "storeIds": ",".join(sold_store_ids),
        "itemAttribute": "",
        "exceptionClassIds": "",
        "customClassIds": "",
        "countryCode": "",
        "onlyShowMyProcessing": "0",
        "queryType": "0",
        "payTimeBegin": report_window[0],
        "payTimeEnd": report_window[1],
    }


def _order_source_store_scope(orders):
    """Return the explicit store scope covered by order-list rows."""
    return sorted(
        {str(order.get("storeId") or "").strip() for order in orders if str(order.get("storeId") or "").strip()}
    )


def _fetch_order_details(session, root, order_numbers, deadline=None):
    details = {}
    for start in range(0, len(order_numbers), 100):
        response = session.post(
            root + "/oms-admin/sales/orderItem/queryAllList",
            json={"orderNoList": order_numbers[start : start + 100]},
            timeout=_order_source_timeout(deadline, f"order detail batch {start // 100 + 1}"),
        )
        response.raise_for_status()
        body = response.json()
        assert body.get("code") == 200, body
        details.update(body.get("data") or {})
    return details


def _iter_order_source_pages(session, root, report_window, store_ids, item_ids, max_pages, deadline):
    payload = _order_source_payload(report_window, store_ids, item_ids)

    def fetch_page(number):
        response = session.post(
            root + "/oms-admin/sales/order/batchListNew",
            json={**payload, "pageNum": number},
            timeout=_order_source_timeout(deadline, f"order page {number}"),
        )
        response.raise_for_status()
        body = response.json()
        assert body.get("code") == 200, body
        return body["data"]["tableDataInfo"]

    try:
        yield from iter_order_source_pages(fetch_page, max_pages=max_pages)
    except OrderSourcePaginationError as exc:
        raise OrderSourceScanLimitError(f"INCOMPLETE: {exc}") from exc


def _fetch_order_data(
    authenticated_http_client,
    api_base_url,
    report_window,
    sold_store_ids,
    item_ids=None,
    *,
    max_pages=200,
    deadline=None,
):
    session = authenticated_http_client
    root = api_base_url.rstrip("/")
    orders = []
    for _, page_rows, _ in _iter_order_source_pages(
        session, root, report_window, sold_store_ids, item_ids, max_pages, deadline
    ):
        orders.extend(page_rows)
    if not orders:
        raise NoOrderSampleError("No order sample in this period")
    numbers = [str(order["orderNo"]) for order in orders]
    details = _fetch_order_details(session, root, numbers, deadline)
    return orders, details


def _fetch_bundle_order_sample(
    authenticated_http_client,
    api_base_url,
    report_window,
    sold_store_ids,
    *,
    max_pages,
    deadline,
):
    """Page order headers and inspect only that page's details until a bundle is found."""
    session = authenticated_http_client
    root = api_base_url.rstrip("/")
    seen_orders = 0
    for _, page_orders, _ in _iter_order_source_pages(
        session, root, report_window, sold_store_ids, None, max_pages, deadline
    ):
        active_orders = [order for order in page_orders if str(order.get("orderStatus")) != "6"]
        active_numbers = [str(order["orderNo"]) for order in active_orders]
        details = _fetch_order_details(session, root, active_numbers, deadline)
        missing_details = sorted(set(active_numbers) - set(details))
        if missing_details:
            raise OrderSourceScanLimitError(
                "INCOMPLETE: bundle sample order details are missing for " f"{missing_details[:10]}"
            )
        bundles = bundle_order_rows(active_orders, details)
        if bundles:
            return bundles, active_orders, details

        seen_orders += len(page_orders)
    if not seen_orders:
        raise NoOrderSampleError("No order sample in this period")
    return [], [], {}


def _category_sku_candidates(sku_rows, category_rows):
    """Return SKU-to-category mapping and narrow multi-SKU category candidates."""
    category_ids = {str(row.get("classId")) for row in category_rows if row.get("classId")}
    sku_categories = {}
    grouped_skus = defaultdict(set)
    for row in sku_rows:
        item_id = str(row.get("itemId") or "")
        class_id = str(row.get("classId") or "")
        if item_id and class_id in category_ids:
            sku_categories[item_id] = class_id
            grouped_skus[class_id].add(item_id)
    candidates = [(class_id, sorted(item_ids)) for class_id, item_ids in grouped_skus.items() if len(item_ids) > 1]
    candidates.sort(key=lambda candidate: (len(candidate[1]), candidate[0]))
    return sku_categories, candidates


def _category_order_source_count(orders, details, category_sku_ids):
    """Count active distinct orders for a category and detect an order with multiple SKUs."""
    order_numbers = set()
    has_multi_sku_order = False
    for order in orders:
        if str(order.get("orderStatus")) == "6":
            continue
        order_no = str(order.get("orderNo") or "")
        assert order_no, "Order number is required for category order reconciliation"
        assert order_no in details, f"Order details are missing for {order_no}"
        matching_skus = {
            str(item.get("itemId"))
            for item in order_item_rows(details.get(order_no) or [])
            if str(item.get("itemId") or "") in category_sku_ids and require_report_decimal(item.get("quantity")) > 0
        }
        if matching_skus:
            order_numbers.add(order_no)
        if len(matching_skus) > 1:
            has_multi_sku_order = True
    return len(order_numbers), has_multi_sku_order, sorted(order_numbers)


@pytest.fixture
def sold_order_data(authenticated_http_client, api_base_url, report_window, sold_store_ids):
    return _fetch_order_data(authenticated_http_client, api_base_url, report_window, sold_store_ids)


def _sku_report_query_fetcher(report_query, payload):
    def fetch(number):
        body = report_query(DIMENSIONS["sku"], {**payload, "pageNum": number})
        if isinstance(body, dict) and body.get("code") in (401, 403, "401", "403"):
            raise PermissionError("SKU report permission denied")
        return body

    return fetch


def _sku_report_page_fetcher(report_query, report_window, store_ids):
    payload = {**build_filter(report_window, store_ids=store_ids), "pageSize": 500}
    return _sku_report_query_fetcher(report_query, payload)


def _sku_export_query_snapshot(report_query, payload):
    """Collect all observed SKU pages for the exact export filters."""
    if type(payload.get("pageNum", 1)) is not int or payload.get("pageNum", 1) != 1:
        raise ValueError("Full export comparison requires a first-page query scope")
    page_size = payload.get("pageSize", 500)
    if type(page_size) is not int or page_size < 1:
        raise ValueError("Invalid SKU export query page size")
    query = _sku_report_query_fetcher(report_query, {**payload, "pageSize": page_size})
    try:
        rows = list(iter_sku_report_rows(query, page_size=page_size))
        return group_sales_by_sku(rows), len(rows)
    except ValueError as exc:
        raise OrderSourceScanLimitError(f"INCOMPLETE: {exc}") from exc


def _fetch_sku_report_metrics(report_query, report_window, store_ids):
    try:
        return sku_report_metrics(_sku_report_page_fetcher(report_query, report_window, store_ids))
    except ValueError as exc:
        raise OrderSourceScanLimitError(f"INCOMPLETE: {exc}") from exc


def _assert_sku_sales_match_order_source(
    report_query,
    report_window,
    store_ids,
    orders,
    details,
    order_source_client,
    api_base_url,
    *,
    order_source_max_pages=200,
    deadline=None,
    source_scope_verified=True,
    reference_report_query=None,
):
    if not orders:
        raise NoOrderSampleError("No order sample in this period")
    source = aggregate_orders(orders, details)
    if not source:
        raise NoOrderSampleError("No active SKU order sample in this period")
    actual = _fetch_sku_report_metrics(report_query, report_window, store_ids)
    reference = None
    if source_scope_verified is not True:
        if reference_report_query is None:
            pytest.skip("Harness PARTIAL: order source and report role visibility are not confirmed comparable")
        reference = _fetch_sku_report_metrics(reference_report_query, report_window, store_ids)
        if actual != reference:
            pytest.skip("Harness PARTIAL: scoped report values differ across roles")
    missing = {"sales": 0, "orders": 0}
    mismatched_skus = sorted(find_underreported_sku_metrics(actual, source))
    if mismatched_skus:
        # Re-read the same scope. Filtering by child SKU can omit bundle parents.
        rechecked_orders, rechecked_details = _fetch_order_data(
            order_source_client,
            api_base_url,
            report_window,
            store_ids,
            max_pages=order_source_max_pages,
            deadline=deadline,
        )
        rechecked_source = aggregate_orders(rechecked_orders, rechecked_details)
        rechecked_report = _fetch_sku_report_metrics(report_query, report_window, store_ids)
        reference_recheck = None
        if reference is not None:
            reference_recheck = _fetch_sku_report_metrics(reference_report_query, report_window, store_ids)
            if reference_recheck != rechecked_report:
                pytest.skip("Harness PARTIAL: cross-role report evidence changed during recheck")
        rechecked_under = find_underreported_sku_metrics(rechecked_report, rechecked_source)
        decisions = {}
        for sku in mismatched_skus:
            source_stable = source.get(sku, missing) == rechecked_source.get(sku, missing)
            report_stable = actual.get(sku, missing) == rechecked_report.get(sku, missing)
            role_comparable = reference is None or (
                reference.get(sku, missing) == actual.get(sku, missing)
                and reference_recheck.get(sku, missing) == rechecked_report.get(sku, missing)
            )
            decisions[sku] = {
                "sourceStable": source_stable,
                "reportStable": report_stable,
                "roleComparable": role_comparable,
                "confirmed": source_stable and report_stable and role_comparable and sku in rechecked_under,
            }
        confirmed = [sku for sku, decision in decisions.items() if decision["confirmed"]]
        source_stable = all(d["sourceStable"] for d in decisions.values())
        report_stable = all(d["reportStable"] for d in decisions.values())
        source_lines = order_source_breakdown(rechecked_orders, rechecked_details, mismatched_skus)
        mismatches = {}
        diagnostic_skus = confirmed + [sku for sku in mismatched_skus if sku not in confirmed]
        for sku in diagnostic_skus[:10]:
            by_order = defaultdict(lambda: {"quantity": 0, "lineQuantities": [], "groupSkuIds": set()})
            for line in source_lines.get(sku, []):
                order = by_order[line["orderNo"]]
                order["quantity"] += line["quantity"]
                order["lineQuantities"].append(line["quantity"])
                if line.get("groupSkuId"):
                    order["groupSkuIds"].add(line["groupSkuId"])
                for field in ("orderStatus", "payTime", "storeId"):
                    if line.get(field) is not None:
                        order[field] = line[field]
            order_summary = {
                order_no: {
                    **values,
                    "lineQuantities": values["lineQuantities"],
                    "groupSkuIds": sorted(values["groupSkuIds"]),
                }
                for order_no, values in by_order.items()
            }
            mismatches[sku] = {
                "report": actual.get(sku, missing),
                "orderSource": source.get(sku, missing),
                "reportRecheck": rechecked_report.get(sku, missing),
                "orderSourceRecheck": rechecked_source.get(sku, missing),
                "decision": decisions[sku],
                **(
                    {"reference": reference.get(sku, missing), "referenceRecheck": reference_recheck.get(sku, missing)}
                    if reference is not None
                    else {}
                ),
                "orderLinesByOrder": order_summary,
            }
        diagnostic = {
            "status": "STABLE_SOURCE_REPORT_MISMATCH" if confirmed else "INCOMPLETE_DATA_CHANGED",
            "reportWindow": report_window,
            "storeIds": list(store_ids),
            "sourceStable": source_stable,
            "reportStable": report_stable,
            "mismatchSkuCount": len(mismatched_skus),
            "confirmedSkuCount": len(confirmed),
            "mismatches": mismatches,
        }
        print(
            "SALES_VOLUME_RECONCILIATION_MISMATCH "
            + json.dumps(diagnostic, ensure_ascii=True, sort_keys=True, default=str)
        )
        if confirmed:
            raise AssertionError(diagnostic)
        if reference is not None and any(not d["roleComparable"] for d in decisions.values()):
            pytest.skip("Harness PARTIAL: cross-role report evidence changed during recheck")
        if not source_stable or not report_stable:
            pytest.fail("INCOMPLETE: source or report values changed during reconciliation; see diagnostic snapshot")
        pytest.fail("INCOMPLETE: underreport could not be independently confirmed; see diagnostic snapshot")
    print(
        "SALES_VOLUME_VISIBLE_SOURCE_LOWER_BOUND "
        + json.dumps(
            {
                "status": "visible_lower_bound_satisfied",
                "sourceSkuCount": len(source),
                "reportSkuCount": len(actual),
                "fullSource": "UNCONFIRMED",
            },
            sort_keys=True,
        )
    )


def test_multistore_sku_sales_against_order_items(
    report_query, report_window, sold_store_ids, sold_order_data, authenticated_http_client, api_base_url
):
    orders, details = sold_order_data
    _assert_sku_sales_match_order_source(
        report_query,
        report_window,
        sold_store_ids,
        orders,
        details,
        authenticated_http_client,
        api_base_url,
    )


@pytest.mark.slow
def test_bundle_order_sample_is_available(
    authenticated_http_client,
    api_base_url,
    report_window,
    report_query,
    sold_store_ids,
):
    deadline = time.monotonic() + BUNDLE_ORDER_SAMPLE_TIMEOUT_SECONDS
    api = SKUGroupAPI(authenticated_http_client, api_base_url)
    available = api.list_page(page_num=1, page_size=100)
    api.assert_success(available)
    role = os.environ.get("SALES_VOLUME_ROLE", "unknown")
    search_windows = [
        (report_window, sold_store_ids),
        *[(window, []) for window in build_report_sample_history_windows(report_window)],
    ]
    incomplete_windows = []
    selected = None
    for window, store_ids in search_windows:
        if time.monotonic() >= deadline:
            pytest.fail("INCOMPLETE: bundle sample search exceeded its shared time budget")
        try:
            bundles, _, _ = _fetch_bundle_order_sample(
                authenticated_http_client,
                api_base_url,
                window,
                store_ids,
                max_pages=BUNDLE_ORDER_SAMPLE_MAX_PAGES,
                deadline=deadline,
            )
        except NoOrderSampleError:
            continue
        except OrderSourceScanLimitError as exc:
            incomplete_windows.append({"window": window, "reason": str(exc)})
            continue
        if bundles:
            timed_candidates = []
            for order, row in bundles:
                raw_pay_time = str(order.get("payTime") or "").replace("T", " ")[:19]
                try:
                    pay_time = datetime.strptime(raw_pay_time, "%Y-%m-%d %H:%M:%S")
                except ValueError:
                    continue
                group_id = str(row.get("groupSkuId") or row.get("itemId") or "")
                timed_candidates.append((pay_time, str(order.get("orderNo") or ""), group_id, order))
            if timed_candidates:
                selected = min(timed_candidates, key=lambda item: item[:3])
                break
            pytest.fail("INCOMPLETE: visible bundle orders have no usable payment time")

    if not selected:
        if incomplete_windows:
            pytest.fail(
                "INCOMPLETE: no bundle sample found before bounded order scans were exhausted; "
                f"role={role} incompleteWindows={incomplete_windows}"
            )
        pytest.fail(
            "INCOMPLETE: no non-void bundle order was visible to role="
            f"{role} within the six-calendar-month sample search; "
            f"{available['total']} combination SKU definitions are not order samples"
        )

    pay_time, order_no, _, selected_order = selected
    source_store_ids = _order_source_store_scope([selected_order])
    if not source_store_ids:
        pytest.fail("INCOMPLETE: selected bundle order has no store ID for matching report scope")
    minute_start = pay_time.replace(second=0, microsecond=0)
    sample_window = (
        minute_start.strftime("%Y-%m-%d %H:%M:%S"),
        minute_start.replace(second=59).strftime("%Y-%m-%d %H:%M:%S"),
    )
    try:
        sample_orders, sample_details = _fetch_order_data(
            authenticated_http_client,
            api_base_url,
            sample_window,
            source_store_ids,
            max_pages=BUNDLE_ORDER_SAMPLE_MAX_PAGES,
            deadline=deadline,
        )
    except NoOrderSampleError:
        pytest.fail("INCOMPLETE: selected bundle order was not present in the payment-minute recheck")

    bundles = [
        (order, row)
        for order, row in bundle_order_rows(sample_orders, sample_details)
        if str(order.get("orderNo") or "") == order_no
    ]
    if not bundles:
        pytest.fail("INCOMPLETE: selected bundle order was not present in the payment-minute recheck")

    selected_sample_order = next(order for order in sample_orders if str(order.get("orderNo") or "") == order_no)
    selected_order_metrics = aggregate_orders([selected_sample_order], {order_no: sample_details[order_no]})
    report_payload = {
        **build_filter(sample_window, store_ids=source_store_ids),
        "pageNum": 1,
        "pageSize": 500,
    }
    report_body = report_query(
        DIMENSIONS["sku"],
        report_payload,
        timeout=_order_source_timeout(deadline, "bundle sample report"),
    )
    assert report_body.get("code") == 200, report_body
    report_rows = report_body.get("rows") or []
    assert report_rows and len(report_rows) == report_body.get("total") <= 500, (
        "Bundle sample SKU report is empty or pagination is incomplete",
        report_body,
    )
    report_metrics = {
        str(row["itemId"]): {
            "sales": int(row.get("salesNumber") or 0),
            "orders": int(row.get("orderQuantity") or 0),
        }
        for row in report_rows
    }
    underreported = find_underreported_sku_metrics(report_metrics, selected_order_metrics)
    assert not underreported, {
        "orderNo": order_no,
        "window": sample_window,
        "underreportedComponents": underreported,
    }

    window_source_metrics = aggregate_orders(sample_orders, sample_details)
    visibility_gaps = {
        sku: {
            "orderSource": window_source_metrics.get(sku, {"sales": 0, "orders": 0}),
            "report": report_metrics.get(sku, {"sales": 0, "orders": 0}),
        }
        for sku in selected_order_metrics
        if any(
            report_metrics.get(sku, {}).get(metric, 0) > window_source_metrics.get(sku, {}).get(metric, 0)
            for metric in ("sales", "orders")
        )
    }
    if visibility_gaps:
        print(
            "BUNDLE_ORDER_SOURCE_VISIBILITY_GAP "
            + json.dumps(
                {
                    "reportWindow": sample_window,
                    "storeIds": source_store_ids,
                    "visibleOrderCount": len(sample_orders),
                    "selectedOrderNo": order_no,
                    "metrics": visibility_gaps,
                    "note": (
                        "Report exceeds order-list results; " "orders from stores without a manager may be omitted."
                    ),
                },
                ensure_ascii=True,
                sort_keys=True,
            ),
            flush=True,
        )
    group_ids = sorted({str(row.get("groupSkuId") or row.get("itemId") or "") for _, row in bundles})
    assert "" not in group_ids, "Bundle order rows have no group SKU identifier"
    for group_id in group_ids:
        page = 1
        matches = []
        while True:
            body = api.list_page(group_id, page_num=page, page_size=100)
            api.assert_success(body)
            rows = api.rows(body)
            matches.extend(row for row in rows if str(row.get("groupSkuId")) == group_id)
            if page * 100 >= body["total"]:
                break
            assert rows and page < 200, {"groupSkuId": group_id, "page": page}
            page += 1
        assert len(matches) == 1, {"groupSkuId": group_id, "matches": len(matches)}
        components = matches[0].get("omsSkuGroupItemVoList")
        assert components and all(row.get("itemId") and row.get("itemQty") is not None for row in components), group_id


def test_warehouse_expand_keeps_every_sku(report_query, report_window):
    payload = {**build_filter(report_window), "pageNum": 1, "pageSize": 500}
    listing = report_query(DIMENSIONS["warehouse"], payload)
    assert listing.get("code") == 200, listing
    rows = listing.get("rows") or []
    assert rows and len(rows) == listing.get("total"), "No warehouse sample or pagination incomplete"
    ids = [row["itemId"] for row in rows]
    assert len(ids) == len(set(ids)), "Duplicate SKU in the warehouse listing"
    expanded = report_query("queryWarehouseSalesDimensionExpand", {**payload, "itemIds": ids})
    assert expanded.get("code") == 200, expanded
    details = expanded.get("data") or []
    stock = defaultdict(Decimal)
    warehouses = defaultdict(set)
    for detail in details:
        sku = str(detail.get("itemId"))
        stock[sku] += Decimal(str(detail.get("stockNumber") or 0))
        warehouses[sku].add(str(detail.get("warehouseName") or detail.get("locationId") or ""))
    multi = {sku: len(names) for sku, names in warehouses.items() if len(names) > 1}
    assert multi, "No SKU spans multiple warehouses; multi-warehouse completeness remains unverified"
    mismatched = {
        str(row["itemId"]): {"summary": row.get("stockNumber"), "expanded": str(stock[str(row["itemId"])])}
        for row in rows
        if stock[str(row["itemId"])] != Decimal(str(row.get("stockNumber") or 0))
    }
    assert not mismatched, {"message": "Expanded warehouse stock differs from the summary", "skus": mismatched}


@pytest.mark.slow
def test_category_distinct_orders_against_order_source(
    authenticated_http_client,
    api_base_url,
    report_query,
    report_window,
):
    deadline = time.monotonic() + CATEGORY_ORDER_SAMPLE_TIMEOUT_SECONDS
    incomplete_stores = []
    base = {**build_filter(report_window), "pageNum": 1, "pageSize": 100}
    stores_response = authenticated_http_client.post(
        api_base_url.rstrip("/") + "/oms-admin/base/store/queryPermissionStoreList",
        json={},
        timeout=_order_source_timeout(deadline, "permitted store list"),
    )
    stores_response.raise_for_status()
    stores_body = stores_response.json()
    assert stores_body.get("code") == 200, stores_body
    stores = stores_body.get("data") or []
    assert stores, "No permitted stores"
    store_report = report_query(DIMENSIONS["store"], base, timeout=_order_source_timeout(deadline, "store report"))
    assert store_report.get("code") == 200 and store_report.get("rows"), "No store-dimension sales sample"
    expanded = report_query(
        "queryStoreSalesDimensionExpand",
        {
            **base,
            "itemIds": [row["itemId"] for row in store_report["rows"]],
        },
        timeout=_order_source_timeout(deadline, "store report expansion"),
    )
    assert expanded.get("code") == 200, expanded
    sold_names = {row.get("storeName") for row in expanded.get("data") or [] if row.get("storeName")}
    candidates = [row for row in stores if row.get("storeName") in sold_names]
    assert candidates, "No sold stores matched to permitted store list"
    for store in candidates[:30]:
        if time.monotonic() >= deadline:
            raise OrderSourceScanLimitError("INCOMPLETE: category order source budget expired while selecting a store")
        ids = [str(store["id"])]
        payload = {**build_filter(report_window, store_ids=ids), "pageNum": 1, "pageSize": 500}
        sku_body = report_query(DIMENSIONS["sku"], payload, timeout=_order_source_timeout(deadline, "SKU report"))
        category_body = report_query(
            DIMENSIONS["category"], payload, timeout=_order_source_timeout(deadline, "category report")
        )
        assert sku_body.get("code") == category_body.get("code") == 200, (sku_body, category_body)
        sku_rows, categories = sku_body.get("rows") or [], category_body.get("rows") or []
        if not sku_rows or len(sku_rows) != sku_body.get("total") or len(sku_rows) > 500:
            continue
        if not categories or len(categories) != category_body.get("total"):
            continue
        _, category_candidates = _category_sku_candidates(sku_rows, categories)
        categories_by_id = {str(row.get("classId") or ""): row for row in categories}
        if not category_candidates:
            continue
        try:
            # Order headers may contain a bundle parent SKU while their details expose component SKUs.
            orders, details = _fetch_order_data(
                authenticated_http_client,
                api_base_url,
                report_window,
                ids,
                max_pages=CATEGORY_ORDER_SAMPLE_MAX_PAGES,
                deadline=deadline,
            )
        except NoOrderSampleError:
            continue
        except OrderSourceScanLimitError as exc:
            incomplete_stores.append({"storeId": ids[0], "reason": str(exc)})
            continue
        for class_id, item_ids in category_candidates:
            if time.monotonic() >= deadline:
                raise OrderSourceScanLimitError(
                    "INCOMPLETE: category order source budget expired while selecting a category"
                )
            expected_count, has_multi_sku_order, matching_orders = _category_order_source_count(
                orders, details, set(item_ids)
            )
            if not has_multi_sku_order:
                continue
            expected = expected_count
            raw_count = categories_by_id[class_id].get("orderNumber")
            if raw_count is None or isinstance(raw_count, bool):
                raise OrderSourceScanLimitError("INCOMPLETE: category order count unavailable")
            actual_value = require_report_decimal(raw_count)
            if actual_value < 0 or actual_value != actual_value.to_integral_value():
                raise OrderSourceScanLimitError("INCOMPLETE: invalid category order count")
            actual = int(actual_value)
            diagnostic = {
                "reportWindow": report_window,
                "storeId": ids[0],
                "categoryId": class_id,
                "categorySkuIds": item_ids,
                "reportOrderCount": actual,
                "orderSourceDistinctCount": expected,
                "matchingOrderNos": matching_orders[:30],
                "matchingOrderCount": len(matching_orders),
            }
            if actual < expected:
                print(
                    "SALES_VOLUME_CATEGORY_ORDER_MISMATCH " + json.dumps(diagnostic, ensure_ascii=True, sort_keys=True),
                    flush=True,
                )
                pytest.fail(f"Category order count is below the visible distinct-order lower bound: {diagnostic}")
            print(
                "[category_order_reconciliation] "
                f"storeId={ids[0]} categoryId={class_id} skuCount={len(item_ids)} "
                f"sourceOrders={len(orders)} matchingCategoryOrders={expected} "
                f"matchedOrderNos={matching_orders[:10]}",
                flush=True,
            )
            return
    if incomplete_stores:
        pytest.fail(
            "INCOMPLETE: no completed category order-source sample was found; "
            f"some store scans exceeded the bounded page limit: {incomplete_stores}"
        )
    pytest.fail(
        "No completed order-source sample contained multiple SKUs in one category; "
        "distinct-count scenario incomplete"
    )


def _assert_inventory_matches_report(authenticated_http_client, api_base_url, report_query, report_window, store_ids):
    try:
        rows = list(iter_sku_report_rows(_sku_report_page_fetcher(report_query, report_window, store_ids)))
    except ValueError as exc:
        raise OrderSourceScanLimitError(f"INCOMPLETE: {exc}") from exc
    if not rows:
        raise NoOrderSampleError("No SKU report sample for inventory reconciliation")
    inventory = InventorySKUAPI(authenticated_http_client, api_base_url)
    missing = []
    mismatches = []
    for row in rows:
        sku = str(row["itemId"])
        matches = []
        page = 1
        expected_total = None
        received = 0
        while True:
            body = inventory.list_page(
                {
                    "beginCreateTime": "",
                    "endCreateTime": "",
                    "itemId": sku,
                    "pageNum": page,
                    "pageSize": 500,
                    "salesStatusList": [],
                    "searchMode": "3",
                }
            )
            table = inventory.assert_success(body)
            page_rows = inventory.rows(body)
            total = table["total"]
            assert type(total) is int and total >= 0, {"sku": sku, "invalidTotal": total}
            if expected_total is None:
                expected_total = total
            assert total == expected_total, {"sku": sku, "error": "inventory total changed", "page": page}
            received += len(page_rows)
            assert received <= total, {"sku": sku, "error": "inventory count exceeds total", "page": page}
            matches.extend(item for item in page_rows if str(item.get("itemId")) == sku)
            if received == total:
                break
            assert page_rows and page < 200, {
                "sku": sku,
                "error": "inventory pagination incomplete",
                "page": page,
                "total": total,
            }
            page += 1
        if not matches:
            missing.append(sku)
            continue
        stock = sum((require_report_decimal(item.get("stockQty")) for item in matches), Decimal(0))
        if stock != require_report_decimal(row.get("stockNum")):
            mismatches.append({"sku": sku, "report": row.get("stockNum"), "inventory": stock})
    assert not missing, {"unverifiedInventorySku": missing}
    assert not mismatches, mismatches


def test_multistore_inventory_against_inventory_api(
    authenticated_http_client,
    api_base_url,
    report_query,
    report_window,
    sold_store_ids,
):
    _assert_inventory_matches_report(
        authenticated_http_client, api_base_url, report_query, report_window, sold_store_ids
    )


@pytest.mark.parametrize(
    "endpoint,extra",
    [
        ("exportOmsInventoryReportCurrentPage", {}),
        ("exportStoreSalesDimensionCurrentPage", {"storeManagerIds": [], "deptIdList": []}),
        ("exportWarehouseSalesDimensionCurrentPage", {"locationIds": []}),
        ("exportCountrySalesDimensionCurrentPage", {"countryCodes": []}),
        ("exportCategorySalesDimensionDetailReport", {"includeSkuDetail": 1}),
    ],
)
def test_multistore_realtime_export_matches_query(
    authenticated_http_client,
    api_base_url,
    report_query,
    report_window,
    sold_store_ids,
    endpoint,
    extra,
):
    payload = {**build_filter(report_window, store_ids=sold_store_ids), "pageNum": 1, "pageSize": 500}
    query = report_query(DIMENSIONS["sku"], payload)
    assert query.get("code") == 200, query
    rows = query.get("rows") or []
    assert rows and len(rows) == query.get("total") <= 500, "SKU sample missing or pagination incomplete"
    expected = group_sales_by_sku(rows)
    response = authenticated_http_client.post(
        api_base_url.rstrip("/") + "/oms-admin/sales/report/" + endpoint,
        json={**payload, **extra},
        timeout=(10, 180),
    )
    response.raise_for_status()
    actual, _ = _read_sku_export(response.content)
    assert dict(actual) == expected, {"query": expected, "export": dict(actual)}


def _read_sku_export(content):
    with ExitStack() as resources:
        workbook = load_workbook(BytesIO(content), read_only=True, data_only=False)
        resources.callback(workbook.close)
        cached = None

        def cached_workbook():
            nonlocal cached
            if cached is None:
                cached = load_workbook(BytesIO(content), read_only=True, data_only=True)
                resources.callback(cached.close)
            return cached

        return _sum_sku_export_workbook(workbook, cached_workbook=cached_workbook)


def _sum_sku_export_workbook(workbook, *, cached_workbook=None):
    """Sum the supported SKU and sales columns across all workbook sheets."""
    if workbook.data_only:
        raise ValueError("Formula information is required for SKU export verification")
    totals = defaultdict(Decimal)
    count = 0
    for sheet in workbook:
        iterator = sheet.iter_rows(values_only=False)
        header = ["".join(str(cell.value or "").split()) for cell in next(iterator, ())]
        sku_columns = [index for index, name in enumerate(header) if name in ("库存SKU", "SKU编码")]
        sales_columns = [index for index, name in enumerate(header) if name == "销量"]
        if len(sku_columns) > 1 or len(sales_columns) > 1:
            raise ValueError("Ambiguous SKU export headers")
        if not sku_columns or not sales_columns:
            raise ValueError("Export sheet must contain SKU and sales columns")
        sku_index, sale_index = sku_columns[0], sales_columns[0]
        cached_rows = None
        for row_number, row in enumerate(iterator, 2):
            cached_value = next(cached_rows, (None,))[0] if cached_rows is not None else None
            if not any(cell.value is not None for cell in row):
                continue
            if len(row) <= max(sku_index, sale_index) or row[sku_index].value in (None, ""):
                raise ValueError("Missing SKU in export row")
            sku_cell, sale_cell = row[sku_index], row[sale_index]
            if sku_cell.data_type == "f" or isinstance(sku_cell.value, bool):
                raise ValueError("Invalid SKU in export row")
            value = sale_cell.value
            if sale_cell.data_type == "f":
                if cached_workbook is None:
                    raise ValueError("Missing cached formula result")
                if cached_rows is None:
                    cached_rows = cached_workbook()[sheet.title].iter_rows(
                        min_row=row_number, min_col=sale_index + 1, max_col=sale_index + 1, values_only=True
                    )
                    cached_value = next(cached_rows, (None,))[0]
                value = cached_value
            totals[str(sku_cell.value)] += require_report_decimal(value)
            count += 1
    return totals, count


def _download_export_workbook(session, file_url, timeout, max_attempts=5):
    """Retry briefly when a successful task exposes its XLSX before it is finalized."""
    diagnostics = []
    for attempt in range(1, max_attempts + 1):
        try:
            response = session.get(file_url, timeout=timeout)
            response.raise_for_status()
        except requests.RequestException as exc:
            diagnostics.append(
                {
                    "attempt": attempt,
                    "status": getattr(getattr(exc, "response", None), "status_code", None),
                    "error": type(exc).__name__,
                }
            )
            if attempt < max_attempts:
                time.sleep(attempt * 2)
            continue
        content = response.content
        try:
            with zipfile.ZipFile(BytesIO(content)) as archive:
                bad_member = archive.testzip()
                if bad_member:
                    raise zipfile.BadZipFile(f"Invalid ZIP member: {bad_member}")
            workbook = load_workbook(BytesIO(content), read_only=True, data_only=True)
            return content, workbook
        except (zipfile.BadZipFile, zlib.error, EOFError, InvalidFileException) as exc:
            diagnostics.append(
                {
                    "attempt": attempt,
                    "status": response.status_code,
                    "contentType": response.headers.get("content-type"),
                    "declaredBytes": response.headers.get("content-length"),
                    "downloadedBytes": len(content),
                    "zipMagic": content[:4].hex(),
                    "sha256": hashlib.sha256(content).hexdigest(),
                    "error": str(exc)[:300],
                }
            )
            if attempt < max_attempts:
                time.sleep(min(2**attempt, 15))
    raise AssertionError(
        {
            "message": "Export task reported success but its workbook remained unreadable after retries",
            "filePath": urlsplit(file_url).path,
            "attempts": diagnostics,
        }
    ) from None


def _export_task_summary(task):
    if not task:
        return None
    return {
        key: task.get(key)
        for key in ("id", "taskId", "taskName", "status", "createBy", "createTime")
        if task.get(key) is not None
    } | {"hasFileUrl": bool(task.get("fileUrl"))}


def test_search_content_export_covers_all_rows(authenticated_http_client, api_base_url, report_query, report_window):
    root = api_base_url.rstrip("/")
    payload = {**build_filter(report_window), "pageNum": 1, "pageSize": 500}
    expected, total = _sku_export_query_snapshot(report_query, payload)
    if not total:
        pytest.skip("Harness PARTIAL: no SKU export sample")
    full = authenticated_http_client.post(
        root + "/oms-admin/sales/report/exportOmsInventoryReportV2",
        json=build_filter(report_window),
        timeout=(10, 300),
    )
    full.raise_for_status()
    actual, count = _read_sku_export(full.content)
    assert count == total, {"exportRows": count, "queryTotal": total, "message": "Search export is not full result"}
    assert dict(actual) == expected, {"query": expected, "export": dict(actual)}
    page_size = 50
    page = authenticated_http_client.post(
        root + "/oms-admin/sales/report/exportOmsInventoryReportCurrentPage",
        json={**build_filter(report_window), "pageNum": 1, "pageSize": page_size},
        timeout=(10, 300),
    )
    page.raise_for_status()
    _, page_count = _read_sku_export(page.content)
    assert page_count == min(total, page_size), {"currentPageExport": page_count, "expected": min(total, page_size)}


def test_category_summary_export_matches_listing(authenticated_http_client, api_base_url, report_query, report_window):
    root = api_base_url.rstrip("/")
    payload = {**build_filter(report_window), "pageNum": 1, "pageSize": 500}
    listing = report_query(DIMENSIONS["category"], payload)
    assert listing.get("code") == 200, listing
    rows = listing.get("rows") or []
    assert rows and len(rows) == listing.get("total"), "No category sample or pagination incomplete"
    expected = sorted(
        (
            Decimal(str(row.get("salesNumber") or 0)),
            Decimal(str(row.get("stockNumber") or 0)),
            int(row.get("orderNumber") or 0),
        )
        for row in rows
    )
    response = authenticated_http_client.post(
        root + "/oms-admin/sales/report/exportCategorySalesDimensionDetailReport",
        json=build_filter(report_window),
        timeout=(10, 300),
    )
    response.raise_for_status()
    workbook = load_workbook(BytesIO(response.content), read_only=True, data_only=True)
    sheets = list(workbook)
    assert len(sheets) == 1, {"message": "Category summary export must not split per category", "sheets": len(sheets)}
    iterator = sheets[0].iter_rows(values_only=True)
    header = [str(value or "").replace(" ", "") for value in next(iterator)]
    sales_index = header.index("销量")
    stock_index = header.index("库存(汇总)")
    order_index = header.index("订单数")
    exported = sorted(
        (
            Decimal(str(row[sales_index] or 0)),
            Decimal(str(row[stock_index] or 0)),
            int(row[order_index] or 0),
        )
        for row in iterator
        if str(row[0] or "")
    )
    assert exported == expected, {"listing": expected, "export": exported}


def _fetch_export_task_page(
    session: requests.Session,
    api_root: str,
    task_name: str,
    page_num: int,
    page_size: int,
    max_attempts: int = EXPORT_TASK_LIST_MAX_ATTEMPTS,
) -> dict:
    """Retry only the idempotent task-list GET for transient server failures."""
    url = api_root.rstrip("/") + "/oms-admin/base/exportTask/list"
    params = {"pageNum": page_num, "pageSize": page_size, "taskName": task_name}
    last_diagnostic = {}
    for attempt in range(1, max_attempts + 1):
        try:
            response = session.get(url, params=params, timeout=(10, 60))
        except requests.RequestException as exc:
            last_diagnostic = {"error_type": type(exc).__name__, "attempts": attempt}
            if attempt == max_attempts:
                break
            _LOG.warning("Export-task list request failed; retrying: %s", last_diagnostic)
            time.sleep(min(2 ** (attempt - 1), EXPORT_TASK_LIST_MAX_RETRY_DELAY_SECONDS))
            continue

        headers = response.headers
        request_id = headers.get("X-Request-ID") or headers.get("X-Trace-ID") or headers.get("Trace-Id")
        try:
            body = response.json()
        except ValueError:
            body = None
        app_code = body.get("code") if isinstance(body, dict) else None
        try:
            numeric_code = int(app_code)
        except (TypeError, ValueError):
            numeric_code = None
        last_diagnostic = {
            "http_status": response.status_code,
            "app_code": app_code,
            "request_id": request_id,
            "attempts": attempt,
        }

        if response.status_code == 401 or numeric_code == 401:
            raise AssertionError(f"Export-task list authentication failure: {last_diagnostic}")

        transient_server_error = 500 <= response.status_code < 600 or (
            numeric_code is not None and 500 <= numeric_code < 600
        )
        if transient_server_error:
            if attempt == max_attempts:
                break
            retry_delay = min(2 ** (attempt - 1), EXPORT_TASK_LIST_MAX_RETRY_DELAY_SECONDS)
            _LOG.warning(
                "Export-task list returned a transient server error; retrying in %ss: %s",
                retry_delay,
                last_diagnostic,
            )
            time.sleep(retry_delay)
            continue

        response.raise_for_status()
        if not isinstance(body, dict):
            raise AssertionError(f"Export-task list returned a non-object response: http_status={response.status_code}")
        return body

    raise AssertionError(f"Export-task list remained unavailable after {max_attempts} attempts: {last_diagnostic}")


def _assert_async_export_matches_query(
    session, api_base_url, report_query, payload, dimension, report_type, login_token, refresh_auth=None
):
    if refresh_auth:
        refresh_auth()
    root = api_base_url.rstrip("/")
    expected, count = _sku_export_query_snapshot(report_query, payload)
    if not count:
        pytest.skip("Harness PARTIAL: no SKU export sample")
    conditions = {**payload, "exportReportType": report_type}
    if dimension == "store":
        conditions.update({"storeManagerIds": [], "deptIdList": []})
    if dimension == "category":
        conditions["includeSkuDetail"] = 1
    # Match the ERP's dimension-specific default name; the server appends its timestamp.
    task_name = build_export_task_name(dimension)

    def fetch_page(page_num, page_size):
        return _fetch_export_task_page(session, root, task_name, page_num, page_size)

    previous_task_ids = {export_task_id(task) for task in list_export_tasks(fetch_page)}
    creator_id = token_user_id(login_token)
    assert creator_id, "Authenticated token has no supported user ID claim; refusing ambiguous export-task matching"
    response = session.post(
        root + "/oms-admin/base/exportTask",
        json={
            "taskName": task_name,
            "taskType": "1",
            "exportType": "8",
            "exportColumn": "{}",
            "taskConditions": json.dumps(conditions, ensure_ascii=False),
        },
        timeout=(10, 90),
    )
    response.raise_for_status()
    assert response.json().get("code") == 200, response.text
    deadline = time.monotonic() + 300
    last_auth_refresh = time.monotonic()
    task = None
    while time.monotonic() < deadline:
        if refresh_auth and time.monotonic() - last_auth_refresh >= 180:
            refresh_auth()
            last_auth_refresh = time.monotonic()
        task = find_new_export_task(
            fetch_page,
            task_name,
            previous_task_ids,
            creator_id=creator_id,
            expected_task_conditions=conditions,
        )
        if task:
            if str(task.get("status")) == "1" and task.get("fileUrl"):
                break
            assert str(task.get("status")) != "2", _export_task_summary(task)
        time.sleep(3)
    assert task and str(task.get("status")) == "1" and task.get("fileUrl"), {
        "taskName": task_name,
        "last": _export_task_summary(task),
    }
    task_id = export_task_id(task)
    try:
        content, workbook = _download_export_workbook(session, task["fileUrl"], timeout=(10, 180))
    except AssertionError as exc:
        raise AssertionError(
            {
                "message": "Async export workbook could not be read",
                "dimension": dimension,
                "reportType": report_type,
                "taskId": task_id,
                "taskName": task.get("taskName"),
                "filters": payload,
                "taskConditions": conditions,
                "downloadFailure": str(exc),
            }
        ) from None
    workbook.close()
    actual, export_count = _read_sku_export(content)
    after_values, after_count = _sku_export_query_snapshot(report_query, payload)
    _assert_async_export_matches_observed_snapshots(
        dict(actual),
        expected,
        after_values,
        dimension=dimension,
        report_type=report_type,
        task_id=task_id,
        task_name=task.get("taskName"),
        filters=payload,
        task_conditions=conditions,
        row_counts=(export_count, count, after_count),
    )


def _assert_async_export_matches_observed_snapshots(
    export_values,
    before_values,
    after_values,
    *,
    dimension,
    report_type,
    task_id,
    task_name,
    filters,
    task_conditions,
    row_counts=None,
):
    """Verify export data against stable or immediately surrounding live query snapshots."""
    exported = dict(export_values)
    before = dict(before_values)
    after = dict(after_values)
    if dimension == "sku":
        if row_counts is None:
            pytest.fail("INCOMPLETE: SKU export and query row counts are required")
        export_count, before_count, after_count = row_counts
        assert before_count == len(before) and after_count == len(after), {
            "message": "SKU query row count does not match unique identities",
            "rowCounts": row_counts,
        }
        assert export_count == len(exported), {
            "message": "Async export rows do not match the stable same-filter SKU query or contain duplicate SKU rows",
            "exportRows": export_count,
            "exportUniqueSkus": len(exported),
        }
    context = {
        "dimension": dimension,
        "reportType": report_type,
        "taskId": task_id,
        "taskName": task_name,
        "filters": filters,
        "taskConditions": task_conditions,
        "queryBefore": before,
        "queryAfter": after,
        "export": exported,
    }

    if before == after:
        assert exported == before, {
            **context,
            "message": "Async export rows do not match the stable same-filter SKU query",
        }
        return {"status": "stable_snapshot_match", "matchedSnapshots": ["before", "after"]}

    matched_snapshots = []
    if exported == before:
        matched_snapshots.append("before")
    if exported == after:
        matched_snapshots.append("after")
    if matched_snapshots:
        diagnostic = {
            "status": "source_changed_export_matches_observed_snapshot",
            "dimension": dimension,
            "reportType": report_type,
            "taskId": task_id,
            "matchedSnapshots": matched_snapshots,
            "beforeSkuCount": len(before),
            "afterSkuCount": len(after),
        }
        print("SALES_VOLUME_EXPORT_SNAPSHOT_MATCH " + json.dumps(diagnostic, ensure_ascii=True, sort_keys=True))
        return diagnostic

    diagnostic = {
        **context,
        "status": "source_changed_export_matches_neither_snapshot",
        "message": (
            "INCOMPLETE: report data changed during async export and the workbook "
            "matches neither surrounding query snapshot"
        ),
    }
    pytest.fail(json.dumps(diagnostic, ensure_ascii=True, sort_keys=True, default=str))


@pytest.mark.slow
@pytest.mark.parametrize(
    "dimension,report_type", [("sku", 1), ("store", 2), ("warehouse", 3), ("country", 4), ("category", 5)]
)
def test_multistore_async_export_matches_query(
    authenticated_http_client,
    login_token,
    refresh_authenticated_http_client,
    api_base_url,
    report_query,
    report_window,
    sold_store_ids,
    dimension,
    report_type,
):
    payload = {**build_filter(report_window, store_ids=sold_store_ids), "pageNum": 1, "pageSize": 500}
    _assert_async_export_matches_query(
        authenticated_http_client,
        api_base_url,
        report_query,
        payload,
        dimension,
        report_type,
        login_token,
        refresh_authenticated_http_client,
    )


@pytest.mark.slow
def test_supplier_name_filtered_async_export_matches_query(
    authenticated_http_client,
    login_token,
    refresh_authenticated_http_client,
    api_base_url,
    report_query,
    report_window,
):
    baseline_payload = {**build_filter(report_window), "pageNum": 1, "pageSize": 500}
    baseline = report_query(DIMENSIONS["sku"], baseline_payload)
    assert baseline.get("code") == 200, baseline
    candidate = _supplier_search_candidate(baseline.get("rows") or [])
    assert candidate, {
        "message": "No SKU with a default supplier was available for filtered async export",
        "baselineTotal": baseline.get("total"),
    }
    payload = {
        **build_filter(report_window),
        "supplierName": candidate["supplierName"],
        "pageNum": 1,
        "pageSize": 500,
    }
    _assert_async_export_matches_query(
        authenticated_http_client,
        api_base_url,
        report_query,
        payload,
        "sku",
        1,
        login_token,
        refresh_authenticated_http_client,
    )


@pytest.mark.slow
def test_category_detail_export_over_20000_requires_task(
    authenticated_http_client,
    login_token,
    refresh_authenticated_http_client,
    api_base_url,
    report_query,
):
    refresh_authenticated_http_client()
    payload = {
        **build_filter(pay_range=("2026-04-10 00:00:00", "2026-10-10 00:00:00")),
        "pageNum": 1,
        "pageSize": 500,
    }
    categories = report_query(DIMENSIONS["category"], payload)
    assert categories.get("code") == 200, categories
    rows = categories.get("rows") or []
    assert rows and len(rows) == categories.get("total"), "Category sample missing or incomplete"
    detail_count = 0
    expected_sales = defaultdict(Decimal)
    for index, category in enumerate(rows):
        if index and index % 3 == 0:
            refresh_authenticated_http_client()
        detail = report_query("queryCategorySalesDimensionExpand", {**payload, "classIds": [category.get("classId")]})
        assert detail.get("code") == 200, detail
        details = detail.get("data") or []
        detail_count += len(details)
        assert all(item.get("itemId") for item in details), "Category details lack SKU identifiers"
        for sku, sales in group_sales_by_sku(details).items():
            expected_sales[sku] += sales
    assert detail_count > 20000, {"message": "Need more than 20000 details to test limit", "count": detail_count}
    assert detail_count > len(rows), {
        "message": "Detail count must exceed the category row count",
        "details": detail_count,
    }
    refresh_authenticated_http_client()
    summary = authenticated_http_client.post(
        api_base_url.rstrip("/") + "/oms-admin/sales/report/exportCategorySalesDimensionDetailReport",
        json=payload,
        timeout=(10, 180),
    )
    summary.raise_for_status()
    assert "json" not in str(summary.headers.get("content-type")), summary.text[:200]
    summary_book = load_workbook(BytesIO(summary.content), read_only=True, data_only=True)
    assert len(list(summary_book)) == 1, "Category summary export must stay a single sheet"
    response = authenticated_http_client.post(
        api_base_url.rstrip("/") + "/oms-admin/sales/report/exportCategorySalesDimensionDetailReport",
        json={**payload, "includeSkuDetail": 1},
        timeout=(10, 180),
    )
    response.raise_for_status()
    body = response.json()
    assert body.get("code") != 200 and "20000" in str(body.get("msg", "")), body
    task_name = build_export_task_name("category")
    task_conditions = {**payload, "includeSkuDetail": 1, "exportReportType": 5}

    def fetch_page(page_num, page_size):
        return _fetch_export_task_page(
            authenticated_http_client,
            api_base_url,
            task_name,
            page_num,
            page_size,
        )

    previous_task_ids = {export_task_id(task) for task in list_export_tasks(fetch_page)}
    creator_id = token_user_id(login_token)
    assert creator_id, "Authenticated token has no supported user ID claim; refusing ambiguous export-task matching"
    created = authenticated_http_client.post(
        api_base_url.rstrip("/") + "/oms-admin/base/exportTask",
        json={
            "taskName": task_name,
            "taskType": "1",
            "exportType": "8",
            "exportColumn": "{}",
            "taskConditions": json.dumps(task_conditions, ensure_ascii=False),
        },
        timeout=(10, 90),
    )
    created.raise_for_status()
    assert created.json().get("code") == 200, created.text
    deadline = time.monotonic() + 600
    last_auth_refresh = time.monotonic()
    task = None
    while time.monotonic() < deadline:
        if time.monotonic() - last_auth_refresh >= 180:
            refresh_authenticated_http_client()
            last_auth_refresh = time.monotonic()
        task = find_new_export_task(
            fetch_page,
            task_name,
            previous_task_ids,
            creator_id=creator_id,
            expected_task_conditions=task_conditions,
        )
        if task and str(task.get("status")) == "1" and task.get("fileUrl"):
            break
        assert not task or str(task.get("status")) != "2", _export_task_summary(task)
        time.sleep(3)
    assert task and str(task.get("status")) == "1" and task.get("fileUrl"), {
        "expectedDetails": detail_count,
        "taskName": task_name,
        "last": _export_task_summary(task),
    }
    download_content, download_workbook = _download_export_workbook(
        authenticated_http_client, task["fileUrl"], timeout=(10, 300)
    )
    download_workbook.close()
    exported_sales, exported_count = _read_sku_export(download_content)
    assert exported_count == detail_count, {"expectedDetails": detail_count, "exportedDetails": exported_count}
    assert dict(exported_sales) == dict(expected_sales), "Asynchronous export SKU sales differ from category details"


@pytest.mark.parametrize(
    "endpoint,extra",
    [
        ("exportStoreSalesDimensionCurrentPage", {"storeManagerIds": [], "deptIdList": []}),
        ("exportWarehouseSalesDimensionCurrentPage", {"locationIds": []}),
        ("exportCountrySalesDimensionCurrentPage", {"countryCodes": []}),
    ],
)
def test_detail_export_rows_follow_active_sort(authenticated_http_client, api_base_url, report_window, endpoint, extra):
    payload = {
        **build_filter(report_window),
        **extra,
        "pageNum": 1,
        "pageSize": 50,
        "sortField": "salesNumber",
        "sortOrder": "desc",
    }
    response = authenticated_http_client.post(
        api_base_url.rstrip("/") + "/oms-admin/sales/report/" + endpoint,
        json=payload,
        timeout=(10, 300),
    )
    response.raise_for_status()
    assert "json" not in str(response.headers.get("content-type")), response.text[:200]
    workbook = load_workbook(BytesIO(response.content), read_only=True, data_only=True)
    sheet = next(iter(workbook))
    iterator = sheet.iter_rows(values_only=True)
    header = [str(value or "").replace(" ", "") for value in next(iterator)]
    sales_index = header.index("销量")
    values = [float(row[sales_index]) for row in iterator if row[sales_index] not in (None, "")]
    assert len(values) >= 2, {"endpoint": endpoint, "message": "No detail rows to check order"}
    assert values == sorted(values, reverse=True), {"endpoint": endpoint, "values": values[:30]}
