"""End-to-end export, task-file, and role-scope checks for requirement 1003869."""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

import allure
import pytest
from openpyxl import load_workbook

from modules.auto_test.core.secret_provider import get_secret
from modules.auto_test.pages.export_task_page import ExportTaskPage
from modules.auto_test.pages.login_page import LoginPage
from modules.trae_test.utils.runtime_paths import runtime_dir

TEST_ORIGIN = "https://erptest.dayoneerp.com"
SALES_REPORT_PATH = "/oms-ui/sales/salesReport/salesOrderReport"
PRODUCT_REPORT_PATH = "/oms-ui/product/productReport/salesVolume"
TASK_LIST_PATH = "/system/tool/exportTask"
REPORT_RESPONSE_TIMEOUT_MS = 60_000
DOWNLOAD_TIMEOUT_MS = 120_000
SALES_METRICS = ("订单数", "应收货款", "额外应收", "采购成本", "运费", "杂费", "退款", "利润")
PRODUCT_METRICS = ("销量", "订单数")
PRODUCT_QUERY_ENDPOINTS = {
    "SKU维度": "queryOmsInventoryNew",
    "店铺维度": "queryStoreSalesDimensionReport",
    "发货仓库维度": "queryWarehouseSalesDimensionReport",
    "国家维度": "queryCountrySalesDimensionReport",
    "类目维度": "queryCategorySalesDimensionReport",
}


@pytest.fixture
def administrator_ui_page(browser, config_manager):
    """Log in with the configured TEST administrator in an isolated Playwright context."""
    assert config_manager.env == "test", f"Expected TEST, got {config_manager.env}"
    origin = urlsplit(config_manager.base_url)
    assert f"{origin.scheme}://{origin.netloc}" == TEST_ORIGIN, "The configured host is not the approved TEST host"
    username, password = get_secret("ADMIN_USERNAME"), get_secret("ADMIN_PASSWORD")
    assert username and password, "TEST administrator credentials are not configured"
    context = browser.new_context(accept_downloads=True)
    page = context.new_page()
    try:
        assert LoginPage(page).login(username, password), "Administrator login did not complete"
        yield page
    finally:
        context.close()


def _runtime_file(prefix: str) -> Path:
    return Path(runtime_dir("downloads")) / f"{prefix}_{datetime.now().strftime('%Y%m%d%H%M%S%f')}.xlsx"


def _open_tab(page, path: str, tab_name: str) -> None:
    page.goto(TEST_ORIGIN + path, wait_until="domcontentloaded", timeout=60_000)
    assert "/login" not in page.url.lower(), f"Unexpected login redirect while opening {tab_name}"
    tab = page.get_by_text(tab_name, exact=True).first
    tab.wait_for(state="visible", timeout=30_000)
    tab.click()
    page.wait_for_timeout(500)


def _search_product_dimension(page, tab_name: str):
    endpoint = PRODUCT_QUERY_ENDPOINTS[tab_name]
    with page.expect_response(
        lambda response: endpoint in urlsplit(response.url).path and response.request.method == "POST",
        timeout=REPORT_RESPONSE_TIMEOUT_MS,
    ) as response_event:
        page.get_by_role("button", name="搜索", exact=True).click()
    response = response_event.value
    assert response.status == 200, f"{tab_name} query returned HTTP {response.status}: {endpoint}"
    rows = page.locator(".virtual-pro-table__row:visible")
    rows.first.wait_for(state="visible", timeout=30_000)
    assert rows.count() > 0, "The selected 商品销量报表 dimension has no visible search results"
    return response


def _result_total(response) -> int | None:
    try:
        body = response.json()
    except Exception:
        return None
    candidates = [body]
    for key in ("data", "tableDataInfo", "result"):
        value = body.get(key) if isinstance(body, dict) else None
        if isinstance(value, dict):
            candidates.append(value)
            nested = value.get("tableDataInfo")
            if isinstance(nested, dict):
                candidates.append(nested)
    for candidate in candidates:
        value = candidate.get("total") if isinstance(candidate, dict) else None
        if isinstance(value, int):
            return value
    return None


def _search_sales_order_total(page) -> int:
    """Set the broad one-year range, search the visible order tab, and return its count."""
    date_inputs = page.locator("input.el-range-input:visible")
    assert date_inputs.count() >= 2, "销售报表未显示发货时间范围"
    date_inputs.nth(0).fill("2026-01-01")
    date_inputs.nth(1).fill("2026-12-31")
    page.keyboard.press("Escape")
    search_button = page.locator('button:visible:has-text("搜索"), button:visible:has-text("查询")').first
    search_button.wait_for(state="visible", timeout=10_000)
    with page.expect_response(
        lambda response: "statisticsByOrderList" in urlsplit(response.url).path and response.request.method == "POST",
        timeout=REPORT_RESPONSE_TIMEOUT_MS,
    ) as query_event:
        search_button.click()
    total = _result_total(query_event.value)
    assert total is not None, "按订单列表没有返回可核实的 total"
    return total


def _menu(page, option: str):
    page.get_by_role("button", name="导出", exact=True).first.click()
    menu = page.locator(".el-dropdown-menu:visible").first
    menu.wait_for(state="visible", timeout=10_000)
    items = [value.strip() for value in menu.locator(".el-dropdown-menu__item").all_text_contents() if value.strip()]
    assert option in items, {"requestedOption": option, "visibleOptions": items}
    return menu.get_by_text(option, exact=True)


def _download_export(page, *, key: str, endpoint: str, option: str | None = None) -> dict:
    """Click one visible export action and retain its Excel file under .runtime/downloads."""
    destination = _runtime_file(f"requirement_1003869_admin_{key}")
    action = _menu(page, option) if option else page.get_by_role("button", name="导出", exact=True).first
    with page.expect_response(
        lambda response: endpoint in urlsplit(response.url).path and response.request.method == "POST",
        timeout=DOWNLOAD_TIMEOUT_MS,
    ) as response_event:
        with page.expect_download(timeout=DOWNLOAD_TIMEOUT_MS) as download_event:
            action.click()
    response = response_event.value
    download = download_event.value
    content_type = response.headers.get("content-type", "")
    assert response.status == 200, f"{endpoint} returned HTTP {response.status}"
    download.save_as(str(destination))
    try:
        sheets = _read_workbook(destination)
    except Exception as exc:
        raise AssertionError(
            {
                "endpoint": endpoint,
                "contentType": content_type,
                "suggestedFilename": download.suggested_filename,
                "fileSize": destination.stat().st_size if destination.exists() else 0,
                "message": "The downloaded file could not be read as an Excel workbook",
                "parseError": f"{type(exc).__name__}: {exc}",
            }
        ) from exc
    assert sheets and any(sheet["rows"] for sheet in sheets), f"{option or endpoint} produced no Excel data rows"
    return {
        "file": destination,
        "suggestedFilename": download.suggested_filename,
        "contentType": content_type,
        "excelContentType": "spreadsheetml.sheet" in content_type.lower(),
        "sheets": sheets,
    }


def _assert_excel_content_types(*exports: dict) -> None:
    invalid = [
        {
            "file": str(export.get("file")),
            "contentType": export.get("contentType"),
            "suggestedFilename": export.get("suggestedFilename"),
        }
        for export in exports
        if not export.get("excelContentType")
    ]
    assert not invalid, {
        "message": "An Excel download did not return the required spreadsheet MIME type",
        "exports": invalid,
    }


def _read_workbook(path: Path) -> list[dict]:
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        output = []
        for worksheet in workbook.worksheets:
            iterator = worksheet.iter_rows(values_only=True)
            headers = [str(value or "").strip() for value in next(iterator, ())]
            rows = []
            for raw in iterator:
                if any(value not in (None, "") for value in raw):
                    rows.append(dict(zip(headers, raw)))
            output.append({"name": worksheet.title, "headers": headers, "rows": rows})
        return output
    finally:
        workbook.close()


def _decimal(value) -> Decimal:
    try:
        return Decimal(str(value or 0))
    except Exception:
        return Decimal(0)


def _field_total(rows: list[dict], group_fields: tuple[str, ...], metrics: tuple[str, ...]) -> dict:
    totals: dict[tuple[str, ...], dict[str, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
    for row in rows:
        key = tuple(str(row.get(field) or "").strip() for field in group_fields)
        for metric in metrics:
            totals[key][metric] += _decimal(row.get(metric))
    return {key: dict(values) for key, values in totals.items()}


def _assert_grouped_exports(
    base: dict,
    combo: dict,
    *,
    group_fields: tuple[str, ...],
    combination_fields: tuple[str, ...],
    metrics: tuple[str, ...],
    base_filter=None,
) -> None:
    base_rows = [row for row in base["rows"] if base_filter is None or base_filter(row)]
    combo_rows = combo["rows"]
    combo_keys = [tuple(str(row.get(field) or "").strip() for field in combination_fields) for row in combo_rows]
    assert len(combo_keys) == len(set(combo_keys)), f"Duplicate export rows for {combination_fields}"
    expected, actual = _field_total(base_rows, group_fields, metrics), _field_total(combo_rows, group_fields, metrics)
    assert set(actual) == set(expected), {
        "message": "The store-split export does not contain the same dimension groups as the single-dimension export",
        "missing": sorted(set(expected) - set(actual))[:10],
        "unexpected": sorted(set(actual) - set(expected))[:10],
    }
    differences = []
    for group in expected:
        for metric in metrics:
            if abs(expected[group][metric] - actual[group][metric]) > Decimal("0.01"):
                differences.append((group, metric, str(expected[group][metric]), str(actual[group][metric])))
    assert not differences, {"message": "Exported grouped totals differ", "examples": differences[:10]}


def _assert_product_stock_repeats_source_value(base: dict, combo: dict, group_fields: tuple[str, ...]) -> None:
    source = {}
    for row in base["rows"]:
        key = tuple(str(row.get(field) or "").strip() for field in group_fields)
        assert key not in source, {"duplicateSourceDimension": key}
        source[key] = _decimal(row.get("库存(汇总)"))
    differences = []
    for row in combo["rows"]:
        key = tuple(str(row.get(field) or "").strip() for field in group_fields)
        if key not in source or _decimal(row.get("库存(汇总)")) != source[key]:
            differences.append((key, str(source.get(key)), str(_decimal(row.get("库存(汇总)")))))
    assert not differences, {
        "message": "A store-split row does not carry the source dimension inventory value",
        "examples": differences[:10],
    }


def _assert_product_store_manager_column(sheet: dict) -> None:
    headers = sheet["headers"]
    assert "店铺" in headers and "店长" in headers, headers
    assert headers.index("店长") == headers.index("店铺") + 1, headers


def _workbook_signature(path: Path) -> tuple:
    sheets = _read_workbook(path)
    preserve_sheet_names = len(sheets) > 1
    signature = []
    for sheet in sheets:
        rows = Counter(tuple(_normal_value(row.get(header)) for header in sheet["headers"]) for row in sheet["rows"])
        name = sheet["name"] if preserve_sheet_names else None
        signature.append((name, tuple(sheet["headers"]), rows))
    return tuple(signature)


def _normal_value(value):
    if value in (None, ""):
        return None
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        return Decimal(str(value)).normalize()
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value).strip()


def _assert_workbooks_equal(direct_file: Path, task_file: Path) -> None:
    assert _workbook_signature(task_file) == _workbook_signature(direct_file), {
        "directFile": str(direct_file),
        "taskFile": str(task_file),
        "message": "The downloaded task workbook differs from the direct export with the same filters",
    }


def _task_response_rows(payload: dict) -> list[dict]:
    if not isinstance(payload, dict):
        return []
    if isinstance(payload.get("rows"), list):
        return payload["rows"]
    data = payload.get("data")
    if isinstance(data, dict) and isinstance(data.get("rows"), list):
        return data["rows"]
    return []


def _task_rows_for_export(
    payloads: list[dict], *, task_prefix: str, report_type: int, created_after: datetime
) -> list[dict]:
    matching = []
    for payload in payloads:
        for row in _task_response_rows(payload):
            if not str(row.get("taskName") or "").startswith(task_prefix):
                continue
            task_conditions = row.get("taskConditions") or "{}"
            if isinstance(task_conditions, str):
                try:
                    task_conditions = json.loads(task_conditions)
                except json.JSONDecodeError:
                    task_conditions = {}
            if str(task_conditions.get("exportReportType")) != str(report_type):
                continue
            try:
                created = datetime.strptime(str(row.get("createTime")), "%Y-%m-%d %H:%M:%S")
            except ValueError:
                continue
            if created >= created_after:
                matching.append(row)
    return matching


def _create_and_download_product_task(
    page,
    config_manager,
    *,
    option: str,
    task_prefix: str,
    report_type: int,
    direct_file: Path,
    output_key: str,
) -> dict:
    created_after = datetime.now() - timedelta(seconds=5)
    with page.expect_response(
        lambda response: "/base/exportTask" in urlsplit(response.url).path and response.request.method == "POST",
        timeout=REPORT_RESPONSE_TIMEOUT_MS,
    ) as create_event:
        _menu(page, option).click()
    response = create_event.value
    assert response.status == 200, f"{option} returned HTTP {response.status}"
    body = response.json()
    assert body.get("code") == 200, {"option": option, "response": body}
    request_body = response.request.post_data_json
    assert request_body.get("exportType") == "8" and request_body.get("taskType") == "1", request_body
    assert request_body.get("exportColumn") == "{}", request_body
    requested_task_name = str(request_body.get("taskName") or "").strip()
    assert requested_task_name, {"option": option, "message": "The create-task request omitted taskName"}
    task_prefix = requested_task_name
    conditions = json.loads(request_body.get("taskConditions") or "{}")
    assert conditions.get("exportReportType") == report_type, {
        "option": option,
        "expectedReportType": report_type,
        "taskConditions": conditions,
    }
    if report_type == 5:
        assert conditions.get("includeSkuDetail") == 1, conditions

    app_root = config_manager.base_url.rstrip("/").removesuffix("/index")
    task_page = page.context.new_page()
    task_lists = []

    def observe_task_list(list_response):
        if "/base/exportTask/list" in urlsplit(list_response.url).path:
            try:
                task_lists.append(list_response.json())
            except Exception:
                pass

    task_page.on("response", observe_task_list)
    try:
        task_page.goto(app_root + TASK_LIST_PATH, wait_until="domcontentloaded", timeout=60_000)
        task_ui = ExportTaskPage(task_page)
        search_input = task_page.locator('input[placeholder="请输入任务名称"]')
        search_button = task_page.locator('button:visible:has-text("搜索"), button:visible:has-text("查询")').first
        search_input.wait_for(state="visible", timeout=30_000)
        search_input.fill(task_prefix)
        with task_page.expect_response(
            lambda list_response: "/base/exportTask/list" in urlsplit(list_response.url).path,
            timeout=REPORT_RESPONSE_TIMEOUT_MS,
        ) as initial_list_event:
            search_button.click()
        try:
            task_lists.append(initial_list_event.value.json())
        except Exception:
            pass
        matching = _task_rows_for_export(
            task_lists,
            task_prefix=task_prefix,
            report_type=report_type,
            created_after=created_after,
        )
        assert matching, {
            "message": "No newly created task with the requested report type appeared in the task list",
            "taskPrefix": task_prefix,
            "reportType": report_type,
            "observedTasks": [
                {
                    "taskName": row.get("taskName"),
                    "createTime": row.get("createTime"),
                    "status": row.get("status"),
                }
                for payload in task_lists
                for row in _task_response_rows(payload)
            ][:20],
        }
        task_row = max(matching, key=lambda row: str(row.get("createTime") or ""))
        exact_task_name = str(task_row.get("taskName") or "")
        assert exact_task_name, {"message": "The newly created task has no task name", "task": task_row}
        # Match the newly created task's full name so an older successful task with the
        # same dimension prefix cannot satisfy the wait for this run.
        task_ui.wait_for_success(exact_task_name, timeout_ms=300_000)
        refreshed = _task_rows_for_export(
            task_lists,
            task_prefix=task_prefix,
            report_type=report_type,
            created_after=created_after,
        )
        task_row = next((row for row in reversed(refreshed) if str(row.get("taskName")) == exact_task_name), task_row)
        assert str(task_row.get("status")) == "1" and task_row.get("fileUrl"), {
            "taskName": task_row.get("taskName"),
            "status": task_row.get("status"),
        }
        destination = _runtime_file(f"requirement_1003869_admin_{output_key}")
        downloaded = task_ui.download(exact_task_name, destination)
    finally:
        task_page.close()
    _assert_workbooks_equal(direct_file, downloaded)
    return {
        "taskName": task_row["taskName"],
        "taskId": task_row.get("id"),
        "reportType": report_type,
        "file": downloaded,
        "status": task_row.get("status"),
    }


def _sales_direct_pair(
    page,
    *,
    tab: str,
    single_option: str,
    combo_option: str,
    single_endpoint: str,
    combo_endpoint: str,
    key: str,
    group_fields: tuple[str, ...],
    combo_fields: tuple[str, ...],
):
    _open_tab(page, SALES_REPORT_PATH, tab)
    single = _download_export(page, key=f"sales_{key}_single", endpoint=single_endpoint, option=single_option)
    combo = _download_export(page, key=f"sales_{key}_store", endpoint=combo_endpoint, option=combo_option)
    base_sheet, combo_sheet = single["sheets"][0], combo["sheets"][0]
    _assert_grouped_exports(
        base_sheet, combo_sheet, group_fields=group_fields, combination_fields=combo_fields, metrics=SALES_METRICS
    )
    assert combo["suggestedFilename"].endswith(".xlsx")
    assert re.search(r"_\d{14}\.xlsx$", combo["suggestedFilename"]), combo["suggestedFilename"]
    _assert_excel_content_types(single, combo)
    return single, combo


def _product_direct_pair(
    page,
    *,
    tab: str,
    single_option: str,
    combo_option: str,
    single_endpoint: str,
    combo_endpoint: str,
    key: str,
    dimension_fields: tuple[str, ...],
    combination_fields: tuple[str, ...],
    base_filter=None,
):
    _open_tab(page, PRODUCT_REPORT_PATH, tab)
    _search_product_dimension(page, tab)
    single = _download_export(page, key=f"product_{key}_single", endpoint=single_endpoint, option=single_option)
    combo = _download_export(page, key=f"product_{key}_store", endpoint=combo_endpoint, option=combo_option)
    base_sheet, combo_sheet = single["sheets"][0], combo["sheets"][0]
    _assert_grouped_exports(
        base_sheet,
        combo_sheet,
        group_fields=dimension_fields,
        combination_fields=combination_fields,
        metrics=PRODUCT_METRICS,
        base_filter=base_filter,
    )
    _assert_product_store_manager_column(combo_sheet)
    _assert_excel_content_types(single, combo)
    return single, combo


@pytest.mark.ui
@pytest.mark.p0
@pytest.mark.requirement("1003869")
def test_sales_manager_exports_download_and_reconcile_1003869(administrator_ui_page):
    """销售报表 > 按店长：下载单维与店长+店铺文件并核对订单金额指标。"""
    with allure.step("打开销售报表 > 按店长，分别导出按店长、按店长+店铺"):
        _sales_direct_pair(
            administrator_ui_page,
            tab="按店长",
            single_option="按店长",
            combo_option="按店长+店铺",
            single_endpoint="/salesOrderExport/accordingToStoreManager",
            combo_endpoint="/salesOrderExport/exportByStoreManagerAndStore",
            key="manager",
            group_fields=("店长",),
            combo_fields=("店长", "店铺"),
        )


@pytest.mark.ui
@pytest.mark.p0
@pytest.mark.requirement("1003869")
def test_sales_logistics_exports_download_and_reconcile_1003869(administrator_ui_page):
    """销售报表 > 按物流渠道：下载单维与物流渠道+店铺文件并核对汇总指标。"""
    with allure.step("打开销售报表 > 按物流渠道，分别导出按物流渠道、按物流渠道+店铺"):
        _sales_direct_pair(
            administrator_ui_page,
            tab="按物流渠道",
            single_option="按物流渠道",
            combo_option="按物流渠道+店铺",
            single_endpoint="/salesOrderExport/byLogisticsProvider",
            combo_endpoint="/salesOrderExport/exportByLogisticsChannelAndStore",
            key="logistics",
            group_fields=("物流商", "物流渠道"),
            combo_fields=("物流商", "物流渠道", "店铺"),
        )


@pytest.mark.ui
@pytest.mark.p0
@pytest.mark.requirement("1003869")
def test_sales_country_exports_download_and_reconcile_1003869(administrator_ui_page):
    """销售报表 > 按国家：下载单维与国家+店铺文件并核对汇总指标。"""
    with allure.step("打开销售报表 > 按国家，分别导出按国家、按国家+店铺"):
        _sales_direct_pair(
            administrator_ui_page,
            tab="按国家",
            single_option="按国家",
            combo_option="按国家+店铺",
            single_endpoint="/salesOrderExport/exportSalesReportListByCountry",
            combo_endpoint="/salesOrderExport/exportByCountryAndStore",
            key="country",
            group_fields=("国家名称",),
            combo_fields=("国家名称", "店铺"),
        )


@pytest.mark.ui
@pytest.mark.p1
@pytest.mark.requirement("1003869")
def test_sales_original_order_and_store_exports_download_1003869(administrator_ui_page):
    """销售报表 > 按订单、按店铺：验证现有两个直接导出仍返回可读取的 Excel。"""
    page = administrator_ui_page
    exports = []
    for tab, key, endpoint in (
        ("按订单", "order", "/salesOrderExport/statisticsByOrder"),
        ("按店铺", "store", "/salesOrderExport/byStore"),
    ):
        with allure.step(f"打开销售报表 > {tab} 并下载导出文件"):
            _open_tab(page, SALES_REPORT_PATH, tab)
            result = _download_export(page, key=f"sales_{key}_existing", endpoint=endpoint)
            assert result["sheets"][0]["headers"], result
            assert result["sheets"][0]["rows"], f"{tab}导出文件没有明细行"
            if tab == "按店铺":
                export_button = page.get_by_role("button", name="导出", exact=True).first
                parent_class = export_button.evaluate("element => element.parentElement?.className || ''")
                assert "el-dropdown" not in parent_class, "按店铺页面出现了本需求未增加的组合导出下拉菜单"
            exports.append(result)
    _assert_excel_content_types(*exports)


@pytest.mark.ui
@pytest.mark.p0
@pytest.mark.requirement("1003869")
def test_product_warehouse_exports_download_reconcile_and_include_manager_1003869(administrator_ui_page):
    """商品销量报表 > 发货仓库维度：核对原搜索内容与发货仓库+店铺文件。"""
    with allure.step("打开商品销量报表 > 发货仓库维度，分别导出按发货仓库、按发货仓库+店铺"):
        single, combo = _product_direct_pair(
            administrator_ui_page,
            tab="发货仓库维度",
            single_option="按发货仓库",
            combo_option="按发货仓库+店铺",
            single_endpoint="/sales/report/exportWarehouseSalesDimensionReport",
            combo_endpoint="/sales/report/exportWarehouseStoreSalesDimensionReport",
            key="warehouse",
            dimension_fields=("SKU编码", "发货仓库"),
            combination_fields=("SKU编码", "发货仓库", "店铺"),
            base_filter=lambda row: _decimal(row.get("销量")) > 0,
        )
    _assert_product_stock_repeats_source_value(single["sheets"][0], combo["sheets"][0], ("SKU编码", "发货仓库"))


@pytest.mark.ui
@pytest.mark.p0
@pytest.mark.requirement("1003869")
def test_product_country_exports_download_reconcile_and_include_manager_1003869(administrator_ui_page):
    """商品销量报表 > 国家维度：核对按国家与国家+店铺的 SKU 销量和订单数。"""
    with allure.step("打开商品销量报表 > 国家维度，分别导出按国家、按国家+店铺"):
        single, combo = _product_direct_pair(
            administrator_ui_page,
            tab="国家维度",
            single_option="按国家",
            combo_option="按国家+店铺",
            single_endpoint="/sales/report/exportCountrySalesDimensionReport",
            combo_endpoint="/sales/report/exportCountryStoreSalesDimensionReport",
            key="country",
            dimension_fields=("SKU编码", "国家"),
            combination_fields=("SKU编码", "国家", "店铺"),
        )
    _assert_product_stock_repeats_source_value(single["sheets"][0], combo["sheets"][0], ("SKU编码", "国家"))


@pytest.mark.ui
@pytest.mark.p0
@pytest.mark.requirement("1003869")
def test_product_category_exports_download_and_reconcile_1003869(administrator_ui_page):
    """商品销量报表 > 类目维度：检查类目汇总、按类目分 Sheet 的 SKU 明细和类目+店铺。"""
    page = administrator_ui_page
    _open_tab(page, PRODUCT_REPORT_PATH, "类目维度")
    _search_product_dimension(page, "类目维度")
    with allure.step("下载按类目汇总、按类目+sku 明细、按类目+店铺三种文件"):
        summary = _download_export(
            page,
            key="product_category_summary",
            endpoint="/sales/report/exportCategorySalesDimensionDetailReport",
            option="按类目",
        )
        detail = _download_export(
            page,
            key="product_category_sku_detail",
            endpoint="/sales/report/exportCategorySalesDimensionDetailReport",
            option="按类目+sku 明细",
        )
        combo = _download_export(
            page,
            key="product_category_store",
            endpoint="/sales/report/exportCategoryStoreSalesDimensionReport",
            option="按类目+店铺",
        )
    summary_sheet, combo_sheet = summary["sheets"][0], combo["sheets"][0]
    _assert_grouped_exports(
        summary_sheet,
        combo_sheet,
        group_fields=("品类",),
        combination_fields=("品类", "店铺"),
        metrics=PRODUCT_METRICS,
    )
    _assert_product_store_manager_column(combo_sheet)
    summary_sales = {str(row.get("品类") or "").strip(): _decimal(row.get("销量")) for row in summary_sheet["rows"]}
    assert summary_sales, "The category summary export is empty"
    assert len(detail["sheets"]) == len(summary_sales), {
        "summaryCategories": len(summary_sales),
        "skuDetailSheets": len(detail["sheets"]),
    }
    for sheet in detail["sheets"]:
        sku_ids = [str(row.get("SKU编码") or "").strip() for row in sheet["rows"]]
        assert sku_ids and all(sku_ids), {"sheet": sheet["name"], "message": "SKU detail contains a blank SKU"}
        assert len(sku_ids) == len(set(sku_ids)), {
            "sheet": sheet["name"],
            "message": "Duplicate SKU in a category sheet",
        }
        detail_sales = sum((_decimal(row.get("销量")) for row in sheet["rows"]), Decimal(0))
        assert sheet["name"] in summary_sales, {"sheet": sheet["name"], "summaryCategories": sorted(summary_sales)}
        assert detail_sales == summary_sales[sheet["name"]], {
            "category": sheet["name"],
            "summarySales": str(summary_sales[sheet["name"]]),
            "skuDetailSales": str(detail_sales),
        }
    _assert_excel_content_types(summary, detail, combo)


@pytest.mark.ui
@pytest.mark.p1
@pytest.mark.requirement("1003869")
def test_product_original_sku_and_store_search_exports_download_1003869(administrator_ui_page):
    """商品销量报表 > SKU维度、店铺维度：验证原有搜索内容导出且店铺页无重复按店铺入口。"""
    page = administrator_ui_page
    exports = []
    for tab, key, endpoint in (
        ("SKU维度", "sku", "/sales/report/exportOmsInventoryReportV2"),
        ("店铺维度", "store", "/sales/report/exportStoreSalesDimensionReport"),
    ):
        with allure.step(f"打开商品销量报表 > {tab}，搜索后导出搜索的内容"):
            _open_tab(page, PRODUCT_REPORT_PATH, tab)
            search = _search_product_dimension(page, tab)
            result = _download_export(
                page, key=f"product_{key}_search_existing", endpoint=endpoint, option="导出搜索的内容"
            )
            total = _result_total(search)
            if total is not None:
                exported_count = sum(len(sheet["rows"]) for sheet in result["sheets"])
                assert exported_count == total, {"tab": tab, "searchTotal": total, "exportedRows": exported_count}
            if tab == "店铺维度":
                page.get_by_role("button", name="导出", exact=True).first.click()
                menu = page.locator(".el-dropdown-menu:visible").first
                menu.wait_for(state="visible", timeout=10_000)
                items = [
                    value.strip()
                    for value in menu.locator(".el-dropdown-menu__item").all_text_contents()
                    if value.strip()
                ]
                assert items == ["导出当前页", "导出搜索的内容", "创建导出任务"], items
                page.keyboard.press("Escape")
            exports.append(result)
    _assert_excel_content_types(*exports)


def _capture_permission_stores(page, payloads: list[dict]) -> None:
    def observe(response):
        if "queryPermissionStoreList" in urlsplit(response.url).path:
            try:
                payloads.append(response.json())
            except Exception:
                pass

    page.on("response", observe)


def _stores_in_export(path: Path) -> set[str]:
    stores = set()
    for sheet in _read_workbook(path):
        if "店铺" not in sheet["headers"]:
            continue
        stores.update(str(row.get("店铺") or "").strip() for row in sheet["rows"] if row.get("店铺") not in (None, ""))
    return stores


@pytest.mark.ui
@pytest.mark.auth
@pytest.mark.p0
@pytest.mark.requirement("1003869")
def test_admin_leader_member_exports_respect_store_permissions_1003869(browser, config_manager):
    """管理员、组长、组员分别导出销售和商品国家+店铺文件，检查店铺不越权。"""
    assert config_manager.env == "test"
    origin = urlsplit(config_manager.base_url)
    assert f"{origin.scheme}://{origin.netloc}" == TEST_ORIGIN
    app_root = config_manager.base_url.rstrip("/").removesuffix("/index")
    results = []
    for role in ("ADMIN", "LEADER", "MEMBER"):
        username, password = get_secret(f"{role}_USERNAME"), get_secret(f"{role}_PASSWORD")
        assert username and password, f"TEST {role} credentials are not configured"
        context = browser.new_context(accept_downloads=True)
        page = context.new_page()
        permission_payloads: list[dict] = []
        _capture_permission_stores(page, permission_payloads)
        try:
            assert LoginPage(page).login(username, password), f"TEST {role} login did not complete"
            _open_tab(page, SALES_REPORT_PATH, "按国家")
            date_inputs = page.locator("input.el-range-input:visible")
            assert date_inputs.count() >= 2, "销售报表未显示发货时间范围"
            date_inputs.nth(0).fill("2026-01-01")
            date_inputs.nth(1).fill("2026-12-31")
            page.keyboard.press("Escape")
            page.get_by_text("国家", exact=True).first.click()
            sales = _download_export(
                page,
                key=f"role_{role.lower()}_sales_country_store",
                endpoint="/salesOrderExport/exportByCountryAndStore",
                option="按国家+店铺",
            )

            _open_tab(page, PRODUCT_REPORT_PATH, "国家维度")
            _search_product_dimension(page, "国家维度")
            product = _download_export(
                page,
                key=f"role_{role.lower()}_product_country_store",
                endpoint="/sales/report/exportCountryStoreSalesDimensionReport",
                option="按国家+店铺",
            )
            permission_rows = []
            for payload in permission_payloads:
                if isinstance(payload, dict) and isinstance(payload.get("data"), list):
                    permission_rows = payload["data"]
                    break
            allowed = {
                str(row.get("storeName") or "").strip()
                for row in permission_rows
                if isinstance(row, dict) and row.get("storeName")
            }
            assert allowed, f"{role} permission-store response was empty or unavailable"
            assert sum(len(sheet["rows"]) for sheet in sales["sheets"]) > 0, f"{role} sales export has no sample rows"
            assert (
                sum(len(sheet["rows"]) for sheet in product["sheets"]) > 0
            ), f"{role} product export has no sample rows"
            for label, exported_file in (("sales", sales["file"]), ("product", product["file"])):
                exported_stores = _stores_in_export(exported_file)
                unauthorized = exported_stores - allowed
                assert exported_stores and not unauthorized, {
                    "role": role,
                    "report": label,
                    "permittedStoreCount": len(allowed),
                    "unauthorizedStoreCount": len(unauthorized),
                }
            results.append(
                {
                    "role": role,
                    "permittedStoreCount": len(allowed),
                    "salesRows": sum(len(s["rows"]) for s in sales["sheets"]),
                    "productRows": sum(len(s["rows"]) for s in product["sheets"]),
                }
            )
        finally:
            context.close()
    assert len(results) == 3
    print("1003869 store permission results: " + json.dumps(results, ensure_ascii=False))


@pytest.mark.ui
@pytest.mark.p0
@pytest.mark.requirement("1003869")
def test_product_warehouse_task_exports_match_direct_files_1003869(administrator_ui_page, config_manager):
    """商品销量报表 > 发货仓库维度：创建按发货仓库、发货仓库+店铺任务并下载对账。"""
    page = administrator_ui_page
    _open_tab(page, PRODUCT_REPORT_PATH, "发货仓库维度")
    _search_product_dimension(page, "发货仓库维度")
    single = _download_export(
        page,
        key="task_compare_warehouse_direct",
        endpoint="/sales/report/exportWarehouseSalesDimensionReport",
        option="按发货仓库",
    )
    combo = _download_export(
        page,
        key="task_compare_warehouse_store_direct",
        endpoint="/sales/report/exportWarehouseStoreSalesDimensionReport",
        option="按发货仓库+店铺",
    )
    tasks = (
        ("创建导出任务-按发货仓库", "商品销量报表_发货仓库维度", 3, single["file"], "task_warehouse"),
        ("创建导出任务-按发货仓库+店铺", "商品销量报表_发货仓库和店铺", 6, combo["file"], "task_warehouse_store"),
    )
    for option, prefix, report_type, direct_file, key in tasks:
        with allure.step(f"通过{option}创建任务，在导出任务页面下载文件并与直接导出逐行核对"):
            task = _create_and_download_product_task(
                page,
                config_manager,
                option=option,
                task_prefix=prefix,
                report_type=report_type,
                direct_file=direct_file,
                output_key=key,
            )
            assert task["status"] == "1"
    _assert_excel_content_types(single, combo)


@pytest.mark.ui
@pytest.mark.p0
@pytest.mark.requirement("1003869")
def test_product_country_task_exports_match_direct_files_1003869(administrator_ui_page, config_manager):
    """商品销量报表 > 国家维度：创建按国家、国家+店铺任务并下载对账。"""
    page = administrator_ui_page
    _open_tab(page, PRODUCT_REPORT_PATH, "国家维度")
    _search_product_dimension(page, "国家维度")
    single = _download_export(
        page,
        key="task_compare_country_direct",
        endpoint="/sales/report/exportCountrySalesDimensionReport",
        option="按国家",
    )
    combo = _download_export(
        page,
        key="task_compare_country_store_direct",
        endpoint="/sales/report/exportCountryStoreSalesDimensionReport",
        option="按国家+店铺",
    )
    tasks = (
        ("创建导出任务-按国家", "商品销量报表_国家维度", 4, single["file"], "task_country"),
        ("创建导出任务-按国家+店铺", "商品销量报表_国家和店铺", 7, combo["file"], "task_country_store"),
    )
    for option, prefix, report_type, direct_file, key in tasks:
        with allure.step(f"通过{option}创建任务，在导出任务页面下载文件并与直接导出逐行核对"):
            task = _create_and_download_product_task(
                page,
                config_manager,
                option=option,
                task_prefix=prefix,
                report_type=report_type,
                direct_file=direct_file,
                output_key=key,
            )
            assert task["status"] == "1"
    _assert_excel_content_types(single, combo)


@pytest.mark.ui
@pytest.mark.p0
@pytest.mark.requirement("1003869")
def test_product_category_task_exports_match_direct_files_1003869(administrator_ui_page, config_manager):
    """商品销量报表 > 类目维度：创建类目+SKU明细、类目+店铺任务并下载对账。"""
    page = administrator_ui_page
    _open_tab(page, PRODUCT_REPORT_PATH, "类目维度")
    _search_product_dimension(page, "类目维度")
    sku_detail = _download_export(
        page,
        key="task_compare_category_sku_direct",
        endpoint="/sales/report/exportCategorySalesDimensionDetailReport",
        option="按类目+sku 明细",
    )
    combo = _download_export(
        page,
        key="task_compare_category_store_direct",
        endpoint="/sales/report/exportCategoryStoreSalesDimensionReport",
        option="按类目+店铺",
    )
    tasks = (
        ("创建导出任务-按类目+sku 明细", "商品销量报表_类目维度", 5, sku_detail["file"], "task_category_sku"),
        ("创建导出任务-按类目+店铺", "商品销量报表_类目和店铺", 8, combo["file"], "task_category_store"),
    )
    for option, prefix, report_type, direct_file, key in tasks:
        with allure.step(f"通过{option}创建任务，在导出任务页面下载文件并与直接导出逐行核对"):
            task = _create_and_download_product_task(
                page,
                config_manager,
                option=option,
                task_prefix=prefix,
                report_type=report_type,
                direct_file=direct_file,
                output_key=key,
            )
            assert task["status"] == "1"
    _assert_excel_content_types(sku_detail, combo)


@pytest.mark.ui
@pytest.mark.slow
@pytest.mark.p2
@pytest.mark.requirement("1003869")
def test_sales_export_automatic_task_threshold_when_data_exceeds_50000_1003869(administrator_ui_page):
    """销售报表 > 按订单：仅在当前查询超过5万行时验证自动建任务分支。"""
    page = administrator_ui_page
    _open_tab(page, SALES_REPORT_PATH, "按订单")
    total = _search_sales_order_total(page)
    if total <= 50_000:
        pytest.skip(f"TEST数据仅返回{total}行，未达到自动任务阈值50001行")
    if total > 400_000:
        pytest.skip(f"当前结果为{total}行，应由超过40万行拒绝用例验证")
    with allure.step(f"使用超过5万行的销售报表查询结果触发自动导出；查询总数={total}"):
        with page.expect_response(
            lambda response: "/salesOrderExport/statisticsByOrder" in urlsplit(response.url).path,
            timeout=DOWNLOAD_TIMEOUT_MS,
        ) as export_event:
            page.get_by_role("button", name="导出", exact=True).first.click()
    response = export_event.value
    content_type = response.headers.get("content-type", "").lower()
    assert "json" in content_type, {"total": total, "contentType": content_type}
    body = response.json()
    assert body.get("code") == 200 and body.get("data"), body


@pytest.mark.ui
@pytest.mark.slow
@pytest.mark.p2
@pytest.mark.requirement("1003869")
def test_product_export_automatic_task_threshold_when_data_exceeds_50000_1003869(administrator_ui_page):
    """商品销量报表 > SKU维度：仅在搜索结果超过5万行时验证自动任务/40万上限响应。"""
    page = administrator_ui_page
    _open_tab(page, PRODUCT_REPORT_PATH, "SKU维度")
    query_response = _search_product_dimension(page, "SKU维度")
    total = _result_total(query_response)
    assert total is not None, "SKU维度列表没有返回可核实的 total"
    if total <= 50_000:
        pytest.skip(f"TEST数据仅返回{total}行，未达到自动任务阈值50001行")
    if total > 400_000:
        pytest.skip(f"当前结果为{total}行，应由超过40万行拒绝用例验证")
    page.get_by_role("button", name="导出", exact=True).first.click()
    menu = page.locator(".el-dropdown-menu:visible").first
    menu.wait_for(state="visible", timeout=10_000)
    with allure.step(f"使用超过5万行的 SKU 查询结果触发自动导出；查询总数={total}"):
        with page.expect_response(
            lambda response: "/sales/report/exportOmsInventoryReportV2" in urlsplit(response.url).path,
            timeout=DOWNLOAD_TIMEOUT_MS,
        ) as export_event:
            menu.get_by_text("导出搜索的内容", exact=True).click()
    response = export_event.value
    content_type = response.headers.get("content-type", "").lower()
    assert "json" in content_type, {"total": total, "contentType": content_type}
    body = response.json()
    assert body.get("code") == 200 and body.get("data"), body


@pytest.mark.ui
@pytest.mark.slow
@pytest.mark.p2
@pytest.mark.requirement("1003869")
def test_sales_export_over_400000_rows_is_rejected_1003869(administrator_ui_page):
    """销售报表 > 按订单：仅在结果超过40万行时验证业务拒绝且不建任务。"""
    page = administrator_ui_page
    _open_tab(page, SALES_REPORT_PATH, "按订单")
    total = _search_sales_order_total(page)
    if total <= 400_000:
        pytest.skip(f"TEST数据仅返回{total}行，未达到40万行拒绝阈值")
    with page.expect_response(
        lambda response: "/salesOrderExport/statisticsByOrder" in urlsplit(response.url).path,
        timeout=DOWNLOAD_TIMEOUT_MS,
    ) as export_event:
        page.get_by_role("button", name="导出", exact=True).first.click()
    response = export_event.value
    assert "json" in response.headers.get("content-type", "").lower(), response.headers
    assert response.json().get("code") != 200, response.json()


@pytest.mark.ui
@pytest.mark.slow
@pytest.mark.p2
@pytest.mark.requirement("1003869")
def test_product_export_over_400000_rows_is_rejected_1003869(administrator_ui_page):
    """商品销量报表 > SKU维度：仅在结果超过40万行时验证业务拒绝且不建任务。"""
    page = administrator_ui_page
    _open_tab(page, PRODUCT_REPORT_PATH, "SKU维度")
    query_response = _search_product_dimension(page, "SKU维度")
    total = _result_total(query_response)
    assert total is not None, "SKU维度列表没有返回可核实的 total"
    if total <= 400_000:
        pytest.skip(f"TEST数据仅返回{total}行，未达到40万行拒绝阈值")
    page.get_by_role("button", name="导出", exact=True).first.click()
    menu = page.locator(".el-dropdown-menu:visible").first
    menu.wait_for(state="visible", timeout=10_000)
    with page.expect_response(
        lambda response: "/sales/report/exportOmsInventoryReportV2" in urlsplit(response.url).path,
        timeout=DOWNLOAD_TIMEOUT_MS,
    ) as export_event:
        menu.get_by_text("导出搜索的内容", exact=True).click()
    response = export_event.value
    assert "json" in response.headers.get("content-type", "").lower(), response.headers
    assert response.json().get("code") != 200, response.json()
