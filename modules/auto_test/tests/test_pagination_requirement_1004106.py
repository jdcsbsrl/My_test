"""Read-only pagination regression for requirement 1004106."""

from __future__ import annotations

import hashlib
import json
import re
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import Error as PlaywrightError, Page, expect

from modules.auto_test.core.config_manager import ConfigManager

PAGE_SIZES = (20, 100, 300, 500, 1000, 2000)
PAGE_SIZE_OPTIONS = PAGE_SIZES
_SIZE_PATTERN = re.compile(r"(?<!\d)(2000|1000|500|300|100|20)(?!\d)")


def _size_control(page: Page):
    control = page.locator(".el-pagination__sizes:visible").first
    expect(control).to_be_visible(timeout=30000)
    return control


def _selected_size(control) -> int:
    selected = control.locator(".el-select__selected-item:visible").first
    candidates = [control.inner_text(), control.text_content() or ""]
    if selected.count():
        candidates.extend([selected.inner_text(), selected.text_content() or ""])
    for input_element in control.locator("input:visible").all():
        try:
            candidates.extend([input_element.input_value(), input_element.get_attribute("aria-label") or ""])
        except Exception:
            continue
    for text in candidates:
        match = _SIZE_PATTERN.search(text)
        if match:
            return int(match.group(1))
    diagnostics = control.evaluate("""element => ({
            html: element.innerHTML,
            inputs: [...element.querySelectorAll('input')].map(input => ({
                value: input.value,
                ariaLabel: input.getAttribute('aria-label'),
                placeholder: input.placeholder,
            })),
        })""")
    raise AssertionError(f"无法从分页选择器读取当前每页条数: {diagnostics!r}")


def _option_sizes(page: Page, control) -> list[int]:
    native_select = control.locator("select:visible").first
    if native_select.count():
        labels = native_select.locator("option").all_inner_texts()
        values = []
        for label in labels:
            match = _SIZE_PATTERN.search(label)
            if match:
                values.append(int(match.group(1)))
        return values

    trigger = control.locator(".el-select__wrapper:visible").first
    if not trigger.count():
        trigger = control.locator(".el-select:visible").first
    assert trigger.count(), "分页每页条数下拉框缺少可操作控件"
    trigger.click()
    options = page.locator(".el-select-dropdown__item:visible")
    expect(options.first).to_be_visible(timeout=10000)
    labels = options.all_inner_texts()
    page.keyboard.press("Escape")
    expect(options.first).not_to_be_visible(timeout=10000)
    values = []
    for label in labels:
        match = _SIZE_PATTERN.search(label)
        if match:
            values.append(int(match.group(1)))
    return values


def _request_field(request, field: str) -> int | None:
    payload = None
    try:
        payload = request.post_data_json
    except Exception:
        try:
            payload = request.url
        except Exception:
            return None

    if isinstance(payload, str):
        try:
            pairs = parse_qs(urlsplit(payload).query)
            values = pairs.get(field) or []
            return int(values[0]) if values else None
        except Exception:
            return None
    if isinstance(payload, dict):
        if field in payload:
            try:
                return int(payload[field])
            except (TypeError, ValueError):
                return None
        for value in payload.values():
            if isinstance(value, dict):
                found = _request_field_from_mapping(value, field)
                if found is not None:
                    return found
    try:
        values = parse_qs(urlsplit(request.url).query).get(field) or []
        return int(values[0]) if values else None
    except Exception:
        return None


def _request_field_from_mapping(payload: dict, field: str) -> int | None:
    if field in payload:
        try:
            return int(payload[field])
        except (TypeError, ValueError):
            return None
    for value in payload.values():
        if isinstance(value, dict):
            found = _request_field_from_mapping(value, field)
            if found is not None:
                return found
    return None


def _response_rows(payload) -> list | None:
    if isinstance(payload, dict):
        for key in ("rows", "records", "list", "items", "dataList"):
            value = payload.get(key)
            if isinstance(value, list):
                return value
        for value in payload.values():
            if isinstance(value, list):
                return value
            found = _response_rows(value)
            if found is not None:
                return found
    elif isinstance(payload, list):
        return payload
    return None


def _response_rows_count(payload) -> int | None:
    rows = _response_rows(payload)
    return len(rows) if rows is not None else None


def _response_total(payload) -> int | None:
    if isinstance(payload, dict):
        for key in ("total", "totalCount", "totalRows", "recordsTotal"):
            value = payload.get(key)
            if isinstance(value, (int, float)) or (isinstance(value, str) and value.isdigit()):
                return int(value)
        for value in payload.values():
            found = _response_total(value)
            if found is not None:
                return found
    return None


def _response_summary(response, unique_key_field: str | None = None) -> dict:
    parse_error = None
    try:
        payload = response.json()
    except Exception as exc:
        payload = None
        parse_error = type(exc).__name__
    rows = _response_rows(payload) if payload is not None else None
    row_fingerprint = None
    identity_fingerprints = None
    if rows is not None:
        canonical_rows = json.dumps(rows, ensure_ascii=False, sort_keys=True, default=str)
        row_fingerprint = hashlib.sha256(canonical_rows.encode("utf-8")).hexdigest()
        if unique_key_field:
            identities = [row.get(unique_key_field) for row in rows]
            if all(value not in (None, "") for value in identities):
                identity_fingerprints = [hashlib.sha256(str(value).encode("utf-8")).hexdigest() for value in identities]
    summary = {
        "url_path": urlsplit(response.url).path,
        "status": response.status,
        "content_type": response.headers.get("content-type", ""),
        "business_code": payload.get("code") if isinstance(payload, dict) else None,
        "page_size": _request_field(response.request, "pageSize"),
        "page_num": _request_field(response.request, "pageNum"),
        "rows": _response_rows_count(payload),
        "rows_fingerprint": row_fingerprint,
        "identity_fingerprints": identity_fingerprints,
        "total": _response_total(payload),
    }
    if parse_error:
        summary["response_parse_error"] = parse_error
    return summary


def _browser_response_summary(page: Page, response, unique_key_field: str | None = None) -> dict:
    """Recover an evicted browser body using the same authenticated read-only query."""
    try:
        payload = response.json()
    except PlaywrightError as exc:
        original = _response_summary(response, unique_key_field)
        request = response.request
        target, origin = urlsplit(response.url), urlsplit(page.url)
        allowed = target.path.endswith(("/sales/order/batchListNew", "/selectExceptionNew"))
        if (
            "evicted" not in str(exc).lower()
            or request.method != "POST"
            or target.scheme not in ("http", "https")
            or (target.scheme, target.netloc) != (origin.scheme, origin.netloc)
            or not allowed
            or not request.post_data
        ):
            return original
        headers = {k: v for k, v in request.all_headers().items() if k.lower() not in ("host", "content-length")}
        try:
            replay = page.context.request.post(
                response.url, data=request.post_data, headers=headers, max_redirects=0, timeout=60000
            )
            try:
                if replay.status != 200:
                    return original
                payload = replay.json()
                if (
                    not isinstance(payload, dict)
                    or isinstance(payload.get("code"), bool)
                    or payload.get("code") not in (0, "0", 200, "200")
                ):
                    return original
            finally:
                replay.dispose()
        except (PlaywrightError, ValueError):
            return original
        source = "read_only_replay"
    else:
        source = "browser_response"

    class CapturedBody:
        def __getattr__(self, name):
            return getattr(response, name)

        def json(self):
            return payload

    summary = _response_summary(CapturedBody(), unique_key_field)
    summary["body_source"] = source
    return summary


def _row_count_checkpoint_result(row_count_failures: list[str], partial_evidence: list[int]) -> tuple[str, str | None]:
    if row_count_failures:
        details = list(row_count_failures)
        if partial_evidence:
            details.append(f"Rows could not be parsed for page sizes {sorted(set(partial_evidence))}.")
        return "FAIL", "; ".join(details)
    if partial_evidence:
        return "PARTIAL", f"Response row counts could not be parsed for page sizes {sorted(set(partial_evidence))}."
    return "PASS", None


def _full_page_2000_checkpoint_result(baseline_total: int, response: dict | None) -> tuple[str, str | None]:
    if baseline_total < 2000:
        return "DATA_NOT_READY", f"Only {baseline_total} matching rows; 2000 are required for a full page."
    if response is None or response.get("rows") is None:
        parse_error = response.get("response_parse_error") if response else None
        if parse_error:
            detail = f"Response parsing failed: {parse_error}."
        else:
            detail = "No usable response row-count evidence was captured."
        return "PARTIAL", detail
    if response["rows"] != 2000:
        return "FAIL", f"A complete 2000-row page was expected; observed {response['rows']} rows."
    return "PASS", None


def _is_pagination_response(response, *, size: int, endpoint_fragment: str, page_num: int | None = None) -> bool:
    request = response.request
    if endpoint_fragment not in response.url:
        return False
    if _request_field(request, "pageSize") != size:
        return False
    if page_num is not None and _request_field(request, "pageNum") != page_num:
        return False
    return True


def _select_size(
    page: Page,
    control,
    size: int,
    *,
    endpoint_fragment: str,
    unique_key_field: str | None = None,
) -> dict | None:
    if _selected_size(control) == size:
        return None

    observed_responses: list[dict] = []
    observed_requests: list[dict] = []

    def capture_endpoint_request(request) -> None:
        if endpoint_fragment not in request.url:
            return
        observed_requests.append(
            {
                "method": request.method,
                "page_size": _request_field(request, "pageSize"),
                "page_num": _request_field(request, "pageNum"),
            }
        )

    def capture_endpoint_response(response) -> None:
        if endpoint_fragment not in response.url:
            return
        observed_responses.append(
            {
                "url_path": urlsplit(response.url).path,
                "status": response.status,
                "content_type": response.headers.get("content-type", ""),
                "page_size": _request_field(response.request, "pageSize"),
                "page_num": _request_field(response.request, "pageNum"),
            }
        )

    page.on("request", capture_endpoint_request)
    page.on("response", capture_endpoint_response)
    try:
        native_select = control.locator("select:visible").first
        if native_select.count():
            option = native_select.locator("option").filter(has_text=_SIZE_PATTERN).all()
            matching = next(
                (
                    item
                    for item in option
                    if (match := _SIZE_PATTERN.search(item.inner_text())) and int(match.group(1)) == size
                ),
                None,
            )
            assert matching is not None, f"下拉框缺少每页 {size} 条选项"
            with page.expect_response(
                lambda response: _is_pagination_response(response, size=size, endpoint_fragment=endpoint_fragment),
                timeout=90000,
            ) as response_info:
                native_select.select_option(matching.get_attribute("value"))
        else:
            trigger = control.locator(".el-select__wrapper:visible").first
            if not trigger.count():
                trigger = control.locator(".el-select:visible").first
            choices = page.locator(".el-select-dropdown__item:visible")
            if not choices.count():
                trigger.click()
            expect(choices.first).to_be_visible(timeout=10000)
            labels = choices.all_inner_texts()
            match = next(
                (
                    index
                    for index, label in enumerate(labels)
                    if (found := _SIZE_PATTERN.search(label)) and int(found.group(1)) == size
                ),
                None,
            )
            assert match is not None, f"下拉框缺少每页 {size} 条选项；当前可见选项: {labels!r}"
            with page.expect_response(
                lambda response: _is_pagination_response(response, size=size, endpoint_fragment=endpoint_fragment),
                timeout=90000,
            ) as response_info:
                choices.nth(match).click()
            expect(choices.first).not_to_be_visible(timeout=10000)
    except Exception as exc:
        raise TimeoutError(
            f"切换每页 {size} 条未观察到匹配的列表响应；selected_size={_selected_size(control)}, "
            f"endpoint_requests={observed_requests[-5:]}, endpoint_responses={observed_responses[-5:]}"
        ) from exc
    finally:
        page.remove_listener("request", capture_endpoint_request)
        page.remove_listener("response", capture_endpoint_response)

    # Read the browser response before waiting for the UI to settle. Large
    # responses can be evicted from Playwright's browser response cache.
    response_summary = _browser_response_summary(page, response_info.value, unique_key_field)
    expect(control).to_contain_text(_SIZE_PATTERN, timeout=30000)
    assert _selected_size(control) == size, f"分页选择器没有切换为每页 {size} 条"
    return response_summary


def _total_count(page: Page) -> int:
    total = page.locator(".el-pagination__total:visible").first
    expect(total).to_be_visible(timeout=10000)
    text = total.inner_text()
    match = re.search(r"([\d,]+)", text)
    assert match, f"无法读取分页总数: {text!r}"
    return int(match.group(1).replace(",", ""))


def _visible_rows(page: Page) -> list[str]:
    if page.locator(".el-table__empty-block:visible").count():
        return []
    selectors = (
        ".el-table__body-wrapper:visible tbody tr.el-table__row:visible",
        ".el-table__body-wrapper:visible tbody tr:visible",
        ".ant-table-tbody:visible > tr:visible",
        ".order-block:visible",
    )
    for selector in selectors:
        rows = page.locator(selector)
        if rows.count():
            return [" ".join(row.inner_text().split()) for row in rows.all()]
    return []


def _active_page(pagination) -> str:
    active = pagination.locator(
        ".el-pager .number.is-active:visible, .el-pager li.is-active:visible, .el-pager li.active:visible"
    ).first
    if active.count():
        return active.inner_text().strip()
    return ""


def _next_button(pagination):
    button = pagination.locator(".btn-next:visible, button[aria-label='下一页']:visible").first
    expect(button).to_be_visible(timeout=10000)
    return button


def _previous_button(pagination):
    button = pagination.locator(".btn-prev:visible, button[aria-label='上一页']:visible").first
    expect(button).to_be_visible(timeout=10000)
    return button


def _record_checkpoint(
    recorder,
    checkpoint_id: str,
    status: str,
    reason: str | None = None,
    *,
    observation: dict | None = None,
    applicability_basis: str | None = None,
) -> None:
    values = {"evidence": f"pagination:{checkpoint_id}"}
    if reason:
        values["reason"] = reason
    if observation:
        values["observation"] = observation
    if applicability_basis:
        values["applicability_basis"] = applicability_basis
    recorder.record(checkpoint_id, status, **values)


def _verify_page_identity(first: dict | None, second: dict | None, total: int, size: int, field: str | None):
    if total <= size:
        return "NOT_APPLICABLE", "The selected size has no second page in this snapshot."
    if first is None or second is None:
        return "PARTIAL", "A page response is missing, so cross-page identity cannot be compared."
    if first.get("rows") is None or second.get("rows") is None:
        return "PARTIAL", "A page response body is unavailable, so identity cannot be compared."
    if field is None:
        first_fingerprint, second_fingerprint = first.get("rows_fingerprint"), second.get("rows_fingerprint")
        if first_fingerprint is not None and first_fingerprint == second_fingerprint:
            return "FAIL", "The first and second page contain identical response rows."
        return "PARTIAL", "No confirmed business unique-key field is available for overlap and omission checks."
    first_ids = first.get("identity_fingerprints")
    second_ids = second.get("identity_fingerprints")
    if first_ids is None or second_ids is None:
        return "PARTIAL", "The confirmed unique-key field is missing from one or more rows."
    if len(first_ids) != len(set(first_ids)) or len(second_ids) != len(set(second_ids)):
        return "FAIL", "A page contains duplicate values for the configured unique key."
    if set(first_ids) & set(second_ids):
        return "FAIL", "The first and second pages overlap on the configured unique key."
    observed = first_ids + second_ids
    if total <= 2 * size and len(set(observed)) != total:
        return "FAIL", "The available pages do not contain every unique record in the reported total."
    if total > 2 * size:
        return "PARTIAL", "Only the first two pages were compared against this larger snapshot."
    return "PASS", None


def _navigation_checkpoint_status(failures, first, second, *, total, size):
    if failures:
        return "FAIL"
    if first is None or first.get("rows") is None:
        return "PARTIAL"
    if total > size and (second is None or second.get("rows") is None):
        return "PARTIAL"
    return "PASS"


def _snapshot_evidence_status(changes, responses):
    if changes or any(response.get("total") is None for response in responses):
        return "PARTIAL"
    return "PASS"


def _verify_navigation(page, control, size, baseline_total, endpoint_fragment, unique_key_field, response_by_size):
    failures = []
    first_response = _select_size(
        page,
        control,
        size,
        endpoint_fragment=endpoint_fragment,
        unique_key_field=unique_key_field,
    )
    first_response = first_response or response_by_size.get(size)
    if first_response is None:
        return first_response, None, [f"每页{size}条缺少第一页响应"]
    pagination = page.locator(".el-pagination:visible").first
    next_button = _next_button(pagination)
    previous_button = _previous_button(pagination)
    second_response = None
    if not previous_button.is_disabled():
        failures.append(f"每页{size}条位于第一页时上一页按钮未禁用")
    if baseline_total > size:
        if next_button.is_disabled():
            failures.append(f"总数大于{size}时下一页按钮被禁用")
        else:
            with page.expect_response(
                lambda response: _is_pagination_response(
                    response, size=size, page_num=2, endpoint_fragment=endpoint_fragment
                ),
                timeout=30000,
            ) as second_response_info:
                next_button.click()
            second_response = _browser_response_summary(page, second_response_info.value, unique_key_field)
            active_page = pagination.locator(
                ".el-pager .number.is-active:visible, .el-pager li.is-active:visible, .el-pager li.active:visible"
            ).first
            expect(active_page).to_have_text("2", timeout=30000)
            expected_rows = min(size, baseline_total - size)
            if second_response["rows"] is not None and second_response["rows"] != expected_rows:
                failures.append(f"每页{size}条的第二页应含{expected_rows}行，实际{second_response['rows']}行")
            if previous_button.is_disabled():
                failures.append(f"每页{size}条进入第二页后上一页按钮仍被禁用")
            with page.expect_response(
                lambda response: _is_pagination_response(
                    response, size=size, page_num=1, endpoint_fragment=endpoint_fragment
                ),
                timeout=30000,
            ) as first_response_info:
                previous_button.click()
            first_response = _browser_response_summary(page, first_response_info.value, unique_key_field)
            expect(active_page).to_have_text("1", timeout=30000)
            if first_response["rows"] is not None and first_response["rows"] != min(size, baseline_total):
                failures.append(f"每页{size}条返回第一页行数与总数不符")
            if not previous_button.is_disabled():
                failures.append(f"每页{size}条返回第一页后上一页按钮未禁用")
    elif not next_button.is_disabled():
        failures.append(f"总数不超过{size}时下一页按钮未禁用")
    return first_response, second_response, failures


def _verify_page(
    page: Page,
    config,
    route_name: str,
    route: str,
    endpoint_fragment: str,
    expected_initial_size: int | None,
    checkpoints,
    unique_key_field: str | None = None,
) -> None:
    base = config.base_url.rstrip("/")
    if base.endswith("/index"):
        base = base[: -len("/index")]
    with page.expect_response(
        lambda response: endpoint_fragment in response.url and _request_field(response.request, "pageSize") is not None,
        timeout=30000,
    ) as initial_response_info:
        page.goto(f"{base}/{route}", wait_until="domcontentloaded")
    initial_response = _browser_response_summary(page, initial_response_info.value, unique_key_field)
    control = _size_control(page)
    initial_size = _selected_size(control)
    failures: list[str] = []
    partial_evidence: list[int] = []
    row_count_failures: list[str] = []
    request_failures: list[str] = []
    request_unknown: list[str] = []
    total_failures: list[str] = []
    if expected_initial_size is not None and initial_size != expected_initial_size:
        failures.append(f"默认每页条数应为{expected_initial_size}，实际为{initial_size}")
    elif expected_initial_size is None and initial_size not in PAGE_SIZE_OPTIONS:
        failures.append(f"记忆的每页条数{initial_size}不在支持选项{list(PAGE_SIZE_OPTIONS)}中")
    available_sizes = _option_sizes(page, control)
    if available_sizes != list(PAGE_SIZE_OPTIONS):
        failures.append(f"分页选项应为{list(PAGE_SIZE_OPTIONS)}，实际为{available_sizes}")
    baseline_total = _total_count(page)
    response_by_size = {initial_response["page_size"]: initial_response}
    observations = []
    try:
        for size in PAGE_SIZES:
            try:
                response = _select_size(
                    page,
                    control,
                    size,
                    endpoint_fragment=endpoint_fragment,
                    unique_key_field=unique_key_field,
                )
            except Exception as exc:
                failures.append(f"选择每页{size}条失败: {type(exc).__name__}: {exc}")
                continue
            if response is not None:
                response_by_size[size] = response
            response = response or response_by_size.get(size)
            if response is None:
                failures.append(f"每页{size}条缺少对应的列表响应")
                request_failures.append(f"每页{size}条缺少对应请求")
                row_count_failures.append(f"每页{size}条缺少可核对响应")
                continue
            if response["page_size"] != size or response["page_num"] not in (None, 1):
                request_failures.append(
                    f"每页{size}条应以 pageSize={size}, pageNum=1 请求，"
                    f"实际为 pageSize={response['page_size']}, pageNum={response['page_num']}"
                )
            elif response["page_num"] is None:
                request_unknown.append(f"每页{size}条请求未显式提供 pageNum")
            if response["status"] != 200:
                failures.append(f"每页{size}条列表请求 HTTP 状态异常: {response['status']}")
            business_code = response.get("business_code")
            if business_code is not None and business_code not in (0, "0", 200, "200"):
                failures.append(f"每页{size}条列表请求业务码异常: {business_code}")
            total = _total_count(page)
            if total != baseline_total:
                issue = f"切换到每页{size}条后总数变化: {baseline_total} -> {total}"
                total_failures.append(issue)
            response_rows = response["rows"]
            response_total = response["total"] if response["total"] is not None else total
            if response_rows is None and response.get("response_parse_error"):
                if not _visible_rows(page):
                    issue = f"每页{size}条响应体无法解析且列表没有可见记录: {response}"
                    failures.append(issue)
                    row_count_failures.append(issue)
                else:
                    partial_evidence.append(size)
                    print(
                        f"{route_name}: pageSize={size} returned HTTP 200; "
                        "large response body was not parsed by Playwright; rendered rows are visible but the "
                        "complete response row count remains unverified"
                    )
            elif response_rows is None:
                issue = f"每页{size}条列表响应未包含可核对的行: {response}"
                failures.append(issue)
                row_count_failures.append(issue)
            else:
                expected_rows = min(size, response_total)
                if response_rows != expected_rows:
                    issue = (
                        f"每页{size}条的列表响应应含{expected_rows}行，实际{response_rows}行，"
                        f"响应总数{response_total}，页面总数{total}"
                    )
                    failures.append(issue)
                    row_count_failures.append(issue)
            if response["total"] is not None and response_total != total:
                issue = f"每页{size}条时页面总数{total}与列表响应总数{response_total}不一致"
                total_failures.append(issue)
            observations.append(response)

        first20, second20, navigation20 = _verify_navigation(
            page, control, 20, baseline_total, endpoint_fragment, unique_key_field, response_by_size
        )
        failures.extend(navigation20)
        first2000, second2000, navigation2000 = _verify_navigation(
            page, control, 2000, baseline_total, endpoint_fragment, unique_key_field, response_by_size
        )
        failures.extend(navigation2000)
    finally:
        try:
            if _selected_size(control) != initial_size:
                _select_size(
                    page,
                    control,
                    initial_size,
                    endpoint_fragment=endpoint_fragment,
                    unique_key_field=unique_key_field,
                )
        except Exception as exc:
            failures.append(f"恢复初始每页条数{initial_size}失败: {type(exc).__name__}")

    options_ok = available_sizes == list(PAGE_SIZE_OPTIONS)
    if options_ok:
        _record_checkpoint(
            checkpoints,
            "PAGE_SIZE_OPTIONS",
            "PASS",
            observation={"available_sizes": ",".join(map(str, available_sizes))},
        )
    else:
        _record_checkpoint(
            checkpoints,
            "PAGE_SIZE_OPTIONS",
            "FAIL",
            f"Observed options: {available_sizes}",
            observation={"available_sizes": ",".join(map(str, available_sizes)) or "none"},
        )

    request_ok = (
        all(response_by_size.get(size, {}).get("page_size") == size for size in PAGE_SIZES) and not request_failures
    )
    if not request_ok:
        _record_checkpoint(
            checkpoints,
            "PAGE_SIZE_REQUESTS",
            "FAIL",
            "; ".join(request_failures or ["One or more page-size requests were not observed."]),
            observation={
                "observed_sizes": ",".join(map(str, sorted(response_by_size))) or "none",
                "request_failures": len(request_failures),
                "unknown_page_numbers": len(request_unknown),
            },
        )
    elif request_unknown:
        _record_checkpoint(
            checkpoints,
            "PAGE_SIZE_REQUESTS",
            "PARTIAL",
            "; ".join(request_unknown),
            observation={
                "observed_sizes": ",".join(map(str, sorted(response_by_size))) or "none",
                "request_failures": 0,
                "unknown_page_numbers": len(request_unknown),
            },
        )
    else:
        _record_checkpoint(
            checkpoints,
            "PAGE_SIZE_REQUESTS",
            "PASS",
            observation={
                "observed_sizes": ",".join(map(str, sorted(response_by_size))),
                "request_failures": 0,
                "unknown_page_numbers": 0,
            },
        )

    row_count_status, row_count_reason = _row_count_checkpoint_result(row_count_failures, partial_evidence)
    row_counts = {
        str(size): response_by_size.get(size, {}).get("rows") for size in PAGE_SIZES if size in response_by_size
    }
    _record_checkpoint(
        checkpoints,
        "PAGE_ROW_COUNTS",
        row_count_status,
        row_count_reason,
        observation={
            "observed_counts": ",".join(
                f"{size}:{count if count is not None else 'unparsed'}" for size, count in row_counts.items()
            )
            or "none",
            "partial_sizes": ",".join(map(str, sorted(set(partial_evidence)))) or "none",
            "read_only_replay_sizes": ",".join(
                str(size)
                for size, response in sorted(response_by_size.items())
                if response.get("body_source") == "read_only_replay"
            )
            or "none",
            "failure_count": len(row_count_failures),
        },
    )
    snapshot_status = _snapshot_evidence_status(total_failures, response_by_size.values())
    _record_checkpoint(
        checkpoints,
        "PAGE_TOTAL_STABLE",
        snapshot_status,
        "; ".join(total_failures)
        or ("One or more response totals could not be read." if snapshot_status == "PARTIAL" else None),
        observation={
            "baseline_total": baseline_total,
            "observed_totals": ",".join(
                f"{size}:{response.get('total') if response.get('total') is not None else 'unparsed'}"
                for size, response in sorted(response_by_size.items())
            )
            or "none",
            "snapshot_change_count": len(total_failures),
        },
    )
    navigation20_status = _navigation_checkpoint_status(navigation20, first20, second20, total=baseline_total, size=20)
    _record_checkpoint(
        checkpoints,
        "PAGE_NAVIGATION_20",
        navigation20_status,
        "; ".join(navigation20)
        or ("Page response evidence is unavailable." if navigation20_status == "PARTIAL" else None),
        observation={
            "first_rows": first20.get("rows") if first20 else None,
            "second_rows": second20.get("rows") if second20 else None,
            "failure_count": len(navigation20),
        },
    )
    navigation2000_status = _navigation_checkpoint_status(
        navigation2000, first2000, second2000, total=baseline_total, size=2000
    )
    _record_checkpoint(
        checkpoints,
        "PAGE_NAVIGATION_2000",
        navigation2000_status,
        "; ".join(navigation2000)
        or ("Page response evidence is unavailable." if navigation2000_status == "PARTIAL" else None),
        observation={
            "first_rows": first2000.get("rows") if first2000 else None,
            "second_rows": second2000.get("rows") if second2000 else None,
            "failure_count": len(navigation2000),
        },
    )
    for checkpoint_id, first_page, second_page, size in (
        ("PAGE_IDENTITY_20", first20, second20, 20),
        ("PAGE_IDENTITY_2000", first2000, second2000, 2000),
    ):
        identity_status, identity_reason = _verify_page_identity(
            first_page, second_page, baseline_total, size, unique_key_field
        )
        first_ids = first_page.get("identity_fingerprints") if first_page else None
        second_ids = second_page.get("identity_fingerprints") if second_page else None
        overlap_count = len(set(first_ids or ()) & set(second_ids or ()))
        _record_checkpoint(
            checkpoints,
            checkpoint_id,
            identity_status,
            identity_reason,
            observation={
                "page_size": size,
                "baseline_total": baseline_total,
                "first_key_count": len(first_ids) if first_ids is not None else None,
                "second_key_count": len(second_ids) if second_ids is not None else None,
                "overlap_count": overlap_count,
            },
            applicability_basis=(
                f"pagination:total-not-over-page-size:{baseline_total}:{size}"
                if identity_status == "NOT_APPLICABLE"
                else None
            ),
        )

    response2000 = response_by_size.get(2000)
    full_page_status, full_page_reason = _full_page_2000_checkpoint_result(baseline_total, response2000)
    parse_error = response2000.get("response_parse_error") if response2000 else None
    observed_full_rows = response2000.get("rows") if response2000 else None
    _record_checkpoint(
        checkpoints,
        "PAGE_SIZE_2000_FULL",
        full_page_status,
        full_page_reason,
        observation={
            "baseline_total": baseline_total,
            "observed_rows": observed_full_rows,
            "parse_error": parse_error or "none",
        },
    )
    if full_page_status == "DATA_NOT_READY":
        print(
            f"{route_name}: DATA_NOT_READY for the full pageSize=2000 checkpoint; "
            f"the remaining independent checks ran with total={baseline_total}"
        )
    elif full_page_status == "FAIL":
        failures.append("每页2000条且总数不少于2000时，响应未返回完整2000行")

    _record_checkpoint(
        checkpoints,
        "EXISTING_ASSERTIONS",
        "FAIL" if failures else "PARTIAL" if total_failures or partial_evidence else "PASS",
        "; ".join(failures or total_failures)
        or ("Some response evidence is unavailable." if partial_evidence else None),
        observation={"assertion_failure_count": len(failures)},
    )

    print(
        f"{route_name}: initial={initial_size}, total={baseline_total}, sizes={list(PAGE_SIZES)}, "
        f"responses={observations}, failures={failures}, partial={partial_evidence}"
    )
    assert not failures, "; ".join(failures)


@pytest.fixture
def pagination_logged_in_page(request: pytest.FixtureRequest, config_manager: ConfigManager) -> Page:
    """Reuse the shared login fixture, but only after confirming this is test."""

    if config_manager.env != "test":
        pytest.skip("需求1004106仅允许在 test 环境执行；保留当前 pytest 环境配置")
    return request.getfixturevalue("logged_in_page")


def _run_page_pagination(
    page: Page,
    config: ConfigManager,
    route_name: str,
    route: str,
    endpoint_fragment: str,
    expected_initial_size: int | None,
    checkpoints,
    unique_key_field: str | None = None,
) -> None:
    _verify_page(
        page,
        config,
        route_name,
        route,
        endpoint_fragment,
        expected_initial_size,
        checkpoints,
        unique_key_field,
    )


@pytest.mark.ui
@pytest.mark.regression
@pytest.mark.p0
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S01")
@pytest.mark.checkpoint("PAGE_SIZE_OPTIONS")
@pytest.mark.checkpoint("PAGE_SIZE_REQUESTS")
@pytest.mark.checkpoint("PAGE_ROW_COUNTS")
@pytest.mark.checkpoint("PAGE_TOTAL_STABLE")
@pytest.mark.checkpoint("PAGE_NAVIGATION_20")
@pytest.mark.checkpoint("PAGE_NAVIGATION_2000")
@pytest.mark.checkpoint("PAGE_IDENTITY_20")
@pytest.mark.checkpoint("PAGE_IDENTITY_2000")
@pytest.mark.checkpoint("PAGE_SIZE_2000_FULL")
@pytest.mark.checkpoint("EXISTING_ASSERTIONS")
def test_sales_order_pagination(
    pagination_logged_in_page: Page,
    config_manager: ConfigManager,
    execution_checkpoints,
) -> None:
    _run_page_pagination(
        pagination_logged_in_page,
        config_manager,
        "销售订单",
        "sales/order/saleOrder",
        "batchListNew",
        None,
        execution_checkpoints,
    )


@pytest.mark.ui
@pytest.mark.regression
@pytest.mark.p0
@pytest.mark.requirement("1004106")
@pytest.mark.scenario_id("1004106:S02")
@pytest.mark.checkpoint("PAGE_SIZE_OPTIONS")
@pytest.mark.checkpoint("PAGE_SIZE_REQUESTS")
@pytest.mark.checkpoint("PAGE_ROW_COUNTS")
@pytest.mark.checkpoint("PAGE_TOTAL_STABLE")
@pytest.mark.checkpoint("PAGE_NAVIGATION_20")
@pytest.mark.checkpoint("PAGE_NAVIGATION_2000")
@pytest.mark.checkpoint("PAGE_IDENTITY_20")
@pytest.mark.checkpoint("PAGE_IDENTITY_2000")
@pytest.mark.checkpoint("PAGE_SIZE_2000_FULL")
@pytest.mark.checkpoint("EXISTING_ASSERTIONS")
def test_platform_exception_pagination(
    pagination_logged_in_page: Page,
    config_manager: ConfigManager,
    execution_checkpoints,
) -> None:
    _run_page_pagination(
        pagination_logged_in_page,
        config_manager,
        "同步平台异常",
        "sales/exception/platException",
        "selectExceptionNew",
        20,
        execution_checkpoints,
    )
