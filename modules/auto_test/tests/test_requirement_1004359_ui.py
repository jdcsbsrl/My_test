"""Read-only UI regression for ERP order status report requirement 1004359."""

from __future__ import annotations

import json
import hashlib
import re
import time
from collections import Counter
from calendar import monthrange
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from playwright.sync_api import Browser, Page, TimeoutError as PlaywrightTimeoutError

from modules.auto_test.core.secret_provider import get_secret
from modules.auto_test.pages.login_page import LoginPage
from modules.auto_test.pages.sales_order_page import SalesOrderPage
from modules.trae_test.utils.runtime_paths import runtime_dir

TEST_ORIGIN = "https://erptest.dayoneerp.com"
REPORT_URL = f"{TEST_ORIGIN}/oms-ui/sales/salesReport/saleStatusReport"
REPORT_PATH = "/oms-ui/sales/salesReport/saleStatusReport"
REPORT_LABELS = ("总订单数含作废", "总订单数不含作废和退款")
REPORT_TABLE_HEADERS = (
    "总订单数含作废",
    "总订单数不含作废和退款",
    "未发货数",
    "已发货数",
    "退款数",
    "作废数",
)
ROLE_PROFILES = (
    ("ADMIN", "管理员"),
    ("LEADER", "组长"),
    ("MEMBER", "业务员"),
)
UNSHIPPED_STATUS_TABS = ("待审核", "待处理", "待付款", "配货中", "WMS发货中", "WMS取消发货")


def _calendar_months_before(today, months: int):
    target_month = today.month - months
    target_year = today.year + (target_month - 1) // 12
    target_month = (target_month - 1) % 12 + 1
    return today.replace(
        year=target_year,
        month=target_month,
        day=min(today.day, monthrange(target_year, target_month)[1]),
    )


def _test_date_windows() -> dict[str, str]:
    """Build current, three/four-month, and 90-day boundary windows."""
    today = datetime.now().date()
    three_month_start = _calendar_months_before(today, 3)
    return {
        "default_start": (today - timedelta(days=7)).isoformat(),
        "three_month_start": three_month_start.isoformat(),
        "over_limit_start": (three_month_start - timedelta(days=1)).isoformat(),
        "four_month_start": _calendar_months_before(today, 4).isoformat(),
        "ninety_day_start": (today - timedelta(days=89)).isoformat(),
        "ninety_one_day_start": (today - timedelta(days=90)).isoformat(),
        "end": today.isoformat(),
    }


def _safe_order_query_summary(response) -> dict[str, object]:
    """Extract payment-date counts from the order API, omitting every order detail."""
    try:
        payload = response.json()
    except Exception:
        return {"http_status": response.status, "json_response": False}

    data = payload.get("data") if isinstance(payload, dict) else None
    table = data.get("tableDataInfo") if isinstance(data, dict) else None
    if not isinstance(table, dict):
        table = data if isinstance(data, dict) else {}
    rows = table.get("rows") or table.get("list") or table.get("records") or []
    date_counts: Counter[str] = Counter()
    for row in rows:
        if not isinstance(row, dict):
            continue
        payment_time = str(row.get("payTime") or "").replace("T", " ").strip()
        payment_date = payment_time[:10]
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", payment_date):
            date_counts[payment_date] += 1

    return {
        "http_status": response.status,
        "business_code": payload.get("code") if isinstance(payload, dict) else None,
        "total_orders": table.get("total") if isinstance(table.get("total"), int) else None,
        "rows_on_page": len(rows),
        "payment_date_counts": dict(sorted(date_counts.items(), reverse=True)),
    }


def _safe_status_query_summary(response) -> dict[str, object]:
    """Summarize status and payment-date counts without retaining order details."""
    try:
        payload = response.json()
    except Exception as exc:
        headers = response.headers
        try:
            body_length = len(response.body())
        except Exception:
            body_length = None
        try:
            request_payload = response.request.post_data_json
        except Exception:
            request_payload = None
        return {
            "http_status": response.status,
            "json_response": False,
            "json_error_type": type(exc).__name__,
            "content_type": headers.get("content-type", "")[:120],
            "declared_content_length": headers.get("content-length", "")[:40],
            "body_length_bytes": body_length,
            "request_keys": (
                sorted(str(key)[:80] for key in request_payload) if isinstance(request_payload, dict) else []
            ),
        }

    data = payload.get("data") if isinstance(payload, dict) else None
    table = data.get("tableDataInfo") if isinstance(data, dict) else None
    if not isinstance(table, dict):
        table = data if isinstance(data, dict) else {}
    rows = table.get("rows") or table.get("list") or table.get("records") or []
    status_codes: Counter[str] = Counter()
    status_names: Counter[str] = Counter()
    date_status_counts: dict[str, Counter[str]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        status_code = str(row.get("orderStatus") or row.get("orderStatusCode") or "").strip()
        status_name = str(row.get("orderStatusName") or row.get("orderStatusText") or "").strip()
        if status_code:
            status_codes[status_code[:40]] += 1
        if status_name:
            status_names[status_name[:60]] += 1
        payment_time = str(row.get("payTime") or "").replace("T", " ").strip()
        payment_date = payment_time[:10]
        if status_code and re.fullmatch(r"\d{4}-\d{2}-\d{2}", payment_date):
            date_status_counts.setdefault(payment_date, Counter())[status_code[:40]] += 1

    try:
        request_payload = response.request.post_data_json
    except Exception:
        request_payload = None

    status_filters: dict[str, object] = {}

    def collect_status_filters(value: object, depth: int = 0) -> None:
        if depth > 3 or not isinstance(value, dict):
            return
        for key, item in value.items():
            if isinstance(item, dict):
                collect_status_filters(item, depth + 1)
            elif re.search(r"status", str(key), re.IGNORECASE):
                if isinstance(item, (str, int, float, bool)):
                    status_filters[str(key)[:80]] = str(item)[:80]
                elif isinstance(item, list):
                    status_filters[str(key)[:80]] = [str(part)[:80] for part in item[:20]]

    collect_status_filters(request_payload)
    return {
        "http_status": response.status,
        "business_code": payload.get("code") if isinstance(payload, dict) else None,
        "total_orders": table.get("total") if isinstance(table.get("total"), int) else None,
        "rows_on_page": len(rows),
        "request_status_filters": status_filters,
        "response_status_code_counts": dict(sorted(status_codes.items())),
        "response_status_name_counts": dict(sorted(status_names.items())),
        "payment_date_status_counts": {
            day: dict(sorted(counts.items())) for day, counts in sorted(date_status_counts.items())
        },
    }


def _safe_status_date_total(response, expected_date: str) -> dict[str, object]:
    """Read only totals and payment-date/status counts from a filtered order response."""
    try:
        payload = response.json()
    except Exception as exc:
        return {
            "http_status": response.status,
            "json_response": False,
            "json_error_type": type(exc).__name__,
        }

    data = payload.get("data") if isinstance(payload, dict) else None
    table = data.get("tableDataInfo") if isinstance(data, dict) else None
    if not isinstance(table, dict):
        table = data if isinstance(data, dict) else {}
    rows = table.get("rows") or table.get("list") or table.get("records") or []
    date_counts: Counter[str] = Counter()
    status_counts: Counter[str] = Counter()
    for row in rows:
        if not isinstance(row, dict):
            continue
        status = str(row.get("orderStatus") or row.get("orderStatusCode") or "").strip()
        payment_time = str(row.get("payTime") or "").replace("T", " ").strip()
        payment_date = payment_time[:10]
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", payment_date):
            date_counts[payment_date] += 1
            if status:
                status_counts[status[:40]] += 1
    total = table.get("total") if isinstance(table.get("total"), int) else None
    return {
        "http_status": response.status,
        "business_code": payload.get("code") if isinstance(payload, dict) else None,
        "total_orders": total,
        "rows_on_page": len(rows),
        "returned_payment_date_counts": dict(sorted(date_counts.items())),
        "returned_status_counts": dict(sorted(status_counts.items())),
        "date_filter_confirmed_by_rows": bool(not rows or set(date_counts) == {expected_date}),
    }


def _safe_status_range_total(response, start_date: str, end_date: str) -> dict[str, object]:
    """Read a status total and verify its returned sample dates stay inside a range."""
    try:
        payload = response.json()
    except Exception as exc:
        return {
            "http_status": response.status,
            "json_response": False,
            "json_error_type": type(exc).__name__,
        }

    data = payload.get("data") if isinstance(payload, dict) else None
    table = data.get("tableDataInfo") if isinstance(data, dict) else None
    if not isinstance(table, dict):
        table = data if isinstance(data, dict) else {}
    rows = table.get("rows") or table.get("list") or table.get("records") or []
    date_counts: Counter[str] = Counter()
    status_counts: Counter[str] = Counter()
    invalid_dates: Counter[str] = Counter()
    for row in rows:
        if not isinstance(row, dict):
            continue
        status = str(row.get("orderStatus") or row.get("orderStatusCode") or "").strip()
        payment_time = str(row.get("payTime") or "").replace("T", " ").strip()
        payment_date = payment_time[:10]
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", payment_date):
            date_counts[payment_date] += 1
            if status:
                status_counts[status[:40]] += 1
            if not start_date <= payment_date <= end_date:
                invalid_dates[payment_date] += 1
        else:
            invalid_dates[payment_date or "missing"] += 1

    total = table.get("total") if isinstance(table.get("total"), int) else None
    empty_confirmed = not rows and total == 0
    return {
        "http_status": response.status,
        "business_code": payload.get("code") if isinstance(payload, dict) else None,
        "total_orders": total,
        "rows_on_page": len(rows),
        "returned_payment_date_counts": dict(sorted(date_counts.items())),
        "returned_status_counts": dict(sorted(status_counts.items())),
        "out_of_range_or_missing_date_counts": dict(sorted(invalid_dates.items())),
        "date_filter_confirmed_by_rows": bool(empty_confirmed or (rows and not invalid_dates)),
    }


def _query_loading_state(page: Page, search_button) -> dict[str, object]:
    """Observe the query button and visible page-level loading indicators."""
    try:
        button_state = search_button.evaluate(
            "button => ({disabled: Boolean(button.disabled), "
            "loading_class: button.classList.contains('is-loading'), "
            "class_name: String(button.className || ''), "
            "text: (button.innerText || '').trim()})"
        )
    except Exception:
        button_state = {"unavailable": True}
    page_state = page.evaluate("""() => {
          const visible = element => {
            const style = window.getComputedStyle(element);
            return element.getClientRects().length > 0
              && style.visibility !== 'hidden' && style.display !== 'none';
          };
          const selectors = '.el-loading-mask, .el-loading-spinner, [aria-busy="true"], [data-loading="true"]';
          return {visible_loading_indicators: Array.from(document.querySelectorAll(selectors))
            .filter(visible).length};
        }""")
    return {"button": button_state, "page": page_state}


def _wait_for_report_idle(page: Page, timeout_ms: int = 60_000) -> None:
    """Wait for the report loading state to clear before another UI query."""
    page.wait_for_function(
        """() => {
          const visible = element => {
            const style = window.getComputedStyle(element);
            return element.getClientRects().length > 0
              && style.visibility !== 'hidden' && style.display !== 'none';
          };
          const selectors = '.el-loading-mask, .el-loading-spinner, [aria-busy="true"], [data-loading="true"]';
          const loading = Array.from(document.querySelectorAll(selectors)).some(visible);
          const buttons = Array.from(document.querySelectorAll('button'))
            .filter(button => /^(查询|搜索)$/.test((button.innerText || '').trim()));
          const buttonLoading = buttons.some(button =>
            button.classList.contains('is-loading') || /加载中/.test(button.innerText || ''));
          return !loading && !buttonLoading;
        }""",
        timeout=timeout_ms,
    )


def _safe_aggregate_fields(response) -> list[dict[str, int | float | str]]:
    """Return aggregate-like scalar fields only; never persist report rows or credentials."""
    try:
        payload = response.json()
    except Exception:
        return []

    found: list[dict[str, int | float | str]] = []

    def visit(value: object, depth: int = 0) -> None:
        if depth > 4 or not isinstance(value, dict):
            return
        for key, item in value.items():
            normalized = re.sub(r"[^a-z0-9]", "", str(key).lower())
            if (
                isinstance(item, (int, float))
                and not isinstance(item, bool)
                and any(token in normalized for token in ("count", "total", "num"))
            ):
                found.append({"field": str(key)[:80], "value": item})
            elif isinstance(item, dict):
                visit(item, depth + 1)

    visit(payload)
    return found[:100]


def _safe_request_metadata(request) -> dict[str, object]:
    """Retain request key names and date filters without customer IDs or full payloads."""
    try:
        payload = request.post_data_json
    except Exception:
        payload = None
    keys = sorted(str(key) for key in payload) if isinstance(payload, dict) else []
    dates: dict[str, str] = {}

    def visit(value: object, prefix: str = "", depth: int = 0) -> None:
        if depth > 3 or not isinstance(value, dict):
            return
        for key, item in value.items():
            name = f"{prefix}.{key}" if prefix else str(key)
            if isinstance(item, dict):
                visit(item, name, depth + 1)
            elif re.search(r"date|time", str(key), re.IGNORECASE) and isinstance(item, (str, int, float)):
                dates[name[:100]] = str(item)[:40]

    visit(payload)
    return {"request_keys": keys, "date_fields": dates}


def _safe_response_shape(response) -> dict[str, object]:
    """Summarize response structure and aggregate scalars, omitting row details."""
    try:
        payload = response.json()
    except Exception:
        return {"json_response": False}

    summary: dict[str, object] = {
        "json_response": True,
        "top_level_keys": sorted(str(key) for key in payload)[:80] if isinstance(payload, dict) else [],
    }
    if isinstance(payload, dict):
        for key in ("code", "success"):
            value = payload.get(key)
            if isinstance(value, (str, int, float, bool)):
                summary[key] = value
        data = payload.get("data")
        summary["data_type"] = type(data).__name__
        if isinstance(data, list):
            summary["data_rows"] = len(data)
        elif isinstance(data, dict):
            summary["data_keys"] = sorted(str(key) for key in data)[:80]
            for key in ("rows", "records", "list", "total", "count"):
                value = data.get(key)
                if isinstance(value, list):
                    summary["data_rows"] = len(value)
                elif isinstance(value, (int, float)) and not isinstance(value, bool):
                    summary[key] = value
        message = payload.get("msg") or payload.get("message")
        code = payload.get("code") if isinstance(payload, dict) else None
        if isinstance(message, str) and message and code not in (None, 200, "200"):
            normalized_message = message.lower()
            if re.search(r"日期|时间|范围|跨度|天数", message):
                category = "date_range_related"
            elif "timeout" in normalized_message or "超时" in message:
                category = "timeout_related"
            elif "permission" in normalized_message or "权限" in message:
                category = "permission_related"
            else:
                category = "other_business_error"
            summary["message_category"] = category
            summary["message_length"] = len(message)
    summary["aggregate_fields"] = _safe_aggregate_fields(response)
    return summary


def _capture_ui_summary(page: Page) -> dict[str, object]:
    """Capture page structure and requested aggregate labels without table-row content."""
    return page.evaluate(
        """expectedLabels => {
          const body = document.body?.innerText || '';
          const matches = label => Array.from(document.querySelectorAll('body *'))
            .filter(node => node.children.length === 0 && (node.innerText || '').trim() === label)
            .slice(0, 3)
            .map(node => (node.parentElement?.innerText || label).trim().slice(0, 100));
          return {
            title: document.title || '',
            path: location.pathname,
            denied: /(?:403|无权限|没有访问权限|无权访问)/i.test(body),
            labels: expectedLabels.map(label => ({
              label,
              present: body.includes(label),
              contexts: matches(label)
            })),
            unshipped_present: body.includes('未发货'),
            buttons: Array.from(document.querySelectorAll('button, [role="button"]'))
              .filter(node => node.getClientRects().length > 0)
              .map(node => (node.innerText || node.getAttribute('aria-label') || '').trim())
              .filter(Boolean).slice(0, 40),
            placeholders: Array.from(document.querySelectorAll('input'))
              .filter(node => node.getClientRects().length > 0)
              .map(node => node.getAttribute('placeholder') || node.getAttribute('aria-label') || '')
              .filter(Boolean).slice(0, 40),
            table_headers: Array.from(document.querySelectorAll(
              '.el-table__header-wrapper th, table thead th, [role="columnheader"]'))
              .map(node => (node.innerText || '').trim()).filter(Boolean).slice(0, 80),
            table_payment_dates: (() => {
              const headerNodes = Array.from(document.querySelectorAll('.el-table__header-wrapper th, table thead th'));
              const dateIndex = headerNodes.findIndex(node => /付款时间/.test((node.innerText || '').trim()));
              const body = document.querySelector('.el-table__body-wrapper tbody')
                || document.querySelector('table tbody');
              if (dateIndex < 0 || !body) return [];
              return Array.from(body.querySelectorAll('tr'))
                .filter(row => row.getClientRects().length > 0)
                .slice(0, 100)
                .map(row => (row.querySelectorAll('td')[dateIndex]?.innerText || '').trim().slice(0, 40));
            })(),
            table_count_values: (() => {
              const headerNodes = Array.from(document.querySelectorAll('.el-table__header-wrapper th, table thead th'));
              const headers = headerNodes.map(node => (node.innerText || '').trim());
              const countIndexes = headers.map((header, index) => ({header, index}))
                .filter(item => /总订单数|未发货数|已发货数|退款订单/.test(item.header));
              const body = document.querySelector('.el-table__body-wrapper tbody')
                || document.querySelector('table tbody');
              const rows = body
                ? Array.from(body.querySelectorAll('tr'))
                    .filter(row => row.getClientRects().length > 0)
                : [];
              return rows.slice(0, 100).map(row => {
                const cells = Array.from(row.querySelectorAll('td'));
                return countIndexes.map(item => ({
                  field: item.header,
                  value: (cells[item.index]?.innerText || '').trim().slice(0, 40)
                }));
              });
            })(),
            date_inputs: Array.from(document.querySelectorAll('input'))
              .filter(node => node.getClientRects().length > 0 && /时间|日期/.test(node.getAttribute('placeholder') || ''))
              .map(node => ({placeholder: node.getAttribute('placeholder') || '', has_value: Boolean(node.value)})
              ).slice(0, 10),
            empty_result: /暂无数据|无数据|No data/i.test(body)
          };
        }""",
        list(REPORT_LABELS),
    )


def _check_count_formula(summary: dict[str, object]) -> dict[str, object]:
    """Compare rendered non-refund total with the two displayed status counts."""
    rows = summary.get("table_count_values", [])
    comparable = 0
    nonzero = 0
    mismatches: list[dict[str, object]] = []

    def as_count(value: object) -> int | None:
        normalized = str(value or "").replace(",", "").strip()
        if not normalized.isdigit():
            return None
        return int(normalized)

    for row_index, values in enumerate(rows):
        fields = {item.get("field"): as_count(item.get("value")) for item in values}
        total = fields.get("总订单数不含作废和退款")
        unshipped = fields.get("未发货数")
        shipped = fields.get("已发货数")
        if total is None or unshipped is None or shipped is None:
            continue
        comparable += 1
        nonzero += int(any((total, unshipped, shipped)))
        expected = unshipped + shipped
        if total != expected:
            mismatches.append({"row": row_index + 1, "actual": total, "expected": expected})

    if mismatches:
        status = "mismatch"
    elif nonzero:
        status = "matched_with_nonzero_samples"
    elif comparable:
        status = "zero_only_no_positive_sample"
    else:
        status = "no_comparable_rows"
    return {
        "status": status,
        "comparable_rows": comparable,
        "nonzero_rows": nonzero,
        "mismatches": mismatches,
    }


@pytest.mark.ui
@pytest.mark.p1
@pytest.mark.requirement("1004359")
def test_order_status_report_read_only_role_matrix_1004359(browser: Browser, config_manager) -> None:
    """Use order API dates and test report windows once per role."""
    assert config_manager.env == "test", f"Expected TEST environment, got {config_manager.env}"
    config_manager.validate_endpoint(REPORT_URL, purpose="ui", allow_external=False)
    origin = urlsplit(REPORT_URL)
    assert f"{origin.scheme}://{origin.netloc}" == TEST_ORIGIN
    windows = _test_date_windows()
    order_api_url = f"{config_manager.api_base_url.rstrip('/')}/oms-admin/sales/order/batchListNew"
    config_manager.validate_endpoint(order_api_url, purpose="api", allow_external=False)

    role_results: list[dict[str, object]] = []
    for role_key, role_label in ROLE_PROFILES:
        result: dict[str, object] = {
            "role": role_label,
            "credential_profile": role_key,
            "login": "not_started",
            "page_access": "not_started",
            "blocking_findings": [],
            "non_blocking_findings": [],
            "needs_confirmation": [],
            "order_api_pages": [],
            "query_responses": [],
            "report_queries": [],
        }
        username = get_secret(f"{role_key}_USERNAME", environment="test")
        password = get_secret(f"{role_key}_PASSWORD", environment="test")
        if not username or not password:
            result["login"] = "blocked_missing_credentials"
            result["blocking_findings"].append("本地测试凭证未配置")
            role_results.append(result)
            continue

        context = browser.new_context()
        page = context.new_page()
        request_started: dict[object, dict[str, object]] = {}
        recorded_responses: dict[object, dict[str, object]] = {}
        query_responses: list[dict[str, object]] = result["query_responses"]

        def on_request(request) -> None:
            path = urlsplit(request.url).path
            if request.resource_type in {"xhr", "fetch"} and path.endswith("/sales/order/report/queryOrderNumReport"):
                request_started[request] = {
                    "started": time.perf_counter(),
                    **_safe_request_metadata(request),
                }

        def record_response(response) -> dict[str, object] | None:
            request = response.request
            path = urlsplit(response.url).path
            if urlsplit(response.url).netloc.lower() != origin.netloc.lower() or not path.endswith(
                "/sales/order/report/queryOrderNumReport"
            ):
                return None
            if request in recorded_responses:
                return recorded_responses[request]
            metadata = request_started.pop(request, None)
            if metadata is None:
                metadata = {
                    "started": time.perf_counter(),
                    **_safe_request_metadata(request),
                }
            record = {
                "method": request.method,
                "path": path[:240],
                "status": response.status,
                "duration_ms": round((time.perf_counter() - metadata["started"]) * 1000, 1),
                "request_keys": metadata["request_keys"],
                "date_fields": metadata["date_fields"],
                "response": _safe_response_shape(response),
            }
            recorded_responses[request] = record
            query_responses.append(record)
            return record

        def on_response(response) -> None:
            record_response(response)

        page.on("request", on_request)
        page.on("response", on_response)
        try:
            login_started = time.perf_counter()
            login_ok = LoginPage(page, config=config_manager).login(username, password)
            result["login"] = "passed" if login_ok else "failed"
            result["login_duration_ms"] = round((time.perf_counter() - login_started) * 1000, 1)
            if not login_ok:
                result["blocking_findings"].append("该角色无法登录 TEST")
                role_results.append(result)
                continue

            # Find real paid-order dates through the authenticated order-list API.
            order_api_records: list[dict[str, object]] = []
            seen_order_requests: dict[object, dict[str, object]] = {}

            def record_order_response(response) -> dict[str, object] | None:
                request = response.request
                path = urlsplit(response.url).path
                api_host = urlsplit(config_manager.api_base_url).netloc.lower()
                if (
                    urlsplit(response.url).netloc.lower() != api_host
                    or not path.endswith("/sales/order/batchListNew")
                    or request.method != "POST"
                ):
                    return None
                if request in seen_order_requests:
                    return seen_order_requests[request]
                summary = _safe_order_query_summary(response)
                seen_order_requests[request] = summary
                order_api_records.append(summary)
                return summary

            def on_order_response(response) -> None:
                record_order_response(response)

            page.on("response", on_order_response)
            order_page = SalesOrderPage(page)
            order_api_error: str | None = None
            try:
                order_page.navigate_to("sales/order/saleOrder")
                order_page.wait_for_order_page_ready(timeout=60_000)
                order_page.wait_for_loading_complete(timeout=60_000)
                page.wait_for_timeout(150)
                if not order_api_records:
                    order_search = page.get_by_role("button", name="搜索", exact=True)
                    if order_search.count() == 1 and order_search.is_enabled():
                        with page.expect_response(
                            lambda response: (
                                urlsplit(response.url).path.endswith("/sales/order/batchListNew")
                                and response.request.method == "POST"
                            ),
                            timeout=60_000,
                        ) as order_event:
                            order_search.click(timeout=10_000)
                        record_order_response(order_event.value)
                        order_page.wait_for_loading_complete(timeout=60_000)

                def choose_sample_date() -> str | None:
                    date_counts: Counter[str] = Counter()
                    for api_page in order_api_records:
                        counts = api_page.get("payment_date_counts", {})
                        if not isinstance(counts, dict):
                            continue
                        for day, count in counts.items():
                            try:
                                day_text = datetime.strptime(str(day), "%Y-%m-%d").date().isoformat()
                            except ValueError:
                                continue
                            if windows["three_month_start"] <= day_text <= windows["end"]:
                                date_counts[day_text] += int(count)
                    if not date_counts:
                        return None
                    return max(date_counts, key=lambda day: (date_counts[day], day))

                for _ in range(4):
                    if choose_sample_date():
                        break
                    next_button = page.locator(".el-pagination button.btn-next, button[aria-label*='下一页']").first
                    if next_button.count() == 0 or not next_button.is_visible() or next_button.is_disabled():
                        break
                    with page.expect_response(
                        lambda response: (
                            urlsplit(response.url).path.endswith("/sales/order/batchListNew")
                            and response.request.method == "POST"
                        ),
                        timeout=60_000,
                    ) as next_event:
                        next_button.click(timeout=10_000)
                    record_order_response(next_event.value)
                    order_page.wait_for_loading_complete(timeout=60_000)
            except Exception as exc:
                order_api_error = type(exc).__name__

            payment_date_counts: Counter[str] = Counter()
            for api_page in order_api_records:
                counts = api_page.get("payment_date_counts", {})
                if not isinstance(counts, dict):
                    continue
                for day, count in counts.items():
                    try:
                        day_text = datetime.strptime(str(day), "%Y-%m-%d").date().isoformat()
                    except ValueError:
                        continue
                    if windows["three_month_start"] <= day_text <= windows["end"]:
                        payment_date_counts[day_text] += int(count)
            sample_date = (
                max(payment_date_counts, key=lambda day: (payment_date_counts[day], day))
                if payment_date_counts
                else None
            )
            result["order_api_query"] = {
                "endpoint": "/oms-admin/sales/order/batchListNew",
                "response_count": len(order_api_records),
                "http_statuses": [item.get("http_status") for item in order_api_records],
                "business_codes": [item.get("business_code") for item in order_api_records],
                "total_orders_first_page": (order_api_records[0].get("total_orders") if order_api_records else None),
                "rows_scanned": sum(int(item.get("rows_on_page") or 0) for item in order_api_records),
                "payment_date_counts": dict(sorted(payment_date_counts.items())),
                "sample_date": sample_date,
            }
            if order_api_error:
                result["needs_confirmation"].append(f"销售订单查询API未完整取样（{order_api_error}）")
            if not sample_date:
                result["needs_confirmation"].append("订单查询API近三个月样本没有可用付款日期")

            page.goto(REPORT_URL, wait_until="domcontentloaded", timeout=60_000)
            try:
                page.wait_for_load_state("networkidle", timeout=15_000)
            except Exception:
                pass
            page.wait_for_timeout(250)
            current_path = urlsplit(page.url).path
            result["page_path"] = current_path
            if "/login" in current_path.lower():
                result["page_access"] = "blocked_login_redirect"
                result["blocking_findings"].append("打开报表时被重定向到登录页")
                role_results.append(result)
                continue
            if current_path != REPORT_PATH:
                result["page_access"] = "unexpected_route"
                result["blocking_findings"].append(f"报表路由未打开：{current_path}")
                role_results.append(result)
                continue

            result["page_access"] = "passed"
            initial_ui = _capture_ui_summary(page)
            result["ui"] = initial_ui
            if initial_ui.get("denied"):
                result["blocking_findings"].append("页面显示无权限或 403")
            missing_headers = [header for header in REPORT_TABLE_HEADERS if header not in initial_ui["table_headers"]]
            if missing_headers:
                result["non_blocking_findings"].append("缺少报表统计列：" + "、".join(missing_headers))
            missing_labels = [item["label"] for item in initial_ui["labels"] if not item["present"]]
            if missing_labels:
                result["non_blocking_findings"].append("缺少需求列名：" + "、".join(missing_labels))
            if not initial_ui["unshipped_present"]:
                result["non_blocking_findings"].append("页面未找到未发货统计文本")

            start_input = page.get_by_placeholder("付款开始日期", exact=True)
            end_input = page.get_by_placeholder("付款结束日期", exact=True)
            if start_input.count() != 1 or end_input.count() != 1:
                result["blocking_findings"].append("付款日期范围筛选项缺失或不唯一")
                role_results.append(result)
                continue
            search_button = page.get_by_role("button", name=re.compile(r"^(查询|搜索)$"))
            if search_button.count() != 1 or not search_button.is_visible():
                result["blocking_findings"].append("报表查询按钮缺失或不唯一")
                role_results.append(result)
                continue

            def validation_summary() -> dict[str, object]:
                selector = ".el-message__content, .el-form-item__error, [role='alert']"
                try:
                    texts = [
                        re.sub(r"\s+", " ", value).strip()
                        for value in page.locator(selector).all_text_contents()
                        if value and value.strip()
                    ]
                except Exception:
                    texts = []
                return {
                    "message_categories": [
                        "date_range_related" if re.search(r"日期|时间|范围|跨度|天数", value) else "other_validation"
                        for value in texts
                    ],
                    "message_lengths": [len(value) for value in texts],
                }

            def query_report_window(name: str, start_date: str, end_date: str) -> dict[str, object]:
                record: dict[str, object] = {
                    "name": name,
                    "window": [start_date, end_date],
                    "submitted": False,
                }
                try:
                    _wait_for_report_idle(page)
                except PlaywrightTimeoutError:
                    record["loading_stuck_before_query"] = True
                    result["blocking_findings"].append(
                        f"{name}查询前页面仍在loading；为避免重复操作，停止该角色后续查询"
                    )
                    return record

                start_input.fill(start_date)
                start_input.press("Tab")
                end_input.fill(end_date)
                end_input.press("Tab")
                if not search_button.is_enabled():
                    record["ui_validation"] = validation_summary()
                    return record

                loading_state: dict[str, object] = {}
                try:
                    with page.expect_response(
                        lambda response: (
                            urlsplit(response.url).path.endswith("/sales/order/report/queryOrderNumReport")
                            and response.request.method == "POST"
                        ),
                        timeout=30_000,
                    ) as query_event:
                        search_button.click(timeout=10_000)
                        page.wait_for_timeout(50)
                        loading_state = _query_loading_state(page, search_button)
                except PlaywrightTimeoutError:
                    record["submitted"] = True
                    record["loading_state"] = loading_state
                    record["ui_validation"] = validation_summary()
                    try:
                        _wait_for_report_idle(page, timeout_ms=10_000)
                    except PlaywrightTimeoutError:
                        record["loading_stuck_after_query"] = True
                        result["blocking_findings"].append(f"{name}查询后loading未结束，停止该角色后续查询")
                    result["report_queries"].append(record)
                    return record

                record["submitted"] = True
                response = query_event.value
                response_record = record_response(response) or {}
                response_data = response_record.get("response", {})
                loading_observed = bool(
                    loading_state.get("button", {}).get("loading_class")
                    or loading_state.get("page", {}).get("visible_loading_indicators", 0)
                )
                record.update(
                    {
                        "http_status": response.status,
                        "business_code": response_data.get("code"),
                        "message_category": response_data.get("message_category"),
                        "duration_ms": response_record.get("duration_ms"),
                        "loading_state": loading_state,
                        "loading_observed": loading_observed,
                    }
                )
                if response.status != 200:
                    result["non_blocking_findings"].append(f"{name}查询返回HTTP {response.status}")
                try:
                    _wait_for_report_idle(page)
                except PlaywrightTimeoutError:
                    record["loading_stuck_after_query"] = True
                    result["blocking_findings"].append(f"{name}查询后loading未结束，停止该角色后续查询")
                    result["report_queries"].append(record)
                    return record

                page.wait_for_timeout(150)
                if response.status == 200 and record["business_code"] in (200, "200"):
                    ui = _capture_ui_summary(page)
                    record["ui_rows"] = len(ui.get("table_count_values", []))
                    record["formula_check"] = _check_count_formula(ui)
                    record["table_headers"] = ui.get("table_headers", [])
                    api_rows = response_data.get("data_rows")
                    if isinstance(api_rows, int):
                        record["api_rows"] = api_rows
                        record["api_ui_row_difference"] = api_rows - record["ui_rows"]
                    if not loading_observed:
                        result["non_blocking_findings"].append(f"{name}成功查询期间未观察到loading状态")
                else:
                    record["ui_validation"] = validation_summary()
                result["report_queries"].append(record)
                return record

            default_query = next(
                (
                    item
                    for item in query_responses
                    if item.get("date_fields", {}).get("payTimeBegin") == windows["default_start"]
                    and item.get("date_fields", {}).get("payTimeEnd") == windows["end"]
                ),
                None,
            )
            if default_query:
                result["default_query"] = {
                    "http_status": default_query.get("status"),
                    "business_code": default_query.get("response", {}).get("code"),
                    "duration_ms": default_query.get("duration_ms"),
                }
            else:
                result["needs_confirmation"].append("打开报表后未捕获到默认日期范围的自动查询")

            stopped_for_loading = False
            if sample_date:
                sample_query = query_report_window("order_sample_day", sample_date, sample_date)
                result["sample_day_formula_check"] = sample_query.get("formula_check")
                stopped_for_loading = bool(
                    sample_query.get("loading_stuck_before_query") or sample_query.get("loading_stuck_after_query")
                )
                if sample_query.get("formula_check", {}).get("mismatches"):
                    result["non_blocking_findings"].append("订单样本日新增列与未发货数、已发货数之和不一致")

            three_month_query = None
            over_limit_query = None
            if not stopped_for_loading:
                three_month_query = query_report_window(
                    "three_calendar_months",
                    windows["three_month_start"],
                    windows["end"],
                )
                result["three_month_formula_check"] = three_month_query.get("formula_check")
                stopped_for_loading = bool(
                    three_month_query.get("loading_stuck_before_query")
                    or three_month_query.get("loading_stuck_after_query")
                )
                if three_month_query.get("formula_check", {}).get("mismatches"):
                    result["non_blocking_findings"].append("三个月范围新增列与未发货数、已发货数之和不一致")

            if not stopped_for_loading:
                over_limit_query = query_report_window(
                    "one_day_over_three_months",
                    windows["over_limit_start"],
                    windows["end"],
                )
                stopped_for_loading = bool(
                    over_limit_query.get("loading_stuck_before_query")
                    or over_limit_query.get("loading_stuck_after_query")
                )

            def query_succeeded(query: dict[str, object] | None) -> bool:
                return bool(query and query.get("http_status") == 200 and query.get("business_code") in (200, "200"))

            def date_range_rejected(query: dict[str, object] | None) -> bool:
                if not query:
                    return False
                if query.get("message_category") == "date_range_related":
                    return True
                categories = query.get("ui_validation", {}).get("message_categories", [])
                return "date_range_related" in categories

            if query_succeeded(three_month_query) and date_range_rejected(over_limit_query):
                result["range_limit_observation"] = {
                    "accepted_window": three_month_query["window"],
                    "rejected_window": over_limit_query["window"],
                    "conclusion": "页面接受恰好三个月，拒绝再向前一天",
                }
            elif three_month_query and not query_succeeded(three_month_query):
                if date_range_rejected(three_month_query) and not stopped_for_loading:
                    ninety_day_query = query_report_window(
                        "ninety_days",
                        windows["ninety_day_start"],
                        windows["end"],
                    )
                    if ninety_day_query.get("loading_stuck_after_query") or ninety_day_query.get(
                        "loading_stuck_before_query"
                    ):
                        result["needs_confirmation"].append("三个月范围被拒绝，90/91天边界未得到明确结果")
                    else:
                        ninety_one_query = query_report_window(
                            "ninety_one_days",
                            windows["ninety_one_day_start"],
                            windows["end"],
                        )
                        if ninety_one_query.get("loading_stuck_after_query") or ninety_one_query.get(
                            "loading_stuck_before_query"
                        ):
                            result["needs_confirmation"].append("三个月范围被拒绝，90/91天边界未得到明确结果")
                        elif (
                            query_succeeded(sample_query)
                            and date_range_rejected(ninety_day_query)
                            and date_range_rejected(ninety_one_query)
                        ):
                            # Binary search the page's maximum range. Probe lengths are
                            # unique and every submission waits for the previous loading
                            # state to clear in query_report_window().
                            low_days = 1
                            high_days = 90
                            queries_by_days = {
                                90: ninety_day_query,
                                91: ninety_one_query,
                            }
                            range_boundary_stuck = False
                            while high_days - low_days > 1:
                                candidate_days = (
                                    30
                                    if 30 not in queries_by_days and low_days < 30 < high_days
                                    else ((low_days + high_days) // 2)
                                )
                                if candidate_days in queries_by_days:
                                    candidate_days = (low_days + high_days) // 2
                                start_date = (
                                    datetime.strptime(windows["end"], "%Y-%m-%d").date()
                                    - timedelta(days=candidate_days - 1)
                                ).isoformat()
                                candidate = query_report_window(
                                    f"range_probe_{candidate_days}_days",
                                    start_date,
                                    windows["end"],
                                )
                                queries_by_days[candidate_days] = candidate
                                if candidate.get("loading_stuck_after_query") or candidate.get(
                                    "loading_stuck_before_query"
                                ):
                                    range_boundary_stuck = True
                                    break
                                if query_succeeded(candidate):
                                    low_days = candidate_days
                                elif date_range_rejected(candidate):
                                    high_days = candidate_days
                                else:
                                    result["needs_confirmation"].append(
                                        f"{candidate_days}天范围返回非日期范围错误，无法继续确定上限"
                                    )
                                    break

                            if range_boundary_stuck:
                                result["needs_confirmation"].append("范围边界探测期间loading未结束")
                            elif high_days - low_days == 1:
                                result["range_limit_observation"] = {
                                    "accepted_window": (
                                        queries_by_days[low_days].get("window")
                                        if low_days in queries_by_days
                                        else sample_query.get("window")
                                    ),
                                    "rejected_window": queries_by_days[high_days].get("window"),
                                    "accepted_days": low_days,
                                    "rejected_days": high_days,
                                    "conclusion": f"页面接受{low_days}天，拒绝{high_days}天",
                                }
                            elif not result["needs_confirmation"]:
                                result["needs_confirmation"].append("三个月范围被拒绝，日期范围上限未能确定")
                        else:
                            result["needs_confirmation"].append("三个月范围被拒绝，90/91天边界未得到明确结果")
                else:
                    result["needs_confirmation"].append("三个月范围查询未成功，页面限制尚未定位")
            elif query_succeeded(over_limit_query) and not stopped_for_loading:
                four_month_query = query_report_window(
                    "four_calendar_months",
                    windows["four_month_start"],
                    windows["end"],
                )
                if query_succeeded(four_month_query):
                    result["range_limit_observation"] = {
                        "accepted_window": four_month_query["window"],
                        "conclusion": "页面至少允许查询四个月",
                    }
                elif date_range_rejected(four_month_query):
                    result["needs_confirmation"].append("页面允许超过三个月，但四个月被拒绝；准确边界需继续收窄")
                else:
                    result["needs_confirmation"].append("四个月范围查询未成功，页面限制尚未定位")

            result["query_response_count"] = len(query_responses)
            result["query_max_duration_ms"] = max(
                (item["duration_ms"] for item in query_responses),
                default=None,
            )
            result["data_coverage"] = (
                "订单API样本日可用于公式核对"
                if result.get("sample_day_formula_check")
                else "无订单API付款日期样本，公式验证受限"
            )
        except Exception as exc:
            message = re.sub(r"\s+", " ", str(exc)).strip()
            result["blocking_findings"].append(f"UI步骤异常：{type(exc).__name__}: {message[:160]}")
        finally:
            context.close()
        role_results.append(result)

    reports_dir = Path(runtime_dir("reports")) / "requirement_1004359_ui"
    reports_dir.mkdir(parents=True, exist_ok=True)
    report_path = reports_dir / (
        f"order_status_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:8]}.json"
    )
    report = {
        "requirement_id": "1004359",
        "environment": config_manager.env,
        "target_path": REPORT_PATH,
        "read_only": True,
        "date_windows": windows,
        "roles": role_results,
        "limitations": [
            "本轮仅执行只读UI和查询API请求，没有创建或修改订单数据。",
            "订单查询API证据仅保留付款日期和数量，不保存订单号、客户数据或凭证。",
            "未发货数的六种来源状态尚未逐项核对；需要订单状态映射和同日期状态汇总。",
            "性能只记录本轮响应时间；需求没有定义SLA或历史基线。",
        ],
    }
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    console_summary = [
        {
            "role": item["role"],
            "login": item["login"],
            "page_access": item["page_access"],
            "order_api_query": item.get("order_api_query"),
            "default_query": item.get("default_query"),
            "report_queries": [
                {
                    "name": query.get("name"),
                    "window": query.get("window"),
                    "http_status": query.get("http_status"),
                    "business_code": query.get("business_code"),
                    "duration_ms": query.get("duration_ms"),
                    "loading_observed": query.get("loading_observed"),
                    "formula_check": query.get("formula_check"),
                    "api_rows": query.get("api_rows"),
                    "ui_rows": query.get("ui_rows"),
                }
                for query in item.get("report_queries", [])
            ],
            "range_limit_observation": item.get("range_limit_observation"),
            "data_coverage": item.get("data_coverage"),
            "needs_confirmation": item.get("needs_confirmation"),
            "blocking_findings": item.get("blocking_findings"),
            "non_blocking_findings": item.get("non_blocking_findings"),
        }
        for item in role_results
    ]
    print("1004359 UI role matrix: " + json.dumps(console_summary, ensure_ascii=False))
    print(f"1004359 UI report path: {report_path}")


@pytest.mark.ui
@pytest.mark.p1
@pytest.mark.requirement("1004359")
def test_unshipped_status_source_mapping_1004359(browser: Browser, config_manager) -> None:
    """Read each sales-order status tab and retain only status/date aggregates."""
    assert config_manager.env == "test", f"Expected TEST environment, got {config_manager.env}"
    order_url = f"{TEST_ORIGIN}/oms-ui/sales/order/saleOrder"
    config_manager.validate_endpoint(order_url, purpose="ui", allow_external=False)
    api_host = urlsplit(config_manager.api_base_url).netloc.lower()
    role_results: list[dict[str, object]] = []

    for role_key, role_label in ROLE_PROFILES:
        role_result: dict[str, object] = {
            "role": role_label,
            "login": "not_started",
            "page_access": "not_started",
            "visible_status_tabs": [],
            "status_tabs": [],
            "blocking_findings": [],
            "non_blocking_findings": [],
        }
        username = get_secret(f"{role_key}_USERNAME", environment="test")
        password = get_secret(f"{role_key}_PASSWORD", environment="test")
        if not username or not password:
            role_result["login"] = "blocked_missing_credentials"
            role_result["blocking_findings"].append("本地测试凭证未配置")
            role_results.append(role_result)
            continue

        context = browser.new_context()
        page = context.new_page()
        try:
            login_ok = LoginPage(page, config=config_manager).login(username, password)
            role_result["login"] = "passed" if login_ok else "failed"
            if not login_ok:
                role_result["blocking_findings"].append("该角色无法登录 TEST")
                role_results.append(role_result)
                continue

            page.goto(order_url, wait_until="domcontentloaded", timeout=60_000)
            order_page = SalesOrderPage(page)
            order_page.wait_for_order_page_ready(timeout=60_000)
            role_result["page_access"] = "passed"
            tab_locator = page.locator(".el-tabs__item, [role='tab']")
            visible_tabs = [
                re.sub(r"\s+", " ", text).strip() for text in tab_locator.all_text_contents() if text and text.strip()
            ]
            role_result["visible_status_tabs"] = visible_tabs[:40]

            for status_tab in UNSHIPPED_STATUS_TABS:
                tab = page.locator(".el-tabs__item, [role='tab']").filter(has_text=status_tab)
                if tab.count() == 0 or not tab.first.is_visible():
                    role_result["status_tabs"].append({"tab": status_tab, "state": "not_visible"})
                    role_result["non_blocking_findings"].append(f"订单页未显示状态页签：{status_tab}")
                    continue

                record: dict[str, object] = {"tab": status_tab, "state": "not_submitted"}
                try:
                    order_page.wait_for_loading_complete(timeout=60_000)
                    with page.expect_response(
                        lambda response: (
                            urlsplit(response.url).netloc.lower() == api_host
                            and urlsplit(response.url).path.endswith("/sales/order/batchListNew")
                            and response.request.method == "POST"
                        ),
                        timeout=45_000,
                    ) as order_event:
                        tab.first.click(timeout=10_000)
                        page.wait_for_timeout(50)
                        record["loading_observed"] = bool(
                            page.locator(".el-loading-mask:visible, .el-loading-spinner:visible").count()
                        )
                    order_page.wait_for_loading_complete(timeout=60_000)
                    response = order_event.value
                    record["state"] = "queried"
                    record["api_summary"] = _safe_status_query_summary(response)
                    if response.status != 200 or record["api_summary"].get("business_code") not in (
                        200,
                        "200",
                    ):
                        role_result["non_blocking_findings"].append(f"{status_tab}页签查询返回非成功状态")
                except PlaywrightTimeoutError:
                    record["state"] = "response_timeout"
                    try:
                        order_page.wait_for_loading_complete(timeout=10_000)
                    except PlaywrightTimeoutError:
                        record["loading_stuck"] = True
                        role_result["blocking_findings"].append(
                            f"{status_tab}查询后 loading 未结束，停止该角色后续状态查询"
                        )
                    else:
                        role_result["non_blocking_findings"].append(f"{status_tab}页签点击后未捕获销售订单查询响应")
                except Exception as exc:
                    record["state"] = "ui_error"
                    record["error_type"] = type(exc).__name__
                    role_result["non_blocking_findings"].append(f"{status_tab}页签核对遇到UI异常：{type(exc).__name__}")
                role_result["status_tabs"].append(record)
                if record.get("loading_stuck"):
                    break
        except Exception as exc:
            role_result["blocking_findings"].append(f"状态页签核对异常：{type(exc).__name__}")
        finally:
            context.close()
        role_results.append(role_result)

    reports_dir = Path(runtime_dir("reports")) / "requirement_1004359_ui"
    reports_dir.mkdir(parents=True, exist_ok=True)
    report_path = reports_dir / (
        f"unshipped_status_mapping_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:8]}.json"
    )
    report = {
        "requirement_id": "1004359",
        "environment": config_manager.env,
        "source_statuses": list(UNSHIPPED_STATUS_TABS),
        "read_only": True,
        "roles": role_results,
        "limitations": [
            "每个状态页签仅读取销售订单列表当前页，不保存订单号、客户信息或凭证。",
            "此阶段确认页签与订单状态码映射及当前页付款日期分布；按付款日期的全量状态计数需后续使用同日期筛选继续核对。",
        ],
    }
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    console_summary = [
        {
            "role": item["role"],
            "login": item["login"],
            "page_access": item["page_access"],
            "visible_status_tabs": item["visible_status_tabs"],
            "status_tabs": item["status_tabs"],
            "blocking_findings": item["blocking_findings"],
            "non_blocking_findings": item["non_blocking_findings"],
        }
        for item in role_results
    ]
    print("1004359 unshipped status mapping: " + json.dumps(console_summary, ensure_ascii=False))
    print(f"1004359 status mapping report path: {report_path}")

    blockers = [f"{item['role']}: {finding}" for item in role_results for finding in item["blocking_findings"]]
    findings = [f"{item['role']}: {finding}" for item in role_results for finding in item["non_blocking_findings"]]
    assert len(role_results) == len(ROLE_PROFILES), "Some configured roles were not attempted"
    assert not blockers, "阻断项：" + "；".join(blockers)
    if findings:
        print("1004359 status mapping non-blocking findings: " + "；".join(findings))


@pytest.mark.ui
@pytest.mark.p1
@pytest.mark.requirement("1004359")
def test_order_search_filter_fields_for_status_reconciliation_1004359(browser: Browser, config_manager) -> None:
    """Read order-search field and request contracts needed for same-date reconciliation."""
    assert config_manager.env == "test", f"Expected TEST environment, got {config_manager.env}"
    order_url = f"{TEST_ORIGIN}/oms-ui/sales/order/saleOrder"
    config_manager.validate_endpoint(order_url, purpose="ui", allow_external=False)
    username = get_secret("ADMIN_USERNAME", environment="test")
    password = get_secret("ADMIN_PASSWORD", environment="test")
    assert username and password, "管理员 TEST 凭证未配置"

    context = browser.new_context()
    page = context.new_page()
    api_host = urlsplit(config_manager.api_base_url).netloc.lower()
    order_requests: list[dict[str, object]] = []

    def on_response(response) -> None:
        if (
            urlsplit(response.url).netloc.lower() != api_host
            or not urlsplit(response.url).path.endswith("/sales/order/batchListNew")
            or response.request.method != "POST"
        ):
            return
        try:
            payload = response.request.post_data_json
        except Exception:
            payload = None
        if not isinstance(payload, dict):
            order_requests.append({"http_status": response.status, "request_keys": []})
            return
        date_fields: dict[str, str] = {}
        status_fields: dict[str, str] = {}
        for key, value in payload.items():
            if re.search(r"date|time", str(key), re.IGNORECASE) and isinstance(value, (str, int, float)):
                date_fields[str(key)[:80]] = str(value)[:40]
            if re.search(r"status", str(key), re.IGNORECASE) and isinstance(value, (str, int, float)):
                status_fields[str(key)[:80]] = str(value)[:80]
        order_requests.append(
            {
                "http_status": response.status,
                "request_keys": sorted(str(key)[:80] for key in payload),
                "date_fields": date_fields,
                "status_fields": status_fields,
                "page_num": payload.get("pageNum"),
                "page_size": payload.get("pageSize"),
            }
        )

    page.on("response", on_response)
    try:
        if not LoginPage(page, config=config_manager).login(username, password):
            pytest.fail("管理员无法登录 TEST，无法检查销售订单筛选契约")
        page.goto(order_url, wait_until="domcontentloaded", timeout=60_000)
        order_page = SalesOrderPage(page)
        order_page.wait_for_order_page_ready(timeout=60_000)
        page.wait_for_timeout(250)
        page_contract = page.evaluate("""() => {
              const visible = node => {
                const style = getComputedStyle(node);
                return node.getClientRects().length > 0
                  && style.visibility !== 'hidden' && style.display !== 'none';
              };
              return {
                inputs: Array.from(document.querySelectorAll('input, select, textarea'))
                  .filter(visible)
                  .map(node => ({
                    tag: node.tagName.toLowerCase(),
                    type: node.getAttribute('type') || '',
                    name: node.getAttribute('name') || '',
                    placeholder: node.getAttribute('placeholder') || '',
                    aria_label: node.getAttribute('aria-label') || ''
                  })).slice(0, 100),
                form_items: Array.from(document.querySelectorAll('.el-form-item, .ant-form-item'))
                  .filter(visible)
                  .map(node => ({
                    label: (node.querySelector('.el-form-item__label, .ant-form-item-label')?.innerText || '').trim(),
                    controls: Array.from(node.querySelectorAll('input, select, textarea, button'))
                      .map(control => ({
                        tag: control.tagName.toLowerCase(),
                        type: control.getAttribute('type') || '',
                        name: control.getAttribute('name') || '',
                        placeholder: control.getAttribute('placeholder') || '',
                        aria_label: control.getAttribute('aria-label') || ''
                      })).slice(0, 10)
                  })).filter(item => item.label || item.controls.length).slice(0, 100),
                buttons: Array.from(document.querySelectorAll('button, [role="button"]'))
                  .filter(visible)
                  .map(node => (node.innerText || node.getAttribute('aria-label') || '').trim())
                  .filter(Boolean).slice(0, 60),
                tabs: Array.from(document.querySelectorAll('.el-tabs__item, [role="tab"]'))
                  .filter(visible)
                  .map(node => (node.innerText || '').trim()).filter(Boolean).slice(0, 40)
              };
            }""")
        search_button = page.get_by_role("button", name="搜索", exact=True)
        if search_button.count() != 1 or not search_button.is_enabled():
            pytest.fail("销售订单页搜索按钮缺失或不可用，无法读取订单查询参数")
        with page.expect_response(
            lambda response: (
                urlsplit(response.url).netloc.lower() == api_host
                and urlsplit(response.url).path.endswith("/sales/order/batchListNew")
                and response.request.method == "POST"
            ),
            timeout=45_000,
        ):
            search_button.click(timeout=10_000)
        order_page.wait_for_loading_complete(timeout=60_000)
        result = {
            "requirement_id": "1004359",
            "environment": config_manager.env,
            "role": "管理员",
            "page_access": "passed",
            "page_contract": page_contract,
            "order_api_request_summaries": order_requests[:20],
            "read_only": True,
            "limitations": [
                "仅记录输入控件名称、占位文本及查询参数字段，不读取控件中的个人数据或订单详情。",
                "此步骤仅提交一次订单列表默认查询，用于识别同日期状态对账所需的筛选条件。",
            ],
        }
    finally:
        context.close()

    reports_dir = Path(runtime_dir("reports")) / "requirement_1004359_ui"
    reports_dir.mkdir(parents=True, exist_ok=True)
    report_path = reports_dir / (
        f"order_filter_contract_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:8]}.json"
    )
    report_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print("1004359 order filter contract: " + json.dumps(result, ensure_ascii=False))
    print(f"1004359 order filter contract report path: {report_path}")


@pytest.mark.ui
@pytest.mark.p1
@pytest.mark.requirement("1004359")
def test_same_date_unshipped_source_reconciliation_1004359(browser: Browser, config_manager) -> None:
    """Compare date-filtered order-status totals with the report's unshipped count."""
    assert config_manager.env == "test", f"Expected TEST environment, got {config_manager.env}"
    order_url = f"{TEST_ORIGIN}/oms-ui/sales/order/saleOrder"
    order_api_url = f"{config_manager.api_base_url.rstrip('/')}/oms-admin/sales/order/batchListNew"
    config_manager.validate_endpoint(order_url, purpose="ui", allow_external=False)
    config_manager.validate_endpoint(order_api_url, purpose="api", allow_external=False)
    role_dates = {"ADMIN": "2026-10-08", "LEADER": "2026-10-08", "MEMBER": "2026-10-24"}
    source_status_tabs = UNSHIPPED_STATUS_TABS
    api_host = urlsplit(order_api_url).netloc.lower()
    role_results: list[dict[str, object]] = []

    for role_key, role_label in ROLE_PROFILES:
        payment_date = role_dates[role_key]
        role_result: dict[str, object] = {
            "role": role_label,
            "payment_date": payment_date,
            "login": "not_started",
            "status_queries": [],
            "report_query": {},
            "blocking_findings": [],
            "non_blocking_findings": [],
        }
        username = get_secret(f"{role_key}_USERNAME", environment="test")
        password = get_secret(f"{role_key}_PASSWORD", environment="test")
        if not username or not password:
            role_result["login"] = "blocked_missing_credentials"
            role_result["blocking_findings"].append("本地 TEST 凭证未配置")
            role_results.append(role_result)
            continue

        context = browser.new_context()
        page = context.new_page()
        try:
            login_ok = LoginPage(page, config=config_manager).login(username, password)
            role_result["login"] = "passed" if login_ok else "failed"
            if not login_ok:
                role_result["blocking_findings"].append("该角色无法登录 TEST")
                role_results.append(role_result)
                continue

            page.goto(order_url, wait_until="domcontentloaded", timeout=60_000)
            order_page = SalesOrderPage(page)
            order_page.wait_for_order_page_ready(timeout=60_000)
            order_search = page.get_by_role("button", name="搜索", exact=True)
            if order_search.count() != 1 or not order_search.is_enabled():
                role_result["blocking_findings"].append("销售订单页搜索按钮不可用")
                role_results.append(role_result)
                continue

            try:
                with page.expect_response(
                    lambda response: (
                        urlsplit(response.url).netloc.lower() == api_host
                        and urlsplit(response.url).path.endswith("/sales/order/batchListNew")
                        and response.request.method == "POST"
                    ),
                    timeout=60_000,
                ) as baseline_event:
                    order_search.click(timeout=10_000)
                order_page.wait_for_loading_complete(timeout=60_000)
            except PlaywrightTimeoutError:
                role_result["blocking_findings"].append("销售订单页默认查询未完成")
                role_results.append(role_result)
                continue

            baseline_response = baseline_event.value
            try:
                request_headers = baseline_response.request.all_headers()
            except Exception:
                request_headers = {}
            auth_headers = {
                key: value
                for key, value in request_headers.items()
                if re.search(r"authorization|(^|[-_])token($|[-_])", key, re.IGNORECASE)
            }
            role_result["auth_header_names"] = sorted(auth_headers)
            seen_filters: dict[str, tuple[str, dict[str, object]]] = {}
            source_totals_by_filter: dict[str, dict[str, object]] = {}

            for status_tab in source_status_tabs:
                record: dict[str, object] = {"tab": status_tab, "state": "not_submitted"}
                tab = page.locator(".el-tabs__item, [role='tab']").filter(has_text=status_tab)
                if tab.count() == 0 or not tab.first.is_visible():
                    record["state"] = "not_visible"
                    role_result["non_blocking_findings"].append(f"订单页未显示状态页签：{status_tab}")
                    role_result["status_queries"].append(record)
                    continue

                try:
                    order_page.wait_for_loading_complete(timeout=60_000)
                    with page.expect_response(
                        lambda response: (
                            urlsplit(response.url).netloc.lower() == api_host
                            and urlsplit(response.url).path.endswith("/sales/order/batchListNew")
                            and response.request.method == "POST"
                        ),
                        timeout=60_000,
                    ) as tab_event:
                        tab.first.click(timeout=10_000)
                        page.wait_for_timeout(50)
                        record["loading_observed"] = bool(
                            page.locator(".el-loading-mask:visible, .el-loading-spinner:visible").count()
                        )
                    order_page.wait_for_loading_complete(timeout=60_000)
                except PlaywrightTimeoutError:
                    record["state"] = "response_timeout"
                    role_result["non_blocking_findings"].append(f"{status_tab}页签查询未捕获响应")
                    try:
                        order_page.wait_for_loading_complete(timeout=10_000)
                    except PlaywrightTimeoutError:
                        record["loading_stuck"] = True
                        role_result["blocking_findings"].append(f"{status_tab}页签查询 loading 未结束")
                    role_result["status_queries"].append(record)
                    if record.get("loading_stuck"):
                        break
                    continue

                tab_response = tab_event.value
                try:
                    tab_payload = tab_response.request.post_data_json
                except Exception:
                    tab_payload = None
                record["tab_response"] = _safe_status_query_summary(tab_response)
                if not isinstance(tab_payload, dict):
                    record["state"] = "request_payload_unavailable"
                    role_result["non_blocking_findings"].append(f"{status_tab}页签筛选参数不可用")
                    role_result["status_queries"].append(record)
                    continue

                order_payload = dict(tab_payload)
                order_payload.update(
                    {
                        "pageNum": 1,
                        "pageSize": 1,
                        "payTimeBegin": f"{payment_date} 00:00:00",
                        "payTimeEnd": f"{payment_date} 23:59:59",
                    }
                )
                request_status_filters: dict[str, object] = {}
                for key, value in tab_payload.items():
                    if not re.search(r"status", str(key), re.IGNORECASE):
                        continue
                    if isinstance(value, (str, int, float, bool)):
                        request_status_filters[str(key)[:80]] = str(value)[:80]
                    elif isinstance(value, list):
                        request_status_filters[str(key)[:80]] = [str(part)[:80] for part in value[:20]]
                canonical_filters = {
                    key: value
                    for key, value in order_payload.items()
                    if key not in {"pageNum", "pageSize", "orderByColumn", "isAsc"}
                }
                fingerprint = hashlib.sha256(
                    json.dumps(canonical_filters, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
                ).hexdigest()
                record["request_status_filters"] = request_status_filters
                record["request_date_fields"] = {
                    "payTimeBegin": order_payload["payTimeBegin"],
                    "payTimeEnd": order_payload["payTimeEnd"],
                }
                if fingerprint in seen_filters:
                    source_tab, previous_summary = seen_filters[fingerprint]
                    record["state"] = "duplicate_filter_reused"
                    record["same_filter_as_tab"] = source_tab
                    record["date_query"] = previous_summary
                    role_result["status_queries"].append(record)
                    continue

                try:
                    api_response = context.request.post(
                        order_api_url,
                        data=order_payload,
                        headers=auth_headers,
                        timeout=60_000,
                    )
                    summary = _safe_status_date_total(api_response, payment_date)
                    record["date_query"] = summary
                    expected_codes: set[str] = set()
                    for value in request_status_filters.values():
                        if isinstance(value, list):
                            expected_codes.update(str(part) for part in value if str(part))
                        elif str(value):
                            expected_codes.add(str(value))
                    returned_codes = set(summary.get("returned_status_counts", {}))
                    if (
                        summary.get("http_status") == 200
                        and summary.get("business_code") in (200, "200")
                        and isinstance(summary.get("total_orders"), int)
                        and summary.get("date_filter_confirmed_by_rows")
                        and (not returned_codes or not expected_codes or returned_codes <= expected_codes)
                    ):
                        record["state"] = "date_filtered"
                        source_totals_by_filter[fingerprint] = {
                            "tab": status_tab,
                            "total_orders": summary["total_orders"],
                        }
                        seen_filters[fingerprint] = (status_tab, summary)
                    else:
                        record["state"] = "date_filter_unconfirmed"
                        role_result["non_blocking_findings"].append(
                            f"{status_tab}页签同日期订单 API 结果未能确认筛选口径"
                        )
                except Exception as exc:
                    record["state"] = "api_error"
                    record["error_type"] = type(exc).__name__
                    role_result["non_blocking_findings"].append(
                        f"{status_tab}页签同日期 API 查询失败：{type(exc).__name__}"
                    )
                role_result["status_queries"].append(record)

            page.goto(REPORT_URL, wait_until="domcontentloaded", timeout=60_000)
            start_input = page.get_by_placeholder("付款开始日期", exact=True)
            end_input = page.get_by_placeholder("付款结束日期", exact=True)
            start_input.wait_for(state="visible", timeout=60_000)
            end_input.wait_for(state="visible", timeout=60_000)
            _wait_for_report_idle(page)
            search_button = page.get_by_role("button", name=re.compile(r"^(查询|搜索)$"))
            if start_input.count() != 1 or end_input.count() != 1 or search_button.count() != 1:
                role_result["blocking_findings"].append("报表日期筛选项或查询按钮缺失")
                role_results.append(role_result)
                continue

            start_input.fill(payment_date)
            start_input.press("Tab")
            end_input.fill(payment_date)
            end_input.press("Tab")
            try:
                with page.expect_response(
                    lambda response: (
                        urlsplit(response.url).path.endswith("/sales/order/report/queryOrderNumReport")
                        and response.request.method == "POST"
                    ),
                    timeout=45_000,
                ) as report_event:
                    search_button.click(timeout=10_000)
                    page.wait_for_timeout(50)
                    role_result["report_query"]["loading_observed"] = bool(
                        page.locator(".el-loading-mask:visible, .el-loading-spinner:visible").count()
                    )
                report_response = report_event.value
                _wait_for_report_idle(page)
                ui_summary = _capture_ui_summary(page)
                response_summary = _safe_response_shape(report_response)
                rows = ui_summary.get("table_count_values", [])
                report_unshipped: int | None = None
                report_total_no_void_refund: int | None = None
                if rows:
                    values = {item.get("field"): item.get("value") for item in rows[0]}
                    for field, key in (
                        ("未发货数", "report_unshipped"),
                        ("总订单数不含作废和退款", "report_total_no_void_refund"),
                    ):
                        normalized = str(values.get(field) or "").replace(",", "").strip()
                        parsed = int(normalized) if normalized.isdigit() else None
                        role_result["report_query"][key] = parsed
                        if key == "report_unshipped":
                            report_unshipped = parsed
                        else:
                            report_total_no_void_refund = parsed
                role_result["report_query"].update(
                    {
                        "http_status": report_response.status,
                        "business_code": response_summary.get("code"),
                        "response_rows": response_summary.get("data_rows"),
                        "ui_rows": len(rows),
                        "request": _safe_request_metadata(report_response.request),
                        "rendered_payment_dates": ui_summary.get("table_payment_dates", []),
                        "formula_check": _check_count_formula(ui_summary),
                    }
                )
                all_tabs_counted = len(role_result["status_queries"]) == len(source_status_tabs) and all(
                    item.get("state") in {"date_filtered", "duplicate_filter_reused"}
                    for item in role_result["status_queries"]
                )
                report_date_confirmed = ui_summary.get("table_payment_dates") == [payment_date]
                if all_tabs_counted and report_date_confirmed and report_unshipped is not None:
                    expected_unshipped = sum(int(item["total_orders"]) for item in source_totals_by_filter.values())
                    role_result["reconciliation"] = {
                        "source_tabs": [
                            {
                                "tab": item["tab"],
                                "total_orders": item.get("date_query", {}).get("total_orders"),
                                "deduplicated_to": item.get("same_filter_as_tab"),
                            }
                            for item in role_result["status_queries"]
                        ],
                        "unique_source_filter_count": len(source_totals_by_filter),
                        "source_sum": expected_unshipped,
                        "report_unshipped": report_unshipped,
                        "difference": report_unshipped - expected_unshipped,
                        "report_total_no_void_refund": report_total_no_void_refund,
                        "status": "matched" if report_unshipped == expected_unshipped else "mismatch",
                    }
                    if report_unshipped != expected_unshipped:
                        role_result["non_blocking_findings"].append(
                            f"{payment_date} 报表未发货数与六个来源页签去重后的订单数之和不一致"
                        )
                else:
                    role_result["reconciliation"] = {
                        "status": "incomplete_source_or_report_data",
                        "report_date_confirmed": report_date_confirmed,
                        "all_source_tabs_counted": all_tabs_counted,
                    }
                    role_result["non_blocking_findings"].append(
                        f"{payment_date} 状态源数据或报表数据不足，无法完成同日求和"
                    )
            except PlaywrightTimeoutError:
                role_result["report_query"]["state"] = "response_timeout"
                role_result["non_blocking_findings"].append("同日报表查询未捕获响应")
                try:
                    _wait_for_report_idle(page, timeout_ms=10_000)
                except PlaywrightTimeoutError:
                    role_result["blocking_findings"].append("同日报表查询 loading 未结束")
        except Exception as exc:
            role_result["blocking_findings"].append(f"同日对账异常：{type(exc).__name__}")
        finally:
            context.close()
        role_results.append(role_result)

    reports_dir = Path(runtime_dir("reports")) / "requirement_1004359_ui"
    reports_dir.mkdir(parents=True, exist_ok=True)
    report_path = reports_dir / (
        f"unshipped_same_date_reconciliation_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:8]}.json"
    )
    report = {
        "requirement_id": "1004359",
        "environment": config_manager.env,
        "source_status_tabs": list(source_status_tabs),
        "read_only": True,
        "roles": role_results,
        "limitations": [
            "同日订单 API 查询复用每个状态页签自身的筛选参数，仅附加付款日期；报告不保留订单号、客户信息或认证头内容。",
            "筛选参数完全相同的状态页签只查询和计数一次，避免重复统计。",
            "同日对账仅抽取各角色已有订单的代表日期，不替代完整日期区间的所有订单逐页盘点。",
        ],
    }
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    console_summary = [
        {
            "role": item["role"],
            "payment_date": item["payment_date"],
            "status_queries": item["status_queries"],
            "report_query": item["report_query"],
            "reconciliation": item.get("reconciliation"),
            "blocking_findings": item["blocking_findings"],
            "non_blocking_findings": item["non_blocking_findings"],
        }
        for item in role_results
    ]
    print("1004359 same-date reconciliation: " + json.dumps(console_summary, ensure_ascii=False))
    print(f"1004359 same-date reconciliation report path: {report_path}")

    blockers = [f"{item['role']}: {finding}" for item in role_results for finding in item["blocking_findings"]]
    findings = [f"{item['role']}: {finding}" for item in role_results for finding in item["non_blocking_findings"]]
    assert len(role_results) == len(ROLE_PROFILES), "Some configured roles were not attempted"
    assert not blockers, "阻断项：" + "；".join(blockers)
    if findings:
        print("1004359 same-date reconciliation non-blocking findings: " + "；".join(findings))


@pytest.mark.ui
@pytest.mark.p1
@pytest.mark.requirement("1004359")
def test_30day_unshipped_source_reconciliation_1004359(browser: Browser, config_manager) -> None:
    """Compare a 30-day report sum with the six distinct unshipped order statuses."""
    assert config_manager.env == "test", f"Expected TEST environment, got {config_manager.env}"
    order_url = f"{TEST_ORIGIN}/oms-ui/sales/order/saleOrder"
    order_api_url = f"{config_manager.api_base_url.rstrip('/')}/oms-admin/sales/order/batchListNew"
    config_manager.validate_endpoint(order_url, purpose="ui", allow_external=False)
    config_manager.validate_endpoint(order_api_url, purpose="api", allow_external=False)
    config_manager.validate_endpoint(REPORT_URL, purpose="ui", allow_external=False)

    end_date = datetime.now().date()
    start_date = end_date - timedelta(days=29)
    start_text = start_date.isoformat()
    end_text = end_date.isoformat()
    api_host = urlsplit(order_api_url).netloc.lower()
    result: dict[str, object] = {
        "requirement_id": "1004359",
        "environment": config_manager.env,
        "role": "管理员",
        "date_range": {"start": start_text, "end": end_text, "calendar_days": 30},
        "login": "not_started",
        "status_queries": [],
        "report_query": {},
        "blocking_findings": [],
        "non_blocking_findings": [],
        "read_only": True,
    }
    username = get_secret("ADMIN_USERNAME", environment="test")
    password = get_secret("ADMIN_PASSWORD", environment="test")
    if not username or not password:
        result["login"] = "blocked_missing_credentials"
        result["blocking_findings"].append("本地 TEST 管理员凭证未配置")
    else:
        context = browser.new_context()
        page = context.new_page()
        try:
            login_ok = LoginPage(page, config=config_manager).login(username, password)
            result["login"] = "passed" if login_ok else "failed"
            if not login_ok:
                result["blocking_findings"].append("管理员无法登录 TEST")
            else:
                page.goto(order_url, wait_until="domcontentloaded", timeout=60_000)
                order_page = SalesOrderPage(page)
                order_page.wait_for_order_page_ready(timeout=60_000)
                search_button = page.get_by_role("button", name="搜索", exact=True)
                if search_button.count() != 1 or not search_button.is_enabled():
                    result["blocking_findings"].append("销售订单页默认查询按钮不可用")
                else:
                    try:
                        with page.expect_response(
                            lambda response: (
                                urlsplit(response.url).netloc.lower() == api_host
                                and urlsplit(response.url).path.endswith("/sales/order/batchListNew")
                                and response.request.method == "POST"
                            ),
                            timeout=60_000,
                        ) as baseline_event:
                            search_button.click(timeout=10_000)
                        order_page.wait_for_loading_complete(timeout=60_000)
                    except PlaywrightTimeoutError:
                        result["blocking_findings"].append("销售订单页默认查询未完成")
                    else:
                        try:
                            request_headers = baseline_event.value.request.all_headers()
                        except Exception:
                            request_headers = {}
                        auth_headers = {
                            key: value
                            for key, value in request_headers.items()
                            if re.search(r"authorization|(^|[-_])token($|[-_])", key, re.IGNORECASE)
                        }
                        result["auth_header_names"] = sorted(auth_headers)
                        seen_filters: dict[str, tuple[str, dict[str, object]]] = {}
                        source_totals: dict[str, dict[str, object]] = {}

                        for status_tab in UNSHIPPED_STATUS_TABS:
                            record: dict[str, object] = {"tab": status_tab, "state": "not_submitted"}
                            tab = page.locator(".el-tabs__item, [role='tab']").filter(has_text=status_tab)
                            if tab.count() == 0 or not tab.first.is_visible():
                                record["state"] = "not_visible"
                                result["non_blocking_findings"].append(f"订单页未显示状态页签：{status_tab}")
                                result["status_queries"].append(record)
                                continue

                            try:
                                order_page.wait_for_loading_complete(timeout=60_000)
                                with page.expect_response(
                                    lambda response: (
                                        urlsplit(response.url).netloc.lower() == api_host
                                        and urlsplit(response.url).path.endswith("/sales/order/batchListNew")
                                        and response.request.method == "POST"
                                    ),
                                    timeout=60_000,
                                ) as tab_event:
                                    tab.first.click(timeout=10_000)
                                    page.wait_for_timeout(50)
                                    record["loading_observed"] = bool(
                                        page.locator(".el-loading-mask:visible, .el-loading-spinner:visible").count()
                                    )
                                order_page.wait_for_loading_complete(timeout=60_000)
                            except PlaywrightTimeoutError:
                                record["state"] = "response_timeout"
                                result["non_blocking_findings"].append(f"{status_tab}页签查询未捕获响应")
                                try:
                                    order_page.wait_for_loading_complete(timeout=10_000)
                                except PlaywrightTimeoutError:
                                    record["loading_stuck"] = True
                                    result["blocking_findings"].append(f"{status_tab}页签查询 loading 未结束")
                                result["status_queries"].append(record)
                                if record.get("loading_stuck"):
                                    break
                                continue

                            tab_response = tab_event.value
                            record["tab_response"] = _safe_status_query_summary(tab_response)
                            try:
                                tab_payload = tab_response.request.post_data_json
                            except Exception:
                                tab_payload = None
                            if not isinstance(tab_payload, dict):
                                record["state"] = "request_payload_unavailable"
                                result["non_blocking_findings"].append(f"{status_tab}页签筛选参数不可用")
                                result["status_queries"].append(record)
                                continue

                            range_payload = dict(tab_payload)
                            range_payload.update(
                                {
                                    "pageNum": 1,
                                    "pageSize": 1,
                                    "payTimeBegin": f"{start_text} 00:00:00",
                                    "payTimeEnd": f"{end_text} 23:59:59",
                                }
                            )
                            status_filters: dict[str, object] = {}
                            for key, value in tab_payload.items():
                                if not re.search(r"status", str(key), re.IGNORECASE):
                                    continue
                                if isinstance(value, (str, int, float, bool)):
                                    status_filters[str(key)[:80]] = str(value)[:80]
                                elif isinstance(value, list):
                                    status_filters[str(key)[:80]] = [str(part)[:80] for part in value[:20]]
                            record["request_status_filters"] = status_filters
                            record["request_date_fields"] = {
                                "payTimeBegin": range_payload["payTimeBegin"],
                                "payTimeEnd": range_payload["payTimeEnd"],
                            }
                            expected_codes: set[str] = set()
                            for value in status_filters.values():
                                if isinstance(value, list):
                                    expected_codes.update(str(part) for part in value if str(part))
                                elif str(value):
                                    expected_codes.add(str(value))
                            canonical_filters = {
                                key: value
                                for key, value in range_payload.items()
                                if key not in {"pageNum", "pageSize", "orderByColumn", "isAsc"}
                            }
                            fingerprint = hashlib.sha256(
                                json.dumps(
                                    canonical_filters,
                                    ensure_ascii=False,
                                    sort_keys=True,
                                    default=str,
                                ).encode("utf-8")
                            ).hexdigest()
                            if fingerprint in seen_filters:
                                source_tab, summary = seen_filters[fingerprint]
                                record["state"] = "duplicate_filter_reused"
                                record["same_filter_as_tab"] = source_tab
                                record["range_query"] = summary
                                result["status_queries"].append(record)
                                continue
                            if not expected_codes:
                                record["state"] = "status_filter_unconfirmed"
                                result["non_blocking_findings"].append(f"{status_tab}请求未包含可确认的状态筛选")
                                result["status_queries"].append(record)
                                continue

                            try:
                                range_response = context.request.post(
                                    order_api_url,
                                    data=range_payload,
                                    headers=auth_headers,
                                    timeout=60_000,
                                )
                                summary = _safe_status_range_total(range_response, start_text, end_text)
                                record["range_query"] = summary
                                returned_codes = set(summary.get("returned_status_counts", {}))
                                if (
                                    summary.get("http_status") == 200
                                    and summary.get("business_code") in (200, "200")
                                    and isinstance(summary.get("total_orders"), int)
                                    and summary.get("date_filter_confirmed_by_rows")
                                    and returned_codes <= expected_codes
                                ):
                                    record["state"] = "range_filtered"
                                    source_totals[fingerprint] = {
                                        "tab": status_tab,
                                        "total_orders": summary["total_orders"],
                                    }
                                    seen_filters[fingerprint] = (status_tab, summary)
                                else:
                                    record["state"] = "range_filter_unconfirmed"
                                    result["non_blocking_findings"].append(
                                        f"{status_tab}页签区间订单 API 结果未能确认筛选口径"
                                    )
                            except Exception as exc:
                                record["state"] = "api_error"
                                record["error_type"] = type(exc).__name__
                                result["non_blocking_findings"].append(
                                    f"{status_tab}页签区间 API 查询失败：{type(exc).__name__}"
                                )
                            result["status_queries"].append(record)

                        page.goto(REPORT_URL, wait_until="domcontentloaded", timeout=60_000)
                        start_input = page.get_by_placeholder("付款开始日期", exact=True)
                        end_input = page.get_by_placeholder("付款结束日期", exact=True)
                        start_input.wait_for(state="visible", timeout=60_000)
                        end_input.wait_for(state="visible", timeout=60_000)
                        _wait_for_report_idle(page)
                        report_button = page.get_by_role("button", name=re.compile(r"^(查询|搜索)$"))
                        if start_input.count() != 1 or end_input.count() != 1 or report_button.count() != 1:
                            result["blocking_findings"].append("报表日期筛选项或查询按钮缺失")
                        else:
                            start_input.fill(start_text)
                            start_input.press("Tab")
                            end_input.fill(end_text)
                            end_input.press("Tab")
                            try:
                                with page.expect_response(
                                    lambda response: (
                                        urlsplit(response.url).path.endswith("/sales/order/report/queryOrderNumReport")
                                        and response.request.method == "POST"
                                    ),
                                    timeout=45_000,
                                ) as report_event:
                                    report_button.click(timeout=10_000)
                                    page.wait_for_timeout(50)
                                    result["report_query"]["loading_observed"] = bool(
                                        page.locator(".el-loading-mask:visible, .el-loading-spinner:visible").count()
                                    )
                                _wait_for_report_idle(page)
                                report_response = report_event.value
                                ui_summary = _capture_ui_summary(page)
                                response_summary = _safe_response_shape(report_response)
                                report_rows = ui_summary.get("table_count_values", [])
                                payment_dates = ui_summary.get("table_payment_dates", [])
                                date_days = [str(value)[:10] for value in payment_dates]
                                report_date_check = bool(
                                    len(date_days) == len(report_rows)
                                    and all(start_text <= day <= end_text for day in date_days)
                                )
                                counts: list[int | None] = []
                                for row in report_rows:
                                    values = {item.get("field"): item.get("value") for item in row}
                                    normalized = str(values.get("未发货数") or "").replace(",", "").strip()
                                    counts.append(int(normalized) if normalized.isdigit() else None)
                                report_unshipped_sum = (
                                    sum(value for value in counts if value is not None)
                                    if counts and all(value is not None for value in counts)
                                    else None
                                )
                                result["report_query"].update(
                                    {
                                        "http_status": report_response.status,
                                        "response": response_summary,
                                        "request": _safe_request_metadata(report_response.request),
                                        "ui_rows": len(report_rows),
                                        "rendered_payment_dates": payment_dates,
                                        "rendered_unique_days": len(set(date_days)),
                                        "rendered_dates_within_range": report_date_check,
                                        "unshipped_values_present_for_all_rows": bool(
                                            counts and all(value is not None for value in counts)
                                        ),
                                        "report_unshipped_sum": report_unshipped_sum,
                                        "formula_check": _check_count_formula(ui_summary),
                                    }
                                )
                                all_sources_counted = len(result["status_queries"]) == len(
                                    UNSHIPPED_STATUS_TABS
                                ) and all(
                                    item.get("state") in {"range_filtered", "duplicate_filter_reused"}
                                    for item in result["status_queries"]
                                )
                                report_code = response_summary.get("code")
                                if (
                                    all_sources_counted
                                    and report_response.status == 200
                                    and report_code in (200, "200")
                                    and report_date_check
                                    and report_unshipped_sum is not None
                                ):
                                    source_sum = sum(int(item["total_orders"]) for item in source_totals.values())
                                    result["reconciliation"] = {
                                        "unique_source_filter_count": len(source_totals),
                                        "source_status_totals": [
                                            {"tab": item["tab"], "total_orders": item["total_orders"]}
                                            for item in source_totals.values()
                                        ],
                                        "source_sum": source_sum,
                                        "report_unshipped_sum": report_unshipped_sum,
                                        "difference": report_unshipped_sum - source_sum,
                                        "report_visible_days": len(set(date_days)),
                                        "status": "matched" if report_unshipped_sum == source_sum else "mismatch",
                                    }
                                    if report_unshipped_sum != source_sum:
                                        result["non_blocking_findings"].append(
                                            "30 天报表未发货数合计与六个来源状态区间订单数之和不一致"
                                        )
                                else:
                                    result["reconciliation"] = {
                                        "status": "incomplete_source_or_report_data",
                                        "all_source_tabs_counted": all_sources_counted,
                                        "report_dates_confirmed": report_date_check,
                                        "report_counts_complete": report_unshipped_sum is not None,
                                    }
                                    result["non_blocking_findings"].append(
                                        "30 天状态源数据或报表数据不足，无法完成区间求和"
                                    )
                            except PlaywrightTimeoutError:
                                result["report_query"]["state"] = "response_timeout"
                                result["non_blocking_findings"].append("30 天报表查询未捕获响应")
                                try:
                                    _wait_for_report_idle(page, timeout_ms=10_000)
                                except PlaywrightTimeoutError:
                                    result["blocking_findings"].append("30 天报表查询 loading 未结束")
        except Exception as exc:
            result["blocking_findings"].append(f"30 天对账异常：{type(exc).__name__}")
        finally:
            context.close()

    reports_dir = Path(runtime_dir("reports")) / "requirement_1004359_ui"
    reports_dir.mkdir(parents=True, exist_ok=True)
    report_path = reports_dir / (
        f"unshipped_30day_reconciliation_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:8]}.json"
    )
    result["limitations"] = [
        "每个状态只请求一次带日期范围的订单 API 汇总；pageSize=1 只用于确认返回样本日期，订单总数取服务端 total。",
        "报表仅查询一次，汇总当前页面内返回的 30 天日期行；不保存订单号、客户信息或认证头内容。",
        "区间不完整或接口无法确认筛选时记为验证不完整，不按数据不足认定缺陷。",
    ]
    report_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print("1004359 30-day reconciliation: " + json.dumps(result, ensure_ascii=False))
    print(f"1004359 30-day reconciliation report path: {report_path}")
    blockers = result["blocking_findings"]
    findings = result["non_blocking_findings"]
    assert not blockers, "阻断项：" + "；".join(blockers)
    if findings:
        print("1004359 30-day reconciliation non-blocking findings: " + "；".join(findings))


@pytest.mark.ui
@pytest.mark.p1
@pytest.mark.requirement("1004359")
def test_pending_order_range_boundary_1004359(browser: Browser, config_manager) -> None:
    """Check first and last order-list pages for the largest 30-day source status."""
    assert config_manager.env == "test", f"Expected TEST environment, got {config_manager.env}"
    order_url = f"{TEST_ORIGIN}/oms-ui/sales/order/saleOrder"
    order_api_url = f"{config_manager.api_base_url.rstrip('/')}/oms-admin/sales/order/batchListNew"
    config_manager.validate_endpoint(order_url, purpose="ui", allow_external=False)
    config_manager.validate_endpoint(order_api_url, purpose="api", allow_external=False)

    end_date = datetime.now().date()
    start_date = end_date - timedelta(days=29)
    start_text = start_date.isoformat()
    end_text = end_date.isoformat()
    api_host = urlsplit(order_api_url).netloc.lower()
    page_size = 500
    result: dict[str, object] = {
        "requirement_id": "1004359",
        "environment": config_manager.env,
        "role": "管理员",
        "status_tab": "待处理",
        "expected_order_status": "0",
        "date_range": {"start": start_text, "end": end_text, "calendar_days": 30},
        "source_pages": [],
        "blocking_findings": [],
        "non_blocking_findings": [],
        "read_only": True,
    }
    username = get_secret("ADMIN_USERNAME", environment="test")
    password = get_secret("ADMIN_PASSWORD", environment="test")
    if not username or not password:
        result["blocking_findings"].append("本地 TEST 管理员凭证未配置")
    else:
        context = browser.new_context()
        page = context.new_page()
        try:
            if not LoginPage(page, config=config_manager).login(username, password):
                result["blocking_findings"].append("管理员无法登录 TEST")
            else:
                page.goto(order_url, wait_until="domcontentloaded", timeout=60_000)
                order_page = SalesOrderPage(page)
                order_page.wait_for_order_page_ready(timeout=60_000)
                tab = page.locator(".el-tabs__item, [role='tab']").filter(has_text="待处理")
                if tab.count() == 0 or not tab.first.is_visible():
                    result["blocking_findings"].append("订单页未显示待处理状态页签")
                else:
                    try:
                        order_page.wait_for_loading_complete(timeout=60_000)
                        with page.expect_response(
                            lambda response: (
                                urlsplit(response.url).netloc.lower() == api_host
                                and urlsplit(response.url).path.endswith("/sales/order/batchListNew")
                                and response.request.method == "POST"
                            ),
                            timeout=60_000,
                        ) as tab_event:
                            tab.first.click(timeout=10_000)
                            page.wait_for_timeout(50)
                            result["loading_observed"] = bool(
                                page.locator(".el-loading-mask:visible, .el-loading-spinner:visible").count()
                            )
                        order_page.wait_for_loading_complete(timeout=60_000)
                    except PlaywrightTimeoutError:
                        result["blocking_findings"].append("待处理页签查询未完成")
                    else:
                        tab_response = tab_event.value
                        try:
                            source_payload = tab_response.request.post_data_json
                            request_headers = tab_response.request.all_headers()
                        except Exception:
                            source_payload = None
                            request_headers = {}
                        auth_headers = {
                            key: value
                            for key, value in request_headers.items()
                            if re.search(r"authorization|(^|[-_])token($|[-_])", key, re.IGNORECASE)
                        }
                        result["auth_header_names"] = sorted(auth_headers)
                        result["tab_response"] = {
                            "http_status": tab_response.status,
                            "request_status_filters": _safe_status_query_summary(tab_response).get(
                                "request_status_filters", {}
                            ),
                        }
                        if not isinstance(source_payload, dict):
                            result["non_blocking_findings"].append("待处理页签请求参数不可用")
                        else:
                            request_payload = dict(source_payload)
                            request_payload.update(
                                {
                                    "pageNum": 1,
                                    "pageSize": page_size,
                                    "payTimeBegin": f"{start_text} 00:00:00",
                                    "payTimeEnd": f"{end_text} 23:59:59",
                                }
                            )
                            first_summary: dict[str, object] | None = None
                            last_summary: dict[str, object] | None = None
                            try:
                                first_response = context.request.post(
                                    order_api_url,
                                    data=request_payload,
                                    headers=auth_headers,
                                    timeout=90_000,
                                )
                                first_summary = _safe_status_range_total(first_response, start_text, end_text)
                                result["source_pages"].append({"page_num": 1, "page_size": page_size, **first_summary})
                                total = first_summary.get("total_orders")
                                if isinstance(total, int) and total > page_size:
                                    last_page = (total + page_size - 1) // page_size
                                    last_payload = {**request_payload, "pageNum": last_page}
                                    last_response = context.request.post(
                                        order_api_url,
                                        data=last_payload,
                                        headers=auth_headers,
                                        timeout=90_000,
                                    )
                                    last_summary = _safe_status_range_total(last_response, start_text, end_text)
                                    result["source_pages"].append(
                                        {
                                            "page_num": last_page,
                                            "page_size": page_size,
                                            **last_summary,
                                        }
                                    )
                                else:
                                    last_summary = first_summary
                                    result["last_page_reused_first_page"] = True
                            except Exception as exc:
                                result["non_blocking_findings"].append(
                                    f"待处理日期边界 API 查询失败：{type(exc).__name__}"
                                )

                            summaries = [item for item in (first_summary, last_summary) if item is not None]
                            expected_codes = {"0"}
                            boundary_confirmed = bool(
                                len(summaries) == 2
                                and all(
                                    summary.get("http_status") == 200
                                    and summary.get("business_code") in (200, "200")
                                    and isinstance(summary.get("total_orders"), int)
                                    and summary.get("date_filter_confirmed_by_rows")
                                    and (
                                        summary.get("rows_on_page") == 0
                                        or set(summary.get("returned_status_counts", {})) == expected_codes
                                    )
                                    for summary in summaries
                                )
                            )
                            if (
                                first_summary
                                and last_summary
                                and first_summary.get("total_orders") != last_summary.get("total_orders")
                            ):
                                boundary_confirmed = False
                                result["non_blocking_findings"].append("待处理第一页与末页的服务端 total 不一致")
                            result["range_boundary_confirmed"] = boundary_confirmed
                            if not boundary_confirmed:
                                result["non_blocking_findings"].append(
                                    "待处理 30 天查询的首末页未能共同确认付款日期范围"
                                )
        except Exception as exc:
            result["blocking_findings"].append(f"待处理日期边界核验异常：{type(exc).__name__}")
        finally:
            context.close()

    reports_dir = Path(runtime_dir("reports")) / "requirement_1004359_ui"
    reports_dir.mkdir(parents=True, exist_ok=True)
    report_path = reports_dir / (
        f"pending_range_boundary_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:8]}.json"
    )
    result["limitations"] = [
        "只检查管理员待处理状态区间查询的第一页和最后一页，不逐条读取所有订单详情。",
        "每条记录只保留状态码和付款日期计数，不保存订单号、客户信息或认证头内容。",
        "本核验不再次提交订单状态报表查询。",
    ]
    report_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print("1004359 pending date-boundary reconciliation: " + json.dumps(result, ensure_ascii=False))
    print(f"1004359 pending date-boundary report path: {report_path}")
    blockers = result["blocking_findings"]
    findings = result["non_blocking_findings"]
    assert not blockers, "阻断项：" + "；".join(blockers)
    if findings:
        print("1004359 pending date-boundary non-blocking findings: " + "；".join(findings))
