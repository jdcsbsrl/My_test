"""Sales-order fixed-category search controls for requirement 1003845."""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote

from playwright.sync_api import APIResponse, Error as PlaywrightError, Locator, Page, expect

from modules.auto_test.core.sales_order_delivery_status_regression import (
    ResponseShapeError,
    extract_page,
    order_identity,
)


class FilterRequestMismatch(AssertionError):
    """The actual UI request differs from the selected fixed category."""


def verify_filter_request(payload: dict, select_type: str | None, select_flag: str | None) -> None:
    conditions = payload.get("fixedClassId") if isinstance(payload, dict) else None
    if not isinstance(conditions, list) or len(conditions) != 1 or not isinstance(conditions[0], dict):
        raise FilterRequestMismatch("固定分类请求结构异常")
    condition = conditions[0]

    def safe_number(value):
        if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 8:
            return value
        return "invalid"

    actual_type = safe_number(condition.get("selectType"))
    actual_flag = safe_number(condition.get("selectFlag"))
    if (
        actual_type == "invalid"
        or actual_flag == "invalid"
        or (select_type is not None and actual_type != select_type)
        or (select_flag is not None and actual_flag != select_flag)
    ):
        raise FilterRequestMismatch(
            f"固定分类请求不符 expected={select_type}/{select_flag} actual={actual_type}/{actual_flag}"
        )
    encoded = payload.get("salesOrderQueryClassDto")
    if not isinstance(encoded, str) or not encoded.strip() or re.search(r"%(?![0-9a-fA-F]{2})", encoded):
        raise FilterRequestMismatch("固定分类 DTO 缺失或编码异常")

    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate key")
            result[key] = value
        return result

    try:
        decoded = json.loads(unquote(encoded, errors="strict"), object_pairs_hook=unique_object)
    except (ValueError, UnicodeError) as exc:
        raise FilterRequestMismatch("固定分类 DTO 无法解析") from exc
    if not isinstance(decoded, list) or len(decoded) != 1 or not isinstance(decoded[0], dict):
        raise FilterRequestMismatch("固定分类 DTO 结构异常")
    dto_type = safe_number(decoded[0].get("selectType"))
    dto_flag = safe_number(decoded[0].get("selectFlag"))
    if (dto_type, dto_flag) != (actual_type, actual_flag):
        raise FilterRequestMismatch(f"固定分类双字段冲突 fixed={actual_type}/{actual_flag} dto={dto_type}/{dto_flag}")


@dataclass(frozen=True)
class ReplayedOrderSearchResponse:
    """Read-only API replay and original filter payload for stable assertions."""

    response: APIResponse
    request_payload: dict[str, Any]

    @property
    def status(self) -> int:
        return self.response.status

    def json(self) -> Any:
        return self.response.json()


class SalesOrderFixedCategoryPage:
    """Read-only UI driver for the sales-order fixed-category filters."""

    ROUTE = "sales/order/saleOrder"

    def __init__(self, page: Page, base_url: str) -> None:
        if not base_url.startswith("https://erptest.dayoneerp.com/oms-ui"):
            raise ValueError("需求1003845 UI回归仅允许指定的test环境")
        self.page = page
        self.url = f"{base_url.rstrip('/').removesuffix('/index')}/{self.ROUTE}"

    def open(self) -> None:
        self.page.goto(self.url, wait_until="domcontentloaded", timeout=60000)
        expect(self.page.get_by_text("销售订单", exact=True).first).to_be_visible(timeout=60000)
        initial = self.page.locator(".el-select").filter(has_text="固定分类").first
        expect(initial).to_be_visible(timeout=60000)
        initial.evaluate("element => element.dataset.testR1003845 = 'fixed-category'")

    def fixed_category_select(self) -> Locator:
        return self.page.locator('[data-test-r1003845="fixed-category"]')

    def open_fixed_category(self) -> Locator:
        dropdown = (
            self.page.locator(".el-select-dropdown:visible")
            .filter(has=self.page.locator(".custom-option:visible"))
            .first
        )
        if not dropdown.is_visible():
            self.fixed_category_select().locator(".el-select__wrapper").click()
        expect(dropdown).to_be_visible()
        return dropdown

    def visible_dropdown_text(self) -> str:
        return self.open_fixed_category().inner_text()

    def filter_row(self, label: str) -> Locator:
        dropdown = self.open_fixed_category()
        checkbox = dropdown.get_by_role("checkbox", name=label, exact=True)
        return checkbox.locator(
            "xpath=ancestor::div[contains(concat(' ', normalize-space(@class), ' '), " "' custom-option ')][1]"
        )

    def enable_filter(self, label: str) -> Locator:
        row = self.filter_row(label)
        checkbox = row.locator('input[type="checkbox"]')
        row.scroll_into_view_if_needed()
        row.locator("label.el-checkbox").click(force=True)
        expect(checkbox).to_be_checked()
        inner = row.locator(".inner-select")
        expect(inner.locator(".el-select__wrapper")).not_to_have_class(re.compile(r"\bis-disabled\b"))
        return inner

    def option_values(self, label: str) -> list[str]:
        inner = self.enable_filter(label)
        options = self._open_inner_options(inner)
        expect(options.first).to_be_visible()
        values = [value.strip() for value in options.all_inner_texts() if value.strip()]
        self.page.keyboard.press("Escape")
        return values

    def select_filter(self, label: str, option: str) -> None:
        self.open_fixed_category()
        row = self.filter_row(label)
        checkbox = row.locator('input[type="checkbox"]')
        if not checkbox.is_checked():
            inner = self.enable_filter(label)
        else:
            inner = row.locator(".inner-select")
        options = self._open_inner_options(inner)
        target = options.filter(has=self.page.get_by_text(option, exact=True)).first
        expect(target).to_be_visible()
        target.click()
        self.page.keyboard.press("Escape")

    def _open_inner_options(self, inner: Locator) -> Locator:
        combobox = inner.locator('input[role="combobox"]')
        controls = combobox.get_attribute("aria-controls")
        assert controls, "固定分类内层下拉框缺少aria-controls"
        inner.locator(".el-select__wrapper").click()
        listbox = self.page.locator(f"#{controls}")
        expect(listbox).to_be_visible()
        return listbox.locator(".el-select-dropdown__item")

    def search_responses(self, select_type: str | None, select_flag: str | None = None):
        def is_search_request(request) -> bool:
            # Observe requests started by this action. An older in-flight response
            # may arrive after the click and must not be associated with it.
            # Do not filter by parameters here: incorrect submissions must fail.
            return "/sales/order/batchListNew" in request.url and request.method == "POST"

        with self.page.expect_request(
            is_search_request,
            timeout=60000,
        ) as request_event:
            self.search_button().click()
        search_request = request_event.value
        try:
            request_payload = search_request.post_data_json
        except PlaywrightError as exc:
            raise ResponseShapeError("订单搜索请求无法解析") from exc
        verify_filter_request(request_payload, select_type, select_flag)
        browser_response = search_request.response()
        if browser_response is None:
            raise OSError("订单搜索请求未获得响应")
        if browser_response.status in (401, 403):
            raise PermissionError("订单搜索权限不足")
        if browser_response.status != 200:
            raise OSError(f"订单搜索HTTP状态异常: {browser_response.status}")
        request_headers = {
            key: value for key, value in search_request.headers.items() if key.lower() not in {"content-length", "host"}
        }
        # A large browser response can be evicted from Playwright's inspector
        # cache before the assertion reads it. Replay this read-only query via
        # the authenticated browser request context instead of reading that body.
        order_api_response = None
        for attempt in range(3):
            try:
                order_api_response = self.page.context.request.post(
                    browser_response.url,
                    data=request_payload,
                    headers=request_headers,
                    timeout=60000,
                )
                break
            except PlaywrightError as exc:
                error_text = str(exc)
                if "ECONNRESET" not in error_text or attempt == 2:
                    error_code = "ECONNRESET" if "ECONNRESET" in error_text else type(exc).__name__
                    raise OSError(f"订单搜索只读重放失败（{error_code}），重试次数={attempt}") from None
                # The query is read-only, so retry transient resets while the
                # response body is being transferred to Playwright.
                time.sleep(0.5 * (attempt + 1))
        assert order_api_response is not None, "订单搜索只读重放没有返回响应"
        order_response = ReplayedOrderSearchResponse(order_api_response, request_payload)
        if order_response.status in (401, 403):
            raise PermissionError("订单搜索权限不足")
        if order_response.status != 200:
            raise OSError(f"订单搜索HTTP状态异常: {order_response.status}")
        try:
            order_payload = order_response.json()
        except PlaywrightError as exc:
            raise ResponseShapeError("订单搜索响应无法解析") from exc
        if not isinstance(order_payload, dict):
            raise ResponseShapeError("订单搜索响应结构异常")
        if order_payload.get("code") in (401, "401", 403, "403"):
            raise PermissionError("订单搜索权限不足")
        if order_payload.get("code") not in (200, "200"):
            raise OSError("订单搜索响应不可用")
        rows, _ = extract_page(order_payload)
        order_numbers = list(dict.fromkeys(key for row in rows if (key := order_identity(row)) is not None))
        if not order_numbers:
            return order_response, None
        api_root = browser_response.url.split("/oms-admin/", maxsplit=1)[0]
        try:
            item_response = self.page.context.request.post(
                f"{api_root}/oms-admin/sales/orderItem/queryAllList",
                data={"orderNoList": order_numbers},
                headers=request_headers,
                timeout=60000,
            )
        except PlaywrightError as exc:
            raise OSError("订单明细只读查询失败") from exc
        # The caller records unavailable or unauthorized detail evidence separately.
        return order_response, item_response

    @staticmethod
    def fixed_condition(response) -> dict[str, str]:
        body = response.request_payload
        conditions = body.get("fixedClassId", []) if isinstance(body, dict) else []
        assert len(conditions) == 1, f"预期仅提交一个固定分类，实际: {conditions}"
        return conditions[0]

    def search_button(self) -> Locator:
        return self.page.get_by_role("button", name="搜索", exact=True).first
