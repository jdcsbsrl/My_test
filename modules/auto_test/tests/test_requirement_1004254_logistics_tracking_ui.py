"""TEST-environment UI checks for logistics tracking requirement 1004254."""

from __future__ import annotations

import csv
import json
import re
import time
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit
from uuid import uuid4

import pytest
from openpyxl import load_workbook
from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError

from modules.auto_test.core.secret_provider import get_secret
from modules.auto_test.pages.login_page import LoginPage
from modules.trae_test.utils.runtime_paths import runtime_dir


@pytest.fixture
def test_admin_page(browser, config_manager):
    """Create an isolated TEST administrator session through the project login page."""
    assert config_manager.env == "test", f"Expected TEST environment, got {config_manager.env}"
    config_manager.validate_endpoint(config_manager.base_url, purpose="ui", allow_external=False)
    config_manager.validate_endpoint(config_manager.api_base_url, purpose="api", allow_external=False)
    username = get_secret("ADMIN_USERNAME", environment="test")
    password = get_secret("ADMIN_PASSWORD", environment="test")
    assert username and password, "TEST administrator credentials are not configured"

    context = browser.new_context()
    page: Page = context.new_page()
    try:
        login_success = LoginPage(page, config=config_manager).login(username, password)
        assert login_success, "TEST administrator login failed"
        yield page
    finally:
        context.close()


def _open_tracking_route(page: Page) -> dict[str, str]:
    """Open the route registered by the TEST app for Logistics Tracking."""
    routes = page.evaluate("""() => {
          const router = document.querySelector('#app')?.__vue_app__?.config?.globalProperties?.$router;
          if (!router) return [];
          return router.getRoutes().map(route => ({
            path: route.path,
            name: typeof route.name === 'string' ? route.name : '',
            title: String(route.meta?.title || route.meta?.label || route.meta?.menuName || '')
          })).filter(route => /物流跟踪|logistics.*tracking|tracking.*logistics/i.test(
            `${route.title} ${route.name} ${route.path}`
          ));
        }""")
    route = next((item for item in routes if item["title"] == "物流跟踪"), None)
    if route is None:
        route = next((item for item in routes if "logistic" in item["path"].lower()), None)
    assert route, "No TEST runtime route matched Logistics Tracking"
    page.evaluate(
        """async path => {
          const router = document.querySelector('#app')?.__vue_app__?.config?.globalProperties?.$router;
          if (!router) throw new Error('Vue Router is unavailable');
          await router.push(path);
          await router.isReady();
        }""",
        route["path"],
    )
    page.get_by_placeholder("物流单号").wait_for(state="visible", timeout=30_000)
    return route


def _safe_response_metadata(response) -> dict[str, object]:
    """Extract response status and non-sensitive count/success fields only."""
    metadata: dict[str, object] = {"status": response.status}
    try:
        payload = response.json()
    except Exception:
        metadata["json_response"] = False
        return metadata
    metadata["json_response"] = True
    count_keys = {"total", "totalcount", "totalelements", "count"}
    success_keys = {"success", "successful"}

    def collect(value: object, depth: int = 0) -> None:
        if depth > 4 or not isinstance(value, dict):
            return
        for key, item in value.items():
            normalized_key = str(key).lower()
            if normalized_key in success_keys and isinstance(item, bool):
                metadata[normalized_key] = item
            elif normalized_key in count_keys and isinstance(item, (int, float)):
                metadata[normalized_key] = item
            elif isinstance(item, dict):
                collect(item, depth + 1)

    collect(payload)
    return metadata


def _is_tracking_list_request(url: str) -> bool:
    path = urlsplit(url).path.lower()
    return "tracking" in path and ("list" in path or "search" in path)


def _open_advanced_filter_panel(page: Page):
    """Open advanced filters and return their labelled toggle button."""
    trigger_labels = {"更多筛选", "高级搜索", "筛选条件", "展开筛选", "收起筛选", "更多条件"}
    visible_buttons = page.locator("button:visible, [role='button']:visible").evaluate_all(
        """elements => elements.map(element => ({
          tag: element.tagName,
          title: element.getAttribute('title') || '',
          ariaLabel: element.getAttribute('aria-label') || '',
          label: (element.innerText || '').trim()
        }))"""
    )
    matches = [
        item
        for item in visible_buttons
        if item["label"] in trigger_labels or item["title"] in trigger_labels or item["ariaLabel"] in trigger_labels
    ]
    assert len(matches) == 1, "A unique advanced-filter button was not found"
    trigger = matches[0]
    if trigger["label"] in trigger_labels:
        control = page.get_by_role("button", name=trigger["label"], exact=True)
    elif trigger["title"] in trigger_labels:
        control = page.locator(f"button[title='{trigger['title']}']:visible")
    else:
        control = page.locator(f"button[aria-label='{trigger['ariaLabel']}']:visible")
    control.click()
    return control


@pytest.mark.ui
@pytest.mark.p1
@pytest.mark.requirement("1004254")
def test_logistics_tracking_first_entry_does_not_search_1004254(test_admin_page: Page, config_manager) -> None:
    """Entering Logistics Tracking must not auto-search or fill a default date range."""
    page = test_admin_page
    tracking_list_paths: list[str] = []
    page.on(
        "request",
        lambda request: (
            tracking_list_paths.append(urlsplit(request.url).path) if _is_tracking_list_request(request.url) else None
        ),
    )
    route = _open_tracking_route(page)
    page.wait_for_timeout(700)

    placeholders = page.locator("input:visible").evaluate_all(
        "elements => elements.map(element => element.placeholder || '')"
    )
    date_values = page.locator("input:visible").evaluate_all("""elements => elements
          .filter(element => /时间|日期/.test(element.placeholder || ''))
          .map(element => element.value || '')""")
    action_labels = {
        label.strip()
        for label in page.get_by_role("button").all_text_contents()
        if label.strip() in {"查询", "搜索", "重置", "导出", "导出英文版"}
    }
    scheduler_routes = page.evaluate("""() => {
      const router = document.querySelector('#app')?.__vue_app__?.config?.globalProperties?.$router;
      if (!router) return [];
      return router.getRoutes().map(route => ({
        path: route.path,
        name: typeof route.name === 'string' ? route.name : '',
        title: String(route.meta?.title || route.meta?.label || route.meta?.menuName || '')
      })).filter(route => /物流.*(同步|定时|调度|任务)|轨迹.*(同步|定时|调度|任务)|(sync|tracking).*(task|job|schedule)/i
        .test(`${route.title} ${route.name} ${route.path}`));
    }""")
    normalized_body_text = re.sub(r"\s+", " ", page.locator("body").inner_text())
    rule_start = normalized_body_text.find("同步规则")
    sync_rule_text = normalized_body_text[rule_start : rule_start + 400] if rule_start >= 0 else ""
    sync_rule_checks = {
        "within_100_days_and_unsigned": bool(re.search(r"100\s*天内.{0,20}未签收", sync_rule_text)),
        "within_24_hours_every_3_hours": bool(re.search(r"24\s*小时内.{0,20}3\s*小时", sync_rule_text)),
        "24_to_72_hours_every_6_hours": bool(
            re.search(r"24\s*(?:小时\s*)?(?:至|到|[-~])\s*72\s*小时.{0,20}6\s*小时", sync_rule_text)
        ),
        "after_72_hours_every_12_hours": bool(
            re.search(r"(?:大于|超过|72\s*小时(?:后|以上)).{0,20}12\s*小时", sync_rule_text)
        ),
        "failed_sync_retries_hourly": bool(re.search(r"每\s*小时.{0,12}重试", sync_rule_text)),
    }
    summary = {
        "environment": config_manager.env,
        "page_path": urlsplit(page.url).path,
        "route": route,
        "tracking_list_call_count": len(tracking_list_paths),
        "visible_search_fields": placeholders,
        "date_input_count": len(date_values),
        "date_prefilled": any(date_values),
        "english_export_visible": "导出英文版" in action_labels,
        "scheduler_monitor_route_count": len(scheduler_routes),
        "scheduler_monitor_routes": scheduler_routes,
        "sync_rule_semantics": sync_rule_checks,
    }
    print("TRACKING_FIRST_ENTRY=" + json.dumps(summary, ensure_ascii=False))

    assert urlsplit(page.url).path.endswith(route["path"]), "TEST Logistics Tracking route did not open"
    assert "物流单号" in placeholders, "Logistics tracking number search field is missing"
    assert not tracking_list_paths, f"Page entry unexpectedly called tracking search: {tracking_list_paths}"
    assert not any(date_values), "Page entry unexpectedly prefilled a date range"
    assert "导出英文版" in action_labels, "English export control is missing"
    assert all(sync_rule_checks.values()), "Visible synchronization rule is missing or changes a required frequency"


@pytest.mark.ui
@pytest.mark.p1
@pytest.mark.requirement("1004254")
def test_backend_rejects_non_batch_search_without_ids_or_dates_1004254(test_admin_page: Page, config_manager) -> None:
    """Submit a non-batch search with no identifier or time criteria and verify backend guidance."""
    page = test_admin_page
    _open_tracking_route(page)
    query_button = page.get_by_role("button", name="查询", exact=True)
    assert query_button.count() == 1, "A unique non-batch query button was not found"

    try:
        with page.expect_response(
            lambda response: urlsplit(response.url).path.lower().endswith("/listnew"), timeout=15_000
        ) as response_info:
            query_button.click()
        response = response_info.value
    except PlaywrightTimeoutError:
        error_toasts = page.locator(".el-message--error:visible, .el-notification:visible")
        toast_text = " ".join(value.strip() for value in error_toasts.all_text_contents() if value.strip())
        print(
            "TRACKING_EMPTY_SEARCH_VALIDATION="
            + json.dumps(
                {
                    "environment": config_manager.env,
                    "backend_request_reached": False,
                    "frontend_error_visible": bool(toast_text),
                    "frontend_error_length": len(toast_text),
                },
                ensure_ascii=False,
            )
        )
        pytest.skip("The frontend blocked an empty search before the backend request could be verified")

    try:
        payload = response.json()
    except Exception:
        payload = {}
    metadata = _safe_response_metadata(response)
    codes: list[str] = []
    messages: list[str] = []

    def collect_error_fields(value: object) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                normalized_key = re.sub(r"[^a-z]", "", str(key).casefold())
                if normalized_key in {"code", "resultcode", "errorcode"} and item is not None:
                    codes.append(str(item).strip().casefold())
                elif normalized_key in {"message", "msg", "error", "errormessage", "prompt", "detail"} and isinstance(
                    item, str
                ):
                    messages.append(item.strip())
                elif isinstance(item, (dict, list)):
                    collect_error_fields(item)
        elif isinstance(value, list):
            for item in value:
                collect_error_fields(item)

    collect_error_fields(payload)
    toast_text = " ".join(
        value.strip()
        for value in page.locator(".el-message--error:visible, .el-notification:visible").all_text_contents()
        if value.strip()
    )
    error_text = " ".join(messages + [toast_text])
    success_codes = {"", "0", "200", "000000", "success"}
    rejected = (
        response.status >= 400 or metadata.get("success") is False or any(code not in success_codes for code in codes)
    )
    guidance_present = bool(re.search(r"请按时间搜索.{0,12}指定单号|请.{0,8}指定单号.{0,12}时间搜索", error_text))
    print(
        "TRACKING_EMPTY_SEARCH_VALIDATION="
        + json.dumps(
            {
                "environment": config_manager.env,
                "backend_request_reached": True,
                "response_status": response.status,
                "business_success": metadata.get("success"),
                "response_codes_indicate_rejection": any(code not in success_codes for code in codes),
                "backend_rejected_empty_search": rejected,
                "search_guidance_present": guidance_present,
                "message_character_count": len(error_text),
            },
            ensure_ascii=False,
        )
    )
    assert rejected, "Backend accepted a non-batch search with no identifiers or time criteria"
    assert guidance_present, "Backend error did not tell the user to search by time or specify an order number"


@pytest.mark.ui
@pytest.mark.p2
@pytest.mark.requirement("1004254")
def test_filter_panel_control_discovery_does_not_search_1004254(test_admin_page: Page, config_manager) -> None:
    """Inspect filter visibility and rendered selections without submitting a search."""
    page = test_admin_page
    _open_tracking_route(page)
    tracking_list_paths: list[str] = []
    page.on(
        "request",
        lambda request: (
            tracking_list_paths.append(urlsplit(request.url).path) if _is_tracking_list_request(request.url) else None
        ),
    )
    _open_advanced_filter_panel(page)
    page.wait_for_timeout(250)

    facets = page.locator(".el-form-item:visible").all()
    visible_facets = [
        {
            "label": (
                facet.locator(".el-form-item__label").inner_text().strip()
                if facet.locator(".el-form-item__label").count() == 1
                else ""
            ),
            "select_count": facet.locator(".el-select:visible").count(),
            "date_editor_count": facet.locator(".el-date-editor:visible").count(),
        }
        for facet in facets
    ]
    visible_labels = {item["label"] for item in visible_facets}
    required_facets = {"订单状态", "包裹状态", "物流商", "物流渠道", "转入配货中时间", "转入WMS时间"}
    assert required_facets.issubset(visible_labels), "Required status, logistics, or time filters are not visible"
    required_multi_selects = {"订单状态", "包裹状态", "物流商", "物流渠道"}
    select_counts = {item["label"]: item["select_count"] for item in visible_facets}
    assert all(
        select_counts.get(label) == 1 for label in required_multi_selects
    ), "One or more required status/logistics filters are missing their selector"
    multi_select_display = page.locator(".el-form-item:visible").evaluate_all("""items => items.map(item => {
          const label = (item.querySelector('.el-form-item__label')?.innerText || '').trim();
          const select = item.querySelector('.el-select');
          if (!select) return null;
          const selectedNodes = Array.from(select.querySelectorAll('.el-tag, .el-select__selected-item'))
            .filter(node => {
              const rect = node.getBoundingClientRect();
              const style = window.getComputedStyle(node);
              return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
            });
          const selectionText = select.querySelector('.el-select__selection')?.innerText || '';
          const collapsedCounts = Array.from(selectionText.matchAll(/\\+\\s*(\\d+)/g))
            .map(match => Number(match[1]));
          return {
            label,
            visible_selected_nodes: selectedNodes.length,
            collapsed_extra_count: collapsedCounts.reduce((total, value) => total + value, 0),
            multiple_values_visible: selectedNodes.length > 1 || collapsedCounts.some(value => value > 0)
          };
        }).filter(item => item && ['订单状态', '包裹状态', '物流商', '物流渠道'].includes(item.label))""")

    date_input_metadata = page.locator(".el-form-item:visible input").evaluate_all(
        """elements => elements.filter(element => /时间|日期/.test(element.placeholder || '')).map(element => ({
          placeholder: element.placeholder || '',
          readOnly: element.readOnly,
          type: element.type || ''
        }))"""
    )
    panel_buttons = page.locator(".el-popover:visible button:visible").evaluate_all(
        """elements => elements.map(element => ({
          className: typeof element.className === 'string' ? element.className : '',
          title: element.getAttribute('title') || '',
          ariaLabel: element.getAttribute('aria-label') || '',
          label: ['查询', '搜索', '重置', '导出', '导出英文版', '确定', '取消', '关闭'].includes((element.innerText || '').trim())
            ? (element.innerText || '').trim() : '',
          parentClass: typeof element.parentElement?.className === 'string' ? element.parentElement.className : ''
        }))"""
    )
    print(
        "TRACKING_FILTER_PANEL="
        + json.dumps(
            {
                "environment": config_manager.env,
                "advanced_filter_panel_opened": True,
                "visible_filter_facets": len(visible_facets),
                "required_filter_facets_visible": sorted(required_facets),
                "multi_select_display": multi_select_display,
                "date_inputs": date_input_metadata,
                "visible_popover_count": page.locator(".el-popover:visible").count(),
                "popover_buttons": panel_buttons,
                "visible_date_filter_count": page.locator(
                    ".el-date-editor:visible, input[placeholder*='时间']:visible, input[placeholder*='日期']:visible"
                ).count(),
                "tracking_list_call_count": len(tracking_list_paths),
            },
            ensure_ascii=False,
        )
    )
    assert not tracking_list_paths, "Inspecting the filter panel unexpectedly submitted a search"
    rendered_multi_select_labels = {
        item["label"] for item in multi_select_display if item.get("multiple_values_visible")
    }
    assert required_multi_selects.issubset(
        rendered_multi_select_labels
    ), "Order/package status, provider, or channel filters are not retaining multiple selected values"
    cancel_filters = page.locator(".el-popover:visible").get_by_role("button", name="取消", exact=True)
    assert cancel_filters.count() == 1, "Advanced-filter cancel button is missing"
    cancel_filters.click()
    assert not tracking_list_paths, "Canceling the filter panel unexpectedly submitted a search"


@pytest.mark.ui
@pytest.mark.p1
@pytest.mark.requirement("1004254")
def test_logistics_provider_filter_actually_filters_rows_1004254(test_admin_page: Page, config_manager) -> None:
    """Select one provider and verify visible result rows are constrained to that provider."""
    page = test_admin_page
    _open_tracking_route(page)
    target_tracking_number = "YT2633800710869003"
    tracking_field = page.get_by_placeholder("物流单号", exact=True)
    tracking_field.fill(target_tracking_number)
    query_button = page.get_by_role("button", name=re.compile(r"^(查询|搜索)$"))
    with page.expect_response(
        lambda response: urlsplit(response.url).path.lower().endswith("/listnew"), timeout=20_000
    ) as target_response_info:
        if query_button.count() == 1:
            query_button.click()
        else:
            tracking_field.press("Enter")
    target_response = target_response_info.value
    assert 200 <= target_response.status < 300, "TEST could not query the tracking-number provider sample"
    target_rows = page.locator(
        ".vxe-table--main-wrapper .vxe-body--row:visible, .el-table__body-wrapper tr:visible"
    ).filter(has_text=target_tracking_number)
    if target_rows.count() == 0:
        pytest.skip("The screenshot's TEST sample is unavailable for provider-filter verification")
    assert target_rows.count() == 1, "The provider-filter sample did not resolve to one TEST row"
    table_body = page.locator(".vxe-table--main-wrapper .vxe-table--body-wrapper").first
    if table_body.count() == 1:
        table_body.evaluate("element => { element.scrollLeft = element.scrollWidth; }")
        page.wait_for_timeout(250)
    sample_provider = target_rows.first.evaluate("""row => {
      const headers = Array.from(document.querySelectorAll('.vxe-header--column')).map(header => ({
        text: (header.innerText || '').trim(),
        id: header.getAttribute('colid') || header.getAttribute('data-colid') ||
          header.getAttribute('data-column-id') || ''
      }));
      const providerHeaders = headers.filter(item => item.text.includes('物流商'));
      const header = providerHeaders.find(item => item.id) || providerHeaders[0];
      const cell = header && Array.from(row.querySelectorAll('.vxe-body--column, td')).find(item =>
        header.id && (item.getAttribute('colid') || item.getAttribute('data-colid') ||
          item.getAttribute('data-column-id') || '') === header.id
      );
      return (cell?.innerText || '').trim();
    }""")
    sample_provider = sample_provider.splitlines()[0].strip()
    assert sample_provider, "The screenshot-matched TEST row has no logistics-provider value"

    _open_advanced_filter_panel(page)
    provider_item = page.locator(".el-form-item:visible").filter(has=page.get_by_text("物流商", exact=True))
    assert provider_item.count() == 1, "A unique logistics-provider filter was not found"
    provider_select = provider_item.locator(".el-select:visible")
    assert provider_select.count() == 1, "The logistics-provider filter has no unique selector"
    provider_select.hover()
    for _ in range(10):
        remove_selected = provider_select.locator(".el-tag__close:visible")
        if remove_selected.count() == 0:
            break
        remove_selected.first.click()
        page.wait_for_timeout(100)
    provider_select.click()
    provider_select.locator("input").first.fill(sample_provider)
    page.wait_for_timeout(750)
    options = page.locator(".el-select-dropdown__item:visible")
    option_records = []
    for index, option in enumerate(options.all()):
        label = option.inner_text().strip()
        disabled = "is-disabled" in (option.get_attribute("class") or "")
        if label and not disabled:
            option_records.append((index, label, option))
    if not option_records:
        pytest.fail("The TEST logistics-provider selector did not offer the provider shown on the sample row")
    matching_option = next(
        (item for item in option_records if item[1].strip() == sample_provider),
        None,
    )
    if matching_option is None:
        pytest.fail("The TEST logistics-provider selector did not return the exact sample-row provider")
    selected_provider_index, selected_provider_label, _ = matching_option
    options.nth(selected_provider_index).click()
    page.keyboard.press("Escape")

    end_date = date.today()
    start_date = end_date - timedelta(days=99)
    page.get_by_placeholder("发货时间开始", exact=True).fill(f"{start_date.isoformat()} 00:00:00")
    end_field = page.get_by_placeholder("发货时间结束", exact=True)
    end_field.fill(f"{end_date.isoformat()} 23:59:59")
    end_field.press("Tab")
    confirm_filters = page.locator(".el-popover:visible").get_by_role("button", name="确定", exact=True)
    with page.expect_response(
        lambda response: urlsplit(response.url).path.lower().endswith("/listnew"), timeout=20_000
    ) as response_info:
        confirm_filters.click()
    response = response_info.value
    assert 200 <= response.status < 300, "TEST logistics-provider search did not succeed"
    metadata = _safe_response_metadata(response)
    if metadata.get("total") == 0:
        pytest.skip("The selected TEST provider returned no rows in the 100-day search range")

    table_body = page.locator(".vxe-table--main-wrapper .vxe-table--body-wrapper").first
    if table_body.count() == 1:
        table_body.evaluate("element => { element.scrollLeft = element.scrollWidth; }")
        page.wait_for_timeout(250)
    provider_result = page.locator(".vxe-table--main-wrapper .vxe-body--row:visible").evaluate_all("""rows => {
          const headers = Array.from(document.querySelectorAll('.vxe-header--column')).map(header => ({
            text: (header.innerText || '').trim(),
            id: header.getAttribute('colid') || header.getAttribute('data-colid') ||
              header.getAttribute('data-column-id') || ''
          }));
          const header = headers.find(item => item.text.includes('物流商'));
          const values = header ? rows.map(row => {
            const cell = Array.from(row.querySelectorAll('.vxe-body--column, td')).find(item =>
              (item.getAttribute('colid') || item.getAttribute('data-colid') ||
                item.getAttribute('data-column-id') || '') === header.id
            );
            return (cell?.innerText || '').trim().split(/\\r?\\n/)[0].trim();
          }).filter(Boolean) : [];
          return {headerFound: Boolean(header), visibleValues: values};
        }""")
    unique_result_count = len(set(provider_result["visibleValues"]))
    rows_match_selected_provider = bool(provider_result["visibleValues"]) and all(
        value == selected_provider_label for value in provider_result["visibleValues"]
    )
    print(
        "TRACKING_PROVIDER_FILTER="
        + json.dumps(
            {
                "environment": config_manager.env,
                "search_status": response.status,
                "search_total": metadata.get("total"),
                "visible_row_count": len(provider_result["visibleValues"]),
                "provider_column_found": provider_result["headerFound"],
                "unique_visible_provider_count": unique_result_count,
                "all_visible_rows_match_selected_provider": rows_match_selected_provider,
            },
            ensure_ascii=False,
        )
    )
    assert provider_result["headerFound"], "The TEST result list has no logistics-provider column"
    assert rows_match_selected_provider, "Visible TEST rows include a provider other than the selected provider"


@pytest.mark.ui
@pytest.mark.p2
@pytest.mark.requirement("1004254")
def test_bounded_shipment_date_search_and_single_update_1004254(test_admin_page: Page, config_manager) -> None:
    """Search one ship date and update only when that date yields exactly one TEST row."""
    page = test_admin_page
    route = _open_tracking_route(page)
    _open_advanced_filter_panel(page)
    today = date.today().isoformat()
    start_field = page.get_by_placeholder("发货时间开始", exact=True)
    end_field = page.get_by_placeholder("发货时间结束", exact=True)
    assert start_field.is_visible() and end_field.is_visible(), "Shipment date range fields are not visible"
    start_field.fill(f"{today} 00:00:00")
    end_field.fill(f"{today} 23:59:59")
    end_field.press("Tab")
    assert start_field.input_value().startswith(today) and end_field.input_value().startswith(
        today
    ), "Shipment date range did not retain the bounded TEST query"
    confirm_filters = page.locator(".el-popover:visible").get_by_role("button", name="确定", exact=True)
    assert confirm_filters.count() == 1, "Advanced filter confirmation button is missing"
    started = time.perf_counter()
    with page.expect_response(
        lambda response: urlsplit(response.url).path.lower().endswith("/listnew"), timeout=20_000
    ) as response_info:
        confirm_filters.click()
    search_response = response_info.value
    search_elapsed_ms = round((time.perf_counter() - started) * 1000)
    page.locator(".el-popover:visible").wait_for(state="hidden", timeout=5_000)
    response_metadata = _safe_response_metadata(search_response)
    page.wait_for_timeout(300)

    rows = page.locator(".vxe-table--main-wrapper .vxe-body--row:visible, .el-table__body-wrapper tr:visible")
    row_count = rows.count()
    print(
        "TRACKING_DATE_SEARCH="
        + json.dumps(
            {
                "environment": config_manager.env,
                "route": route,
                "bounded_date": today,
                "search_status": search_response.status,
                "search_response": response_metadata,
                "search_elapsed_ms": search_elapsed_ms,
                "visible_row_count": row_count,
            },
            ensure_ascii=False,
        )
    )
    assert 200 <= search_response.status < 300, "Bounded TEST shipment-date search did not succeed"
    if row_count != 1:
        pytest.skip("The bounded TEST date range did not return exactly one visible row; no update was performed")

    row = rows.first
    controls = row.locator("button, [role='button'], a, [title], [aria-label]")
    control_metadata = controls.evaluate_all("""elements => elements.map((element, index) => {
          const rect = element.getBoundingClientRect();
          const style = window.getComputedStyle(element);
          return {
            index,
            visible: rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden',
            title: element.getAttribute('title') || '',
            ariaLabel: element.getAttribute('aria-label') || '',
            label: ['轨迹更新', '更新轨迹', '更新物流', '物流更新', '刷新轨迹'].includes((element.innerText || '').trim())
              ? (element.innerText || '').trim() : ''
          };
        })""")
    update_pattern = re.compile(r"(轨迹更新|更新轨迹|更新物流|物流更新|刷新轨迹)")
    update_controls = [
        item
        for item in control_metadata
        if item["visible"] and update_pattern.search(f"{item['title']} {item['ariaLabel']} {item['label']}")
    ]
    if len(update_controls) != 1:
        pytest.skip("No unique, explicitly labelled update control was found on the TEST row")

    update_control = controls.nth(update_controls[0]["index"])
    with page.expect_response(
        lambda response: urlsplit(response.url).netloc.lower() == urlsplit(config_manager.base_url).netloc.lower()
        and response.request.method.upper() in {"POST", "PUT", "PATCH"}
        and re.search(r"track|logistic", urlsplit(response.url).path, flags=re.IGNORECASE),
        timeout=20_000,
    ) as update_response_info:
        update_control.click()
    update_response = update_response_info.value
    print(
        "TRACKING_DATE_UPDATE="
        + json.dumps(
            {"clicked_once": True, "response_status": update_response.status},
            ensure_ascii=False,
        )
    )
    assert 200 <= update_response.status < 300, "Single-row TEST tracking update did not succeed"


@pytest.mark.ui
@pytest.mark.p2
@pytest.mark.requirement("1004254")
def test_week_bounded_shipment_search_and_page_sizes_1004254(test_admin_page: Page, config_manager) -> None:
    """Measure a bounded seven-day TEST query and inspect available page sizes without changing data."""
    page = test_admin_page
    route = _open_tracking_route(page)
    _open_advanced_filter_panel(page)
    end_date = date.today()
    start_date = end_date - timedelta(days=6)
    start_field = page.get_by_placeholder("发货时间开始", exact=True)
    end_field = page.get_by_placeholder("发货时间结束", exact=True)
    assert start_field.is_visible() and end_field.is_visible(), "Shipment date range fields are not visible"
    start_field.fill(f"{start_date.isoformat()} 00:00:00")
    end_field.fill(f"{end_date.isoformat()} 23:59:59")
    end_field.press("Tab")

    confirm_filters = page.locator(".el-popover:visible").get_by_role("button", name="确定", exact=True)
    assert confirm_filters.count() == 1, "Advanced filter confirmation button is missing"
    started = time.perf_counter()
    with page.expect_response(
        lambda response: urlsplit(response.url).path.lower().endswith("/listnew"), timeout=20_000
    ) as response_info:
        confirm_filters.click()
    search_response = response_info.value
    search_elapsed_ms = round((time.perf_counter() - started) * 1000)
    page.locator(".el-popover:visible").wait_for(state="hidden", timeout=5_000)
    response_metadata = _safe_response_metadata(search_response)
    page.wait_for_timeout(300)

    rows = page.locator(".vxe-table--main-wrapper .vxe-body--row:visible, .el-table__body-wrapper tr:visible")
    row_count = rows.count()
    table_row_counts = {
        "vxe": page.locator(".vxe-table--main-wrapper .vxe-body--row:visible").count(),
        "element": page.locator(".el-table__body-wrapper tr:visible").count(),
    }
    page_size_selector = page.locator(".el-pagination .el-select:visible")
    page_size_options: list[str] = []
    if page_size_selector.count() == 1:
        page_size_selector.click()
        page.locator(".el-select-dropdown:visible").wait_for(state="visible", timeout=3_000)
        page_size_options = [
            value.strip()
            for value in page.locator(".el-select-dropdown__item:visible").all_text_contents()
            if value.strip()
        ]
        page.keyboard.press("Escape")
    page_size_values = {
        match.group(0) for value in page_size_options if (match := re.search(r"\d+", value)) is not None
    }

    print(
        "TRACKING_WEEK_SEARCH="
        + json.dumps(
            {
                "environment": config_manager.env,
                "route": route,
                "shipment_date_start": start_date.isoformat(),
                "shipment_date_end": end_date.isoformat(),
                "search_status": search_response.status,
                "search_response": response_metadata,
                "search_elapsed_ms": search_elapsed_ms,
                "visible_row_count": row_count,
                "visible_rows_by_table_type": table_row_counts,
                "page_size_options": page_size_options,
            },
            ensure_ascii=False,
        )
    )
    assert 200 <= search_response.status < 300, "Seven-day TEST shipment-date search did not succeed"
    if not page_size_options:
        pytest.skip("TEST returned no page-size selector options for this query")
    assert {"20", "100", "500", "1000", "2000"}.issubset(
        page_size_values
    ), "The page-size selector is missing one or more required options"


@pytest.mark.ui
@pytest.mark.p1
@pytest.mark.requirement("1004254")
def test_search_sample_and_update_only_its_unique_row_1004254(test_admin_page: Page, config_manager) -> None:
    """Search the supplied sample and update it only if exactly one TEST row exists."""
    page = test_admin_page
    route = _open_tracking_route(page)
    sample_tracking_number = "OCK00325188384"
    same_host_requests: list[dict[str, str]] = []
    same_host_responses: list[dict[str, int | str]] = []
    base_host = urlsplit(config_manager.base_url).netloc.lower()

    def record_request(request) -> None:
        parts = urlsplit(request.url)
        if parts.netloc.lower() == base_host:
            same_host_requests.append({"method": request.method.upper(), "path": parts.path})

    def record_response(response) -> None:
        parts = urlsplit(response.url)
        if parts.netloc.lower() == base_host:
            same_host_responses.append(
                {"method": response.request.method.upper(), "path": parts.path, "status": response.status}
            )

    page.on("request", record_request)
    page.on("response", record_response)
    tracking_field = page.get_by_placeholder("物流单号")
    tracking_field.fill(sample_tracking_number)
    query_button = page.get_by_role("button", name=re.compile(r"^(查询|搜索)$"))
    started = time.perf_counter()
    with page.expect_response(
        lambda response: urlsplit(response.url).path.lower().endswith("/listnew"), timeout=20_000
    ) as response_info:
        if query_button.count() == 1:
            query_button.click()
        else:
            tracking_field.press("Enter")
    search_response = response_info.value
    search_elapsed_ms = round((time.perf_counter() - started) * 1000)
    response_metadata = _safe_response_metadata(search_response)
    page.wait_for_timeout(300)

    headers = page.locator("th, [role='columnheader']").evaluate_all("""elements => elements.filter(element => {
          const rect = element.getBoundingClientRect();
          const style = window.getComputedStyle(element);
          return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
        }).flatMap(element => (element.innerText || '').split('\\n').map(label => label.trim())).filter(Boolean)""")
    required_headers = {
        "订单付款时间",
        "转入配货中时间",
        "转入WMS时间",
        "物流商",
        "最新物流信息",
        "包裹状态",
        "订单状态",
    }
    header_order_ok = (
        "订单付款时间" in headers
        and "转入配货中时间" in headers
        and "转入WMS时间" in headers
        and headers.index("订单付款时间") < headers.index("转入配货中时间") < headers.index("转入WMS时间")
    )
    row_selector = ".vxe-table--body-wrapper .vxe-body--row:visible, .el-table__body-wrapper tr:visible"
    matching_rows = page.locator(row_selector).filter(has_text=sample_tracking_number)
    row_count = matching_rows.count()
    print(
        "TRACKING_SEARCH="
        + json.dumps(
            {
                "environment": config_manager.env,
                "page_path": urlsplit(page.url).path,
                "route": route,
                "search_status": search_response.status,
                "search_response": response_metadata,
                "search_elapsed_ms": search_elapsed_ms,
                "matching_row_count": row_count,
                "required_headers_present": required_headers.issubset(set(headers)),
                "payment_and_transfer_time_column_order_valid": header_order_ok,
                "visible_multi_select_count": page.locator(".el-select--multiple:visible").count(),
                "visible_date_filter_count": page.locator(
                    ".el-date-editor:visible, .el-date-picker:visible, input[placeholder*='时间']:visible, "
                    "input[placeholder*='日期']:visible"
                ).count(),
                "page_size_selector_count": page.locator(".el-pagination .el-select:visible").count(),
            },
            ensure_ascii=False,
        )
    )
    assert 200 <= search_response.status < 300, "TEST tracking search did not return a successful response"
    assert required_headers.issubset(set(headers)), "Required logistics tracking list columns are missing"
    assert header_order_ok, "Transfer-to-picking and transfer-to-WMS columns are not after payment time in order"
    if row_count == 0:
        pytest.skip("The supplied sample is absent from TEST; no tracking update was performed")
    assert row_count == 1, "The TEST search did not identify exactly one row; no tracking update was performed"

    row = matching_rows.first
    controls = row.locator("button, [role='button'], a, [title], [aria-label]")
    control_metadata = controls.evaluate_all("""elements => elements.map((element, index) => {
          const rect = element.getBoundingClientRect();
          const style = window.getComputedStyle(element);
          return {
            index,
            visible: rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden',
            title: element.getAttribute('title') || '',
            ariaLabel: element.getAttribute('aria-label') || '',
            label: ['轨迹更新', '更新轨迹', '更新物流', '物流更新', '刷新轨迹'].includes((element.innerText || '').trim())
              ? (element.innerText || '').trim() : ''
          };
        })""")
    update_pattern = re.compile(r"(轨迹更新|更新轨迹|更新物流|物流更新|刷新轨迹)")
    update_controls = [
        item
        for item in control_metadata
        if item["visible"] and update_pattern.search(f"{item['title']} {item['ariaLabel']} {item['label']}")
    ]
    if len(update_controls) != 1:
        pytest.skip("No unique, explicitly labelled row-level tracking-update control was found")

    request_count_before_click = len(same_host_requests)
    response_count_before_click = len(same_host_responses)
    controls.nth(update_controls[0]["index"]).click()
    page.wait_for_timeout(5_000)
    update_requests = [
        item
        for item in same_host_requests[request_count_before_click:]
        if item["method"] in {"POST", "PUT", "PATCH"}
        and re.search(r"track|logistic", item["path"], flags=re.IGNORECASE)
    ]
    update_responses = [
        item
        for item in same_host_responses[response_count_before_click:]
        if item["method"] in {"POST", "PUT", "PATCH"}
        and re.search(r"track|logistic", str(item["path"]), flags=re.IGNORECASE)
    ]
    print(
        "TRACKING_UPDATE="
        + json.dumps(
            {
                "clicked_once": True,
                "request_count": len(update_requests),
                "response_statuses": [item["status"] for item in update_responses],
            },
            ensure_ascii=False,
        )
    )
    assert update_requests, "No TEST tracking update request followed the row action"
    assert update_responses and all(
        200 <= int(item["status"]) < 300 for item in update_responses
    ), "TEST tracking update did not return a successful response"


@pytest.mark.ui
@pytest.mark.p1
@pytest.mark.requirement("1004254")
def test_tracking_copy_and_link_actions_on_one_test_row_1004254(test_admin_page: Page, config_manager) -> None:
    """Exercise one row's copy and tracking-link controls without changing order data."""
    page = test_admin_page
    route = _open_tracking_route(page)
    _open_advanced_filter_panel(page)
    end_date = date.today()
    start_date = end_date - timedelta(days=6)
    page.get_by_placeholder("发货时间开始", exact=True).fill(f"{start_date.isoformat()} 00:00:00")
    end_field = page.get_by_placeholder("发货时间结束", exact=True)
    end_field.fill(f"{end_date.isoformat()} 23:59:59")
    end_field.press("Tab")
    confirm_filters = page.locator(".el-popover:visible").get_by_role("button", name="确定", exact=True)
    with page.expect_response(
        lambda response: urlsplit(response.url).path.lower().endswith("/listnew"), timeout=20_000
    ) as response_info:
        confirm_filters.click()
    search_response = response_info.value
    page.locator(".el-popover:visible").wait_for(state="hidden", timeout=5_000)
    assert 200 <= search_response.status < 300, "TEST shipment-date search did not succeed"

    rows = page.locator(".vxe-table--main-wrapper .vxe-body--row:visible, .el-table__body-wrapper tr:visible")
    if rows.count() == 0:
        pytest.skip("The seven-day TEST range has no row for copy/link action checks")
    row = rows.first
    copy_titles = {"系统单号", "销售单号", "交易号", "物流单号"}
    copy_icons = {title: row.locator(f".copy-icon[title='复制{title}']") for title in copy_titles}
    copy_icon_counts = {title: locator.count() for title, locator in copy_icons.items()}
    assert all(
        count == 1 for count in copy_icon_counts.values()
    ), "The first visible row is missing one or more required serial-number copy icons"
    copy_icon = copy_icons["物流单号"]
    tracking_number_from_row = copy_icon.evaluate("""element => {
          const cell = element.closest('td');
          const candidates = [
            element.previousElementSibling?.textContent || '',
            element.parentElement?.innerText || '',
            cell?.innerText || ''
          ].map(value => value.trim()).filter(value => /^[A-Za-z0-9-]+$/.test(value));
          return candidates.sort((left, right) => left.length - right.length)[0] || '';
        }""")

    clipboard_hooked = page.evaluate("""() => {
          window.__requirement1004254ClipboardWrites = [];
          try {
            Object.defineProperty(navigator, 'clipboard', {
              configurable: true,
              value: { writeText: value => {
                window.__requirement1004254ClipboardWrites.push(String(value));
                return Promise.resolve();
              } }
            });
            return true;
          } catch (_) {
            return false;
          }
        }""")
    copy_icon.click()
    page.wait_for_timeout(250)
    copy_writes = page.evaluate("window.__requirement1004254ClipboardWrites || []") if clipboard_hooked else []
    toast_texts = page.locator(".el-message:visible, .el-notification:visible").all_text_contents()
    copy_confirmed = bool(copy_writes) or any("复制成功" in value for value in toast_texts)

    link_buttons = row.locator("button.el-button.is-link:visible")
    tracking_number = copy_writes[0].strip() if copy_writes else tracking_number_from_row
    same_host_tracking_responses: list[dict[str, int | str]] = []

    def record_tracking_response(response) -> None:
        parts = urlsplit(response.url)
        if parts.netloc.lower() == urlsplit(config_manager.base_url).netloc.lower() and re.search(
            r"track|logistic", parts.path, flags=re.IGNORECASE
        ):
            same_host_tracking_responses.append({"path": parts.path, "status": response.status})

    page.on("response", record_tracking_response)
    popup_host = ""
    popup_contains_tracking_number = False
    popup_target_url_metadata: dict[str, object] = {}
    current_page_host = ""
    system_dialog_visible = False
    if link_buttons.count() == 1:
        try:
            with page.expect_popup(timeout=4_000) as popup_info:
                link_buttons.first.click()
            popup_page = popup_info.value
            try:
                popup_page.wait_for_url(re.compile(r"17track"), timeout=5_000)
            except PlaywrightTimeoutError:
                pass
            target_url = popup_page.url
            try:
                popup_page.wait_for_load_state("domcontentloaded", timeout=5_000)
            except PlaywrightTimeoutError:
                pass
            final_url = popup_page.url
            popup_host = urlsplit(final_url).netloc.lower()
            target_has_tracking_number = bool(
                tracking_number and tracking_number.strip().casefold() in unquote(target_url).casefold()
            )
            final_has_tracking_number = bool(
                tracking_number and tracking_number.strip().casefold() in unquote(final_url).casefold()
            )
            popup_contains_tracking_number = target_has_tracking_number or final_has_tracking_number
            popup_target_url_metadata = {
                "target_path": urlsplit(target_url).path,
                "target_query_keys": sorted(parse_qs(urlsplit(target_url).query).keys()),
                "target_has_tracking_number": target_has_tracking_number,
                "final_path": urlsplit(final_url).path,
                "final_query_keys": sorted(parse_qs(urlsplit(final_url).query).keys()),
                "final_has_tracking_number": final_has_tracking_number,
                "tracking_number_length": len(tracking_number.strip()),
            }
            popup_page.close()
        except PlaywrightTimeoutError:
            current_page_host = urlsplit(page.url).netloc.lower()
            page.wait_for_timeout(1_000)
            system_dialog_visible = (
                page.locator(".el-dialog:visible, .el-drawer:visible, [role='dialog']:visible").count() > 0
            )
    else:
        pytest.skip("The first TEST row has no unique link-style tracking control")

    print(
        "TRACKING_ROW_ACTIONS="
        + json.dumps(
            {
                "environment": config_manager.env,
                "route": route,
                "visible_row_count": rows.count(),
                "copy_icons_found": copy_icon_counts,
                "copy_confirmed": copy_confirmed,
                "popup_host": popup_host,
                "popup_is_17track": "17track" in popup_host,
                "popup_contains_tracking_number": popup_contains_tracking_number,
                "popup_url_metadata": popup_target_url_metadata,
                "same_page_host_after_link": current_page_host,
                "system_tracking_dialog_visible": system_dialog_visible,
                "same_host_tracking_responses": same_host_tracking_responses,
            },
            ensure_ascii=False,
        )
    )
    assert copy_confirmed, "Tracking-number copy did not expose a clipboard write or success message"
    assert "17track" in popup_host, "The tracking link did not open a 17TRACK page"
    assert popup_contains_tracking_number, "The 17TRACK URL did not include this row's tracking number"


@pytest.mark.ui
@pytest.mark.p2
@pytest.mark.requirement("1004254")
def test_chinese_and_english_export_have_matching_table_shape_1004254(test_admin_page: Page, config_manager) -> None:
    """Compare Chinese/English export shapes and ensure English headers contain no Chinese characters."""
    page = test_admin_page
    _open_tracking_route(page)
    _open_advanced_filter_panel(page)
    end_date = date.today()
    start_date = end_date - timedelta(days=6)
    page.get_by_placeholder("发货时间开始", exact=True).fill(f"{start_date.isoformat()} 00:00:00")
    end_field = page.get_by_placeholder("发货时间结束", exact=True)
    end_field.fill(f"{end_date.isoformat()} 23:59:59")
    end_field.press("Tab")
    confirm_filters = page.locator(".el-popover:visible").get_by_role("button", name="确定", exact=True)
    with page.expect_response(
        lambda response: urlsplit(response.url).path.lower().endswith("/listnew"), timeout=20_000
    ) as response_info:
        confirm_filters.click()
    search_response = response_info.value
    assert 200 <= search_response.status < 300, "TEST shipment-date search did not succeed"
    search_metadata = _safe_response_metadata(search_response)

    downloads_dir = runtime_dir("downloads")

    def export_table(button_name: str, language: str) -> tuple[int, int, list[str], dict[str, int]]:
        button = page.get_by_role("button", name=button_name, exact=True)
        assert button.count() == 1, f"{language} export button is not unique"
        with page.expect_download(timeout=30_000) as download_info:
            button.click()
        download = download_info.value
        suffix = Path(download.suggested_filename).suffix or ".xlsx"
        destination = downloads_dir / f"requirement_1004254_{language}_{uuid4().hex}{suffix}"
        download.save_as(str(destination))

        if suffix.lower() == ".csv":
            with destination.open("r", encoding="utf-8-sig", newline="") as file_handle:
                rows = list(csv.reader(file_handle))
            headers = rows[0] if rows else []
            data_row_count = max(0, len(rows) - 1)
            data_values = rows[1:]
        else:
            workbook = load_workbook(destination, read_only=True, data_only=True)
            worksheet = workbook.active
            all_values = list(worksheet.iter_rows(values_only=True))
            headers = [str(value or "").strip() for value in all_values[0]] if all_values else []
            data_values = all_values[1:]
            data_row_count = len(data_values)
            workbook.close()
        cjk_cells_by_header: dict[str, int] = {}
        for row_values in data_values:
            for index, value in enumerate(row_values):
                if value is None or not re.search(r"[\u4e00-\u9fff]", str(value)):
                    continue
                header = headers[index] if index < len(headers) else f"column_{index + 1}"
                cjk_cells_by_header[header] = cjk_cells_by_header.get(header, 0) + 1
        return len(headers), data_row_count, headers, cjk_cells_by_header

    chinese_columns, chinese_rows, chinese_headers, _ = export_table("导出", "chinese")
    english_columns, english_rows, english_headers, english_cjk_by_header = export_table("导出英文版", "english")
    english_data_cjk_cells = sum(english_cjk_by_header.values())
    required_export_headers = {"物流商", "最新物流信息", "转入配货中时间", "转入WMS时间"}
    required_export_headers_present = required_export_headers.issubset(set(chinese_headers))
    english_headers_have_chinese = any(re.search(r"[\u4e00-\u9fff]", header) for header in english_headers)
    print(
        "TRACKING_EXPORT_SHAPE="
        + json.dumps(
            {
                "environment": config_manager.env,
                "list_total": search_metadata.get("total"),
                "chinese_columns": chinese_columns,
                "english_columns": english_columns,
                "chinese_data_rows": chinese_rows,
                "english_data_rows": english_rows,
                "required_export_headers_present": required_export_headers_present,
                "english_headers_have_chinese": english_headers_have_chinese,
                "english_data_cells_with_chinese": english_data_cjk_cells,
                "english_data_chinese_by_column": english_cjk_by_header,
                "export_files_saved_to_runtime_downloads": True,
            },
            ensure_ascii=False,
        )
    )
    assert chinese_columns > 0, "Chinese export did not contain a header row"
    assert english_columns == chinese_columns, "English export columns differ from the Chinese export"
    assert english_rows == chinese_rows, "English export data-row count differs from the Chinese export"
    assert (
        required_export_headers_present
    ), "Provider, latest-logistics, or transfer-time fields are missing from export"
    assert not english_headers_have_chinese, "English export headers still contain Chinese characters"
    assert english_data_cjk_cells == 0, "English export data still contains Chinese text"


@pytest.mark.ui
@pytest.mark.p1
@pytest.mark.requirement("1004254")
def test_tracking_truck_opens_system_tracking_dialog_1004254(test_admin_page: Page, config_manager) -> None:
    """Expand the bounded shipment search as needed, then verify the row's truck opens ERP tracking."""
    page = test_admin_page
    route = _open_tracking_route(page)
    end_date = date.today()
    attempts: list[dict[str, int]] = []
    rows = page.locator(".vxe-table--main-wrapper .vxe-body--row:visible, .el-table__body-wrapper tr:visible")
    search_response = None

    for days in (7, 30, 60, 100):
        _open_advanced_filter_panel(page)
        start_date = end_date - timedelta(days=days - 1)
        start_field = page.get_by_placeholder("发货时间开始", exact=True)
        end_field = page.get_by_placeholder("发货时间结束", exact=True)
        assert start_field.is_visible() and end_field.is_visible(), "Shipment date range fields are not visible"
        start_field.fill(f"{start_date.isoformat()} 00:00:00")
        end_field.fill(f"{end_date.isoformat()} 23:59:59")
        end_field.press("Tab")
        confirm_filters = page.locator(".el-popover:visible").get_by_role("button", name="确定", exact=True)
        assert confirm_filters.count() == 1, "Advanced filter confirmation button is missing"

        started = time.perf_counter()
        with page.expect_response(
            lambda response: urlsplit(response.url).path.lower().endswith("/listnew"), timeout=20_000
        ) as response_info:
            confirm_filters.click()
        search_response = response_info.value
        elapsed_ms = round((time.perf_counter() - started) * 1000)
        page.locator(".el-popover:visible").wait_for(state="hidden", timeout=5_000)
        response_metadata = _safe_response_metadata(search_response)
        page.wait_for_timeout(250)
        total_value = response_metadata.get("total")
        result_count = int(total_value) if isinstance(total_value, (int, float)) else rows.count()
        attempts.append({"days": days, "total": result_count, "elapsed_ms": elapsed_ms})
        if result_count >= 20 or days == 100:
            break

    assert search_response is not None
    assert 200 <= search_response.status < 300, "Expanded TEST shipment-date search did not succeed"
    if rows.count() == 0:
        pytest.skip("No visible TEST tracking row was found after expanding shipment search to 100 days")

    row = rows.first
    truck_icons = row.locator("i.el-icon.el-tooltip__trigger:visible")
    if truck_icons.count() != 1:
        pytest.skip("No unique truck icon with a system tracking-query tooltip was found on the TEST row")
    truck_icons.first.hover()
    page.wait_for_timeout(350)
    tooltip_nodes = page.locator(".el-popper:visible, .el-tooltip__popper:visible, [role='tooltip']:visible")
    truck_tooltips = [text.strip() for text in tooltip_nodes.all_inner_texts() if text.strip()]
    if not any(re.search(r"物流轨迹", text) for text in truck_tooltips):
        pytest.skip("The unique truck icon did not expose the expected logistics-tracking tooltip")

    popup_pages = []
    page.on("popup", lambda popup: popup_pages.append(popup))
    started = time.perf_counter()
    with page.expect_response(
        lambda response: urlsplit(response.url).path.lower().endswith("/executetrackingquery"), timeout=20_000
    ) as query_info:
        truck_icons.first.click()
    query_response = query_info.value
    query_elapsed_ms = round((time.perf_counter() - started) * 1000)
    page.wait_for_timeout(300)
    query_host = urlsplit(query_response.url).netloc.lower()
    allowed_hosts = {
        urlsplit(config_manager.base_url).netloc.lower(),
        urlsplit(config_manager.api_base_url).netloc.lower(),
    }
    dialog = page.locator(".el-dialog:visible, .el-drawer:visible, [role='dialog']:visible").first
    dialog_visible = dialog.count() > 0
    dialog_summary = dialog.evaluate("""element => {
          const text = (element.innerText || '').trim();
          const timelineItems = element.querySelectorAll(
            '.el-timeline-item, .vxe-body--row, .tracking-event, [class*="timeline-item"]'
          ).length;
          return {
            visible: true,
            has_content: text.length > 0,
            timeline_item_count: timelineItems
          };
        }""") if dialog_visible else {"visible": False, "has_content": False, "timeline_item_count": 0}
    print(
        "TRACKING_TRUCK_DIALOG="
        + json.dumps(
            {
                "environment": config_manager.env,
                "tooltip_confirmed": True,
                "erp_endpoint": urlsplit(query_response.url).path,
                "test_api_host_confirmed": query_host in allowed_hosts,
                "query_status": query_response.status,
                "query_elapsed_ms": query_elapsed_ms,
                "popup_count": len(popup_pages),
                "dialog": dialog_summary,
            },
            ensure_ascii=False,
        )
    )
    assert query_host in allowed_hosts, "The truck action did not query the TEST ERP API host"
    assert 200 <= query_response.status < 300, "ERP executeTrackingQuery did not succeed"
    assert not popup_pages, "The truck action opened a new tab instead of the independent ERP dialog"
    assert dialog_summary["has_content"], "The independent ERP tracking dialog opened without content"


@pytest.mark.ui
@pytest.mark.p1
@pytest.mark.requirement("1004254")
def test_row_package_status_against_17track_1004254(test_admin_page: Page, config_manager) -> None:
    """Compare the screenshot-confirmed 17TRACK status with the exact matching TEST order row."""
    page = test_admin_page
    _open_tracking_route(page)
    target_tracking_number = "YT2633800710869003"
    tracking_field = page.get_by_placeholder("物流单号", exact=True)
    tracking_field.fill(target_tracking_number)
    query_button = page.get_by_role("button", name=re.compile(r"^(查询|搜索)$"))
    with page.expect_response(
        lambda response: urlsplit(response.url).path.lower().endswith("/listnew"), timeout=20_000
    ) as response_info:
        if query_button.count() == 1:
            query_button.click()
        else:
            tracking_field.press("Enter")
    search_response = response_info.value
    assert 200 <= search_response.status < 300, "Exact TEST tracking-number search did not succeed"
    page.wait_for_timeout(350)
    try:
        response_payload = search_response.json()
    except Exception:
        response_payload = None

    rows = page.locator(".vxe-table--main-wrapper .vxe-body--row:visible, .el-table__body-wrapper tr:visible").filter(
        has_text=target_tracking_number
    )
    if rows.count() == 0:
        pytest.skip("The screenshot's tracking number is absent from TEST; no comparable order is available")
    assert rows.count() == 1, "The screenshot tracking-number search did not identify exactly one TEST row"
    row = rows.first
    tracking_copy_icons = row.locator(".copy-icon[title='复制物流单号']")
    if tracking_copy_icons.count() != 1:
        pytest.skip("The screenshot-matched TEST row has no unique logistics-number copy control")
    ui_tracking_number = tracking_copy_icons.first.evaluate("""element => {
          const candidates = [
            element.previousElementSibling?.textContent || '',
            element.parentElement?.innerText || '',
            element.closest('.vxe-body--column')?.innerText || '',
            element.closest('td')?.innerText || ''
          ].map(value => value.trim()).filter(value => /^[A-Za-z0-9-]+$/.test(value));
          return candidates.sort((left, right) => left.length - right.length)[0] || '';
        }""")
    assert (
        ui_tracking_number.casefold() == target_tracking_number.casefold()
    ), "The selected row tracking number differs from the screenshot"
    related_order_numbers: dict[str, str] = {}
    for number_label in ("系统单号", "销售单号", "交易号"):
        number_icon = row.locator(f".copy-icon[title='复制{number_label}']")
        if number_icon.count() == 1:
            related_order_numbers[number_label] = number_icon.first.evaluate("""element => {
              const cell = element.closest('td');
              const candidates = [
                element.previousElementSibling?.textContent || '',
                element.parentElement?.innerText || '',
                cell?.innerText || ''
              ].map(value => value.trim()).filter(value => /^[A-Za-z0-9-]+$/.test(value));
              return candidates.sort((left, right) => left.length - right.length)[0] || '';
            }""")

    table_body = page.locator(".vxe-table--main-wrapper .vxe-table--body-wrapper").first
    if table_body.count() == 1:
        table_body.evaluate("element => { element.scrollLeft = element.scrollWidth; }")
        page.wait_for_timeout(350)
    status_column_metadata = row.evaluate("""row => {
          const headers = Array.from(document.querySelectorAll('.vxe-header--column')).map(header => ({
            text: (header.innerText || '').trim(),
            id: header.getAttribute('colid') || header.getAttribute('data-colid') ||
              header.getAttribute('data-column-id') || ''
          })).filter(header => /包裹|物流状态/.test(header.text));
          const cells = Array.from(row.querySelectorAll('.vxe-body--column, td')).map(cell => ({
            id: cell.getAttribute('colid') || cell.getAttribute('data-colid') ||
              cell.getAttribute('data-column-id') || '',
            text: (cell.innerText || '').trim(),
            className: typeof cell.className === 'string' ? cell.className : ''
          }));
          return headers.map(header => {
            const cell = cells.find(item => header.id && item.id === header.id);
            const text = cell?.text || '';
            const bucket = /已签收|已妥投|delivered/i.test(text) ? 'delivered' :
              /派送中|派件中|out for delivery/i.test(text) ? 'out_for_delivery' :
              /运输途中|运输中|in transit/i.test(text) ? 'in_transit' :
              /异常|exception|undelivered/i.test(text) ? 'exception' :
              /待揽收|待取件|pending|info received/i.test(text) ? 'pending' : '';
            return {
              header_id: header.id,
              header_text: header.text,
              matched_cell: Boolean(cell),
              cell_text_length: text.length,
              cell_contains_cjk: /[\u4e00-\u9fff]/.test(text),
              cell_bucket: bucket,
              cell_status_lines: text.split(/\\r?\\n/)
                .map(value => value.trim())
                .filter(value => value && value.length <= 20)
            };
          });
        }""")
    status_map = {
        "待揽收": "pending",
        "收到信息": "pending",
        "信息已接收": "pending",
        "已揽收": "in_transit",
        "运输途中": "in_transit",
        "运输中": "in_transit",
        "派送中": "out_for_delivery",
        "派件中": "out_for_delivery",
        "已签收": "delivered",
        "已妥投": "delivered",
        "异常": "exception",
        "已退回": "returned",
        "退回中": "returned",
    }
    status_patterns = [
        ("delivered", re.compile(r"\bdelivered\b|已签收|已妥投|妥投", re.IGNORECASE)),
        ("out_for_delivery", re.compile(r"out for delivery|派送中|派件中|正在派送", re.IGNORECASE)),
        ("exception", re.compile(r"\bexception\b|\bundelivered\b|异常|派送失败", re.IGNORECASE)),
        ("returned", re.compile(r"\breturned?\b|退回", re.IGNORECASE)),
        (
            "pending",
            re.compile(
                r"\bpending\b|info received|information received|pre.shipment|待揽收|待取件|收到信息|信息已接收",
                re.IGNORECASE,
            ),
        ),
        ("in_transit", re.compile(r"\bin transit\b|运输途中|运输中|已揽收", re.IGNORECASE)),
    ]

    def status_bucket(value: str) -> str:
        if value in status_map:
            return status_map[value]
        return next((bucket for bucket, pattern in status_patterns if pattern.search(value)), "")

    erp_status_buckets = sorted(
        {
            status_map[line]
            for item in status_column_metadata
            for line in item.get("cell_status_lines", [])
            if line in status_map
        }
    )
    api_tracking_rows: list[tuple[str, str, str]] = []

    def collect_tracking_rows(value: object) -> None:
        if isinstance(value, dict):
            tracking_number = next(
                (
                    str(item).strip()
                    for key, item in value.items()
                    if re.sub(r"[^a-z]", "", str(key).casefold())
                    in {"trackingnumber", "logisticsnumber", "trackingno", "logisticsno"}
                    and item is not None
                ),
                "",
            )
            package_status = next(
                (
                    str(item).strip()
                    for key, item in value.items()
                    if re.sub(r"[^a-z]", "", str(key).casefold()) == "trackingstatus" and item is not None
                ),
                "",
            )
            latest_event_name = next(
                (
                    str(item).strip()
                    for key, item in value.items()
                    if re.sub(r"[^a-z]", "", str(key).casefold()) == "trackingstatusname" and item is not None
                ),
                "",
            )
            if tracking_number and (package_status or latest_event_name):
                api_tracking_rows.append((tracking_number, package_status, latest_event_name))
            for item in value.values():
                if isinstance(item, (dict, list)):
                    collect_tracking_rows(item)
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, (dict, list)):
                    collect_tracking_rows(item)

    collect_tracking_rows(response_payload)
    matched_api_rows = [
        (package_status, event_name)
        for tracking_number, package_status, event_name in api_tracking_rows
        if ui_tracking_number and tracking_number.casefold() == ui_tracking_number.casefold()
    ]
    matched_api_statuses = [status for status, _ in matched_api_rows if status]
    matched_api_event_names = [event_name for _, event_name in matched_api_rows if event_name]
    erp_status_buckets = sorted(
        set(erp_status_buckets) | {bucket for status in matched_api_statuses if (bucket := status_bucket(status))}
    )
    header_labels = [
        value.strip() for value in page.locator(".vxe-header--column").all_text_contents() if value.strip()
    ]
    if table_body.count() == 1:
        table_body.evaluate("element => { element.scrollLeft = 0; }")
        page.wait_for_timeout(350)
    link_buttons = row.locator("button.el-button.is-link:visible")
    assert link_buttons.count() == 1, "The TEST row does not have one unique 17TRACK link button"
    with page.expect_popup(timeout=10_000) as popup_info:
        link_buttons.first.click()
    popup = popup_info.value
    try:
        popup.wait_for_load_state("domcontentloaded", timeout=15_000)
    except PlaywrightTimeoutError:
        pass
    popup.wait_for_timeout(6_000)
    popup_host = urlsplit(popup.url).netloc.lower()
    tracking_number_in_17track_url = bool(
        ui_tracking_number and ui_tracking_number.casefold() in unquote(popup.url).casefold()
    )
    if "17track" not in popup_host:
        pytest.skip("The TEST row's tracking link did not reach a loaded 17TRACK page")

    record_status = popup.locator("body").evaluate(
        """(body, trackingNumber) => {
          const patterns = [
            ['delivered', /\\bdelivered\\b|已签收|已妥投|妥投/i],
            ['out_for_delivery', /out for delivery|派送中|派件中|正在派送/i],
            ['exception', /\\bexception\\b|\\bundelivered\\b|异常|派送失败/i],
            ['returned', /\\breturned?\\b|退回/i],
            ['pending', /\\bpending\\b|info received|information received|pre.shipment|待揽收|待取件|收到信息|信息已接收/i],
            ['in_transit', /\\bin transit\\b|运输途中|运输中|已揽收/i]
          ];
          const candidates = Array.from(body.querySelectorAll('*')).map(element => {
            const rect = element.getBoundingClientRect();
            const style = window.getComputedStyle(element);
            const text = (element.innerText || '').trim();
            if (!text || !text.toLowerCase().includes(trackingNumber.toLowerCase()) ||
                rect.width <= 0 || rect.height <= 0 || style.display === 'none' || style.visibility === 'hidden') {
              return null;
            }
            const lines = text.split(/\\r?\\n/).map(line => line.trim()).filter(Boolean);
            const statusLine = lines.find(line => patterns.some(([, pattern]) => pattern.test(line)));
            const match = statusLine && patterns.find(([, pattern]) => pattern.test(statusLine));
            return match ? {bucket: match[0], textLength: text.length} : null;
          }).filter(Boolean).sort((left, right) => left.textLength - right.textLength);
          const bodyText = body.innerText || '';
          return {
            ...(candidates[0] || {bucket: '', textLength: 0}),
            pageContainsTrackingNumber: bodyText.toLowerCase().includes(trackingNumber.toLowerCase()),
            bodyTextLength: bodyText.length,
            visibleMatchingElementCount: Array.from(body.querySelectorAll('*')).filter(element => {
              const rect = element.getBoundingClientRect();
              const style = window.getComputedStyle(element);
              return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden' &&
                (element.innerText || '').toLowerCase().includes(trackingNumber.toLowerCase());
            }).length,
            statusPhraseCount: patterns.reduce(
              (count, [, pattern]) => count +
                (bodyText.match(new RegExp(pattern.source, 'gi')) || []).length,
              0
            )
          };
        }""",
        ui_tracking_number,
    )
    summary_buckets = [record_status["bucket"]] if record_status["bucket"] else []

    print(
        "TRACKING_STATUS_COMPARISON="
        + json.dumps(
            {
                "environment": config_manager.env,
                "search_by_tracking_number": True,
                "search_status": search_response.status,
                "visible_row_count": rows.count(),
                "related_order_numbers": related_order_numbers,
                "erp_package_status_buckets": erp_status_buckets,
                "erp_status_column_metadata": status_column_metadata,
                "api_status_match_for_selected_row": bool(matched_api_rows),
                "tracking_number_in_17track_url": tracking_number_in_17track_url,
                "api_package_status_values": [value[:40] for value in matched_api_statuses],
                "api_latest_event_names": [value[:40] for value in matched_api_event_names],
                "package_status_header_present": any("包裹状态" in label for label in header_labels),
                "17track_host": popup_host,
                "17track_record_status_buckets": summary_buckets,
                "17track_record_card_text_length": record_status["textLength"],
                "manual_17track_screenshot_reference_bucket": "pending",
                "17track_page_contains_tracking_number": record_status["pageContainsTrackingNumber"],
                "17track_body_text_length": record_status["bodyTextLength"],
                "17track_visible_matching_element_count": record_status["visibleMatchingElementCount"],
                "17track_status_phrase_count": record_status["statusPhraseCount"],
            },
            ensure_ascii=False,
        )
    )
    popup.close()
    if not tracking_number_in_17track_url:
        pytest.fail("The 17TRACK target URL could not be confirmed against the screenshot-matched row")
    if not erp_status_buckets:
        pytest.skip("A comparable ERP package status could not be extracted from the screenshot-matched TEST row")
    assert len(erp_status_buckets) == 1, "The TEST row exposed multiple conflicting package-status values"
    assert erp_status_buckets[0] == "pending", "ERP status differs from the screenshot's 17TRACK Info received status"
    if summary_buckets:
        assert summary_buckets[0] == erp_status_buckets[0], "Live 17TRACK card status differs from the ERP status"


@pytest.mark.ui
@pytest.mark.p2
@pytest.mark.requirement("1004254")
def test_search_and_max_page_size_performance_1004254(test_admin_page: Page, config_manager) -> None:
    """Measure bounded search and maximum-page response/render times with a 15-second guard."""
    page = test_admin_page
    _open_tracking_route(page)
    end_date = date.today()
    ranges: list[dict[str, object]] = []
    rows = page.locator(".vxe-table--main-wrapper .vxe-body--row:visible")

    for days in (30, 60, 100):
        _open_advanced_filter_panel(page)
        start_date = end_date - timedelta(days=days - 1)
        page.get_by_placeholder("发货时间开始", exact=True).fill(f"{start_date.isoformat()} 00:00:00")
        end_field = page.get_by_placeholder("发货时间结束", exact=True)
        end_field.fill(f"{end_date.isoformat()} 23:59:59")
        end_field.press("Tab")
        confirm_filters = page.locator(".el-popover:visible").get_by_role("button", name="确定", exact=True)
        assert confirm_filters.count() == 1, "Advanced filter confirmation button is missing"

        started = time.perf_counter()
        try:
            with page.expect_response(
                lambda response: urlsplit(response.url).path.lower().endswith("/listnew"), timeout=15_000
            ) as response_info:
                confirm_filters.click(timeout=3_000)
            search_response = response_info.value
        except PlaywrightTimeoutError:
            ranges.append({"days": days, "timed_out": True, "timeout_limit_ms": 15_000})
            print("TRACKING_SEARCH_PERFORMANCE=" + json.dumps({"ranges": ranges}, ensure_ascii=False))
            pytest.fail(f"{days}-day shipment search exceeded the 15-second response limit")

        response_ms = round((time.perf_counter() - started) * 1000)
        page.locator(".el-popover:visible").wait_for(state="hidden", timeout=5_000)
        assert 200 <= search_response.status < 300, f"{days}-day TEST shipment search did not succeed"
        response_metadata = _safe_response_metadata(search_response)
        total_value = response_metadata.get("total")
        total = int(total_value) if isinstance(total_value, (int, float)) else None
        if total and total > 0:
            rows.first.wait_for(state="visible", timeout=15_000)
        else:
            pytest.skip(f"The {days}-day TEST search returned no orders for render timing")
        loading = page.locator(".el-loading-mask:visible, .vxe-table--loading:visible, .vxe-loading:visible")
        if loading.count():
            loading.first.wait_for(state="hidden", timeout=15_000)
        page.wait_for_timeout(100)
        settled_ms = round((time.perf_counter() - started) * 1000)
        pagination_total = page.locator(".el-pagination__total:visible")
        total_label = pagination_total.inner_text().strip() if pagination_total.count() == 1 else ""
        ranges.append(
            {
                "days": days,
                "total": total,
                "response_ms": response_ms,
                "ui_settled_ms": settled_ms,
                "visible_rows": rows.count(),
                "loading_overlay_after_settle": bool(loading.count()),
                "pagination_total_matches_response": str(total) in total_label.replace(",", ""),
            }
        )

    _open_advanced_filter_panel(page)
    start_date = end_date - timedelta(days=29)
    page.get_by_placeholder("发货时间开始", exact=True).fill(f"{start_date.isoformat()} 00:00:00")
    end_field = page.get_by_placeholder("发货时间结束", exact=True)
    end_field.fill(f"{end_date.isoformat()} 23:59:59")
    end_field.press("Tab")
    confirm_filters = page.locator(".el-popover:visible").get_by_role("button", name="确定", exact=True)
    with page.expect_response(
        lambda response: urlsplit(response.url).path.lower().endswith("/listnew"), timeout=15_000
    ) as final_search_info:
        confirm_filters.click(timeout=3_000)
    final_search_response = final_search_info.value
    page.locator(".el-popover:visible").wait_for(state="hidden", timeout=5_000)
    final_total = _safe_response_metadata(final_search_response).get("total")
    assert (
        isinstance(final_total, (int, float)) and final_total >= 2000
    ), "30-day TEST result is too small for 2000-row paging"

    page_size_selector = page.locator(".el-pagination .el-select:visible")
    assert page_size_selector.count() == 1, "Page-size selector is not unique"
    page_size_selector.click(timeout=3_000)
    page.locator(".el-select-dropdown:visible").wait_for(state="visible", timeout=3_000)
    page_size_option = page.locator(".el-select-dropdown__item:visible").filter(has_text="2000")
    assert page_size_option.count() == 1, "The 2000-row page-size option is missing or ambiguous"
    page_started = time.perf_counter()
    try:
        with page.expect_response(
            lambda response: urlsplit(response.url).path.lower().endswith("/listnew"), timeout=15_000
        ) as page_size_info:
            page_size_option.click(timeout=3_000)
        page_size_response = page_size_info.value
    except PlaywrightTimeoutError:
        ranges.append({"page_size": 2000, "timed_out": True, "timeout_limit_ms": 15_000})
        print("TRACKING_SEARCH_PERFORMANCE=" + json.dumps({"ranges": ranges}, ensure_ascii=False))
        pytest.fail("Selecting 2000 rows per page exceeded the 15-second response limit")
    page.locator(".el-select-dropdown:visible").wait_for(state="hidden", timeout=5_000)
    rows.first.wait_for(state="visible", timeout=15_000)
    loading = page.locator(".el-loading-mask:visible, .vxe-table--loading:visible, .vxe-loading:visible")
    if loading.count():
        loading.first.wait_for(state="hidden", timeout=15_000)
    page.wait_for_timeout(100)
    page_size_elapsed_ms = round((time.perf_counter() - page_started) * 1000)
    selected_page_size = page_size_selector.inner_text().strip()
    print(
        "TRACKING_SEARCH_PERFORMANCE="
        + json.dumps(
            {
                "environment": config_manager.env,
                "response_timeout_guard_ms": 15_000,
                "ranges": ranges,
                "page_size_2000": {
                    "response_status": page_size_response.status,
                    "total": _safe_response_metadata(page_size_response).get("total"),
                    "selected_value": selected_page_size,
                    "visible_rows": rows.count(),
                    "ui_settled_ms": page_size_elapsed_ms,
                    "loading_overlay_after_settle": bool(loading.count()),
                },
            },
            ensure_ascii=False,
        )
    )
    assert 200 <= page_size_response.status < 300, "2000-row page-size request did not succeed"
    assert "2000" in selected_page_size, "The page-size selector did not retain 2000"
    assert rows.count() > 0, "The table did not render rows after selecting 2000 per page"
