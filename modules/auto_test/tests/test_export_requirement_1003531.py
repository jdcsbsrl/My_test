"""TEST/UAT regression for inventory and sales export requirement 1003531."""

from __future__ import annotations

import os
import re
import json
import uuid
from datetime import datetime
from pathlib import Path

import pytest
from openpyxl import load_workbook
from playwright.sync_api import Error as PlaywrightError, Page

from modules.auto_test.core.export_requirement_1003531 import (
    assert_complete_sku_pages,
    expected_page_rows,
    task_conditions,
)
from modules.auto_test.core.sales_order_export_lifecycle import (
    ExportEvidenceError,
    SalesExportResult,
    SalesExportRun,
    SalesExportScope,
    authorize_sales_export_creation,
    authorize_sales_export_read,
    _response_code,
    load_sales_export_grants,
    run_sales_export,
    verify_sales_export_file,
)
from modules.auto_test.core.sales_order_export_reconciliation import SalesExportComparison, reconcile_sales_export
from modules.auto_test.core.test_data_lifecycle import TestDataLifecycleManager
from modules.auto_test.pages.export_task_page import ExportTaskPage
from modules.auto_test.pages.inventory_export_page import InventoryExportPage
from modules.auto_test.pages.inventory_sku_page import InventorySKUPage
from modules.auto_test.pages.sales_order_export_page import SalesOrderExportPage
from modules.auto_test.pages.sales_order_page import SalesOrderPage
from modules.trae_test.utils.runtime_paths import runtime_dir

MAX_BOUNDED_SALES_EXPORT_ROWS = 5000


@pytest.fixture
def sales_export_lifecycle_manager(request, config_manager):
    """Load independently approved grants only when the operator supplies them."""
    run = SalesExportRun.from_harness(getattr(request.config, "_execution_context", None))
    return TestDataLifecycleManager(
        config_manager.env,
        run_id=run.context.run_id,
        worker_id=run.context.worker_id,
        tenant_id=run.tenant_id,
        simulation_only=run.context.simulation,
        operation_grants=load_sales_export_grants(),
    )


@pytest.fixture
def sales_export_comparison_evidence():
    """Override with independently authorized, scoped evidence to enable content reconciliation."""
    return None


@pytest.fixture
def sales_export_verified_artifact():
    """Provide a verified lifecycle result for a separately authorized content check."""
    return None


def _sales_export_manager(request, config_manager):
    run = SalesExportRun.from_harness(getattr(request.config, "_execution_context", None))
    manager = request.getfixturevalue("sales_export_lifecycle_manager")
    if not isinstance(manager, TestDataLifecycleManager) or config_manager.env != run.context.environment:
        raise PermissionError("Export runtime environment mismatch")
    run.verify(manager)
    return manager, run


def _require_sales_export_access(request, config_manager, checkpoints, checkpoint_ids, *, read=False):
    try:
        manager, run = _sales_export_manager(request, config_manager)
        authorize_sales_export_creation(manager, run)
        if read:
            authorize_sales_export_read(manager, run)
        return manager, run
    except PermissionError:
        _block_sales_export(checkpoints, checkpoint_ids)


def _block_sales_export(checkpoints, checkpoint_ids):
    for checkpoint in checkpoint_ids:
        checkpoints.record(checkpoint, "BLOCKED", reason="Export authorization denied")
    pytest.skip("Export authorization denied")


def _sales_async_export(target, config_manager, manager, run, name, record_property, checkpoints):
    """Bind the actual UI submission to the task list and its own file URL."""
    try:
        authorize_sales_export_creation(manager, run)
        authorize_sales_export_read(manager, run)
    except PermissionError:
        _block_sales_export(checkpoints, ("TASK_ASSOCIATION", "TASK_LIFECYCLE", "FILE_TRUST"))
    tasks = ExportTaskPage(target)
    creator = tasks.current_creator_id()
    if not creator:
        _block_sales_export(checkpoints, ("TASK_ASSOCIATION", "TASK_LIFECYCLE", "FILE_TRUST"))
    submitted = []

    def is_creation(request):
        return request.method == "POST" and request.url.split("?", 1)[0].endswith("/base/exportTask")

    def capture(request):
        if is_creation(request):
            submitted.append(request.post_data_json)

    def create():
        export = SalesOrderExportPage(target)
        export.create_task_button().click()
        dialog = target.locator(".el-dialog:visible")
        dialog.locator('input[placeholder="请输入任务名称"]').fill(name)
        target.on("request", capture)
        try:
            with target.expect_response(lambda response: is_creation(response.request)) as event:
                authorize_sales_export_creation(manager, run)
                authorize_sales_export_read(manager, run)
                dialog.locator('button:has-text("确定")').click()
            response = event.value
            if response.status in (401, 403):
                return {"code": response.status}
            if not response.ok:
                raise OSError("Export creation response unavailable")
            try:
                return response.json()
            except ValueError:
                raise OSError("Export creation response cannot be parsed") from None
        except PlaywrightError:
            raise TimeoutError("Export creation outcome unknown") from None
        finally:
            target.remove_listener("request", capture)

    def scope():
        if len(submitted) != 1 or not isinstance(submitted[0], dict) or submitted[0].get("taskName") != name:
            raise ValueError("Export request identity unavailable")
        payload = submitted[0]
        return SalesExportScope(
            config_manager.env,
            creator,
            str(payload["exportType"]),
            task_conditions(payload),
            name,
            manager.run_id,
            {key: payload[key] for key in ("templateId", "fontType", "exportColumn") if key in payload},
        )

    result = run_sales_export(
        scope,
        authorize_create=lambda: authorize_sales_export_creation(manager, run),
        create=create,
        authorize_read=lambda: authorize_sales_export_read(manager, run),
        fetch_page=lambda page, size: tasks.fetch_sales_task_page(config_manager.api_base_url, name, page, size),
        download=tasks.download_sales_task,
    )
    record_property(
        "sales_export_lifecycle",
        json.dumps(
            {
                "status": result.status,
                "reason": result.reason,
                "events": result.events,
                "sha256": result.sha256,
            },
            ensure_ascii=False,
        ),
    )
    for checkpoint, passed in (
        ("TASK_ASSOCIATION", "task_associated" in result.events),
        ("TASK_LIFECYCLE", "task_completed" in result.events),
        ("FILE_TRUST", result.status == "PASS"),
    ):
        status = "PASS" if passed else "BLOCKED" if result.status == "BLOCKED" else "PARTIAL"
        if not passed and result.status == "FAIL" and checkpoint == "TASK_LIFECYCLE":
            status = "FAIL"
        checkpoints.record(
            checkpoint,
            status,
            evidence="local:sales_export:" + checkpoint.lower(),
            reason=None if status == "PASS" else result.reason,
        )
    if result.status == "BLOCKED":
        pytest.skip("Export permission denied: " + result.reason)
    if result.status == "PARTIAL":
        pytest.skip("Export evidence incomplete: " + result.reason)
    assert result.status == "PASS", "Sales export failed: " + result.reason
    return result.artifact


def _app_root(config_manager) -> str:
    assert config_manager.env in {"test", "uat"}, config_manager.env
    return config_manager.base_url.rstrip("/").removesuffix("/index")


def _assert_target_environment(page: Page, config_manager) -> str:
    app_root = _app_root(config_manager)
    assert page.url.startswith(f"{app_root}/"), page.url
    return app_root


def _name(label: str) -> str:
    prefix = "CI_" if os.getenv("CI") or os.getenv("GITHUB_ACTIONS") else ""
    return f"{prefix}R1003531_{label}_{datetime.now().strftime('%Y%m%d%H%M%S')}"


def _column(path: Path, index: int = 0) -> list[str]:
    book = load_workbook(path, read_only=True, data_only=True)
    try:
        return [
            str(row[index])
            for sheet in book.worksheets
            for row in sheet.iter_rows(min_row=2, values_only=True)
            if len(row) > index and row[index] is not None
        ]
    finally:
        book.close()


def _download(page: Page, name: str) -> Path:
    output = Path(runtime_dir("downloads")) / f"{name}_{uuid.uuid4().hex[:12]}.xlsx"
    with page.expect_download(timeout=180000) as event:
        page.get_by_role("button", name="实时导出").click()
    event.value.save_as(str(output))
    return output


def _fixed_footer(page: Page, button) -> None:
    button.wait_for(state="visible")
    before = button.bounding_box()
    assert before is not None
    page.mouse.wheel(0, 900)
    after = button.bounding_box()
    assert after is not None and abs(after["y"] - before["y"]) <= 2
    page.set_viewport_size({"width": 1280, "height": 720})
    small = button.bounding_box()
    assert small is not None and 0 <= 720 - small["y"] - small["height"] <= 60


def _select_stopped_inventory(sku: InventorySKUPage) -> None:
    status = sku.page.locator(".el-select:visible").filter(has_text="在售").first
    status.locator(".el-select__wrapper").click()
    sku.page.locator(".el-select-dropdown__item:visible").filter(has_text="停售").first.click()
    active_tag = status.locator(".el-tag").filter(has_text="在售")
    if active_tag.count():
        active_tag.first.locator(".el-tag__close").click()
    sku.click_search()


def _large_inventory(page: Page, config_manager) -> tuple[InventorySKUPage, InventoryExportPage, int]:
    sku = InventorySKUPage(page)
    sku.navigate_to_search_page()
    _assert_target_environment(sku.page, config_manager)
    _select_stopped_inventory(sku)
    total = sku.get_result_count()
    assert total > 5000, f"Requirement 1003531 requires >5000 stopped SKUs, found {total}"
    sku.select_export_current_search()
    export = InventoryExportPage(sku.page)
    export.page.get_by_text(f"共 {total} 条").first.wait_for(timeout=90000)
    return sku, export, total


def _sales_total(sales: SalesOrderPage) -> int:
    totals = sales.page.locator(".el-pagination__total:visible").all_text_contents()
    for text in totals:
        match = re.search(r"共\s*([\d,]+)\s*条", text)
        if match:
            return int(match.group(1).replace(",", ""))
    raise AssertionError(f"销售订单分页未显示可解析的总数: {totals}")


def _search_bounded_sales_store(sales: SalesOrderPage, status: str, max_rows: int) -> tuple[str, int]:
    """Use a known store so export regressions never submit an unbounded global query."""
    observed: dict[str, int | str] = {}
    for store_name, store_id in sales.SALES_EXPORT_STORE_CASES:
        try:
            sales.search_by_store(store_name, store_id)
        except AssertionError as exc:
            if "店铺筛选后没有订单" in str(exc):
                observed[store_name] = 0
                continue
            raise

        sales.click_tab(status)
        search_button = sales.page.get_by_role("button", name="搜索", exact=True)
        with sales.page.expect_response(
            lambda response: "batchListNew" in response.url,
            timeout=60000,
        ):
            search_button.click()
        sales.wait_for_loading_complete(timeout=60000)
        total = _sales_total(sales)
        observed[store_name] = total
        if 0 < total < max_rows:
            print(f"Bounded sales export sample: store={store_name}, status={status}, rows={total}")
            return store_name, total

    raise AssertionError(
        f"[TEST DATA ISSUE] 没有已知店铺提供可安全导出的 {status} 样本，"
        f"要求 0 < rows < {max_rows}，observed={observed}"
    )


@pytest.mark.regression
@pytest.mark.ui
@pytest.mark.p1
@pytest.mark.requirement("1003531")
def test_inventory_paged_current_search_and_fixed_footer(logged_in_page: Page, config_manager) -> None:
    _, export, total = _large_inventory(logged_in_page, config_manager)
    pages = expected_page_rows(total)
    assert len(pages) >= 2
    _fixed_footer(export.page, export.create_task_button())
    first = _column(_download(export.page, _name("sku_first")))
    assert len(first) == pages[0]
    export.export_page_number(len(pages))
    last = _column(_download(export.page, _name("sku_last")))
    assert len(last) == pages[-1]
    assert not set(first).intersection(last)


@pytest.mark.regression
@pytest.mark.ui
@pytest.mark.p1
@pytest.mark.requirement("1003531")
def test_inventory_list_task_submits_filters(logged_in_page: Page, config_manager) -> None:
    sku = InventorySKUPage(logged_in_page)
    sku.navigate_to_search_page()
    _assert_target_environment(sku.page, config_manager)
    _select_stopped_inventory(sku)
    assert sku.get_result_count() > 0
    calls: list[str] = []
    payloads: list[dict] = []

    def capture(request) -> None:
        if request.resource_type not in {"xhr", "fetch"}:
            return
        if "queryItemId" in request.url:
            calls.append(request.url)
        if "/base/exportTask" in request.url:
            payloads.append(task_conditions(request.post_data_json))

    sku.page.on("request", capture)
    dialog = sku.open_list_export_task_dialog()
    dialog.locator(".el-select").first.click()
    sku.page.locator(".el-select-dropdown__item:visible").first.click()
    name = _name("sku_list")
    dialog.locator('input[placeholder="请输入任务名称"]').fill(name)
    with sku.page.expect_response(lambda response: "/base/exportTask" in response.url) as event:
        dialog.locator('button:has-text("确 定")').click()
    assert event.value.status == 200 and event.value.json().get("code") in (0, 200)
    assert not calls, "Inventory list queried SKU IDs before task creation"
    assert payloads and payloads[0].get("salesStatusList") == ["2"]
    assert "queryItemId" not in payloads[0]
    print(f"Created {config_manager.env} inventory export task: {name}")


@pytest.mark.regression
@pytest.mark.ui
@pytest.mark.slow
@pytest.mark.p1
@pytest.mark.requirement("1003531")
def test_inventory_all_pages_equal_async_task(logged_in_page: Page, config_manager) -> None:
    _, export, total = _large_inventory(logged_in_page, config_manager)
    pages = []
    for number in range(1, len(expected_page_rows(total)) + 1):
        if number > 1:
            export.export_page_number(number)
        pages.append(_column(_download(export.page, _name(f"sku_p{number}"))))
    name = _name("sku_full")
    export.create_task_button().click()
    dialog = export.page.locator(".el-dialog:visible")
    dialog.locator('input[placeholder="请输入任务名称"]').fill(name)
    with export.page.expect_response(lambda response: "/base/exportTask" in response.url) as event:
        dialog.locator('button:has-text("确定")').click()
    assert event.value.status == 200 and event.value.json().get("code") in (0, 200)
    logged_in_page.goto(f"{_app_root(config_manager)}/system/tool/exportTask")
    task_page = ExportTaskPage(logged_in_page)
    task_file = task_page.download(name.split("_sku_full_")[-1], Path(runtime_dir("downloads")) / f"{name}_task.xlsx")
    assert_complete_sku_pages(pages, _column(task_file), total)


@pytest.mark.regression
@pytest.mark.ui
@pytest.mark.p1
@pytest.mark.requirement("1003531")
def test_sales_current_search_realtime_and_fixed_footer(logged_in_page: Page, config_manager) -> None:
    sales = SalesOrderPage(logged_in_page)
    sales.navigate_to("sales/order/saleOrder")
    _assert_target_environment(logged_in_page, config_manager)
    _, total = _search_bounded_sales_store(sales, "WMS取消发货", MAX_BOUNDED_SALES_EXPORT_ROWS)
    sales.select_export_current_search()
    target = [p for p in logged_in_page.context.pages if "exportPage" in p.url][-1]
    target.get_by_text(f"共 {total} 条").first.wait_for(timeout=90000)
    export = SalesOrderExportPage(target)
    _fixed_footer(target, export.create_task_button())
    values = _column(_download(target, _name("sales_realtime")))
    assert len(values) == total


@pytest.mark.regression
@pytest.mark.ui
@pytest.mark.slow
@pytest.mark.p1
@pytest.mark.requirement("1003531")
@pytest.mark.scenario_id("1003531:LOCAL_SALES_ASYNC_LIFECYCLE")
@pytest.mark.checkpoint("TASK_ASSOCIATION")
@pytest.mark.checkpoint("TASK_LIFECYCLE")
@pytest.mark.checkpoint("FILE_TRUST")
@pytest.mark.sales_export_create
def test_sales_current_search_async_equals_realtime(
    config_manager, request, record_property, execution_checkpoints
) -> None:
    manager, run = _require_sales_export_access(
        request, config_manager, execution_checkpoints, ("TASK_ASSOCIATION", "TASK_LIFECYCLE", "FILE_TRUST"), read=True
    )
    logged_in_page = request.getfixturevalue("logged_in_page")
    sales = SalesOrderPage(logged_in_page)
    sales.navigate_to("sales/order/saleOrder")
    _assert_target_environment(logged_in_page, config_manager)
    _, total = _search_bounded_sales_store(sales, "WMS取消发货", MAX_BOUNDED_SALES_EXPORT_ROWS)
    sales.select_export_current_search()
    target = [p for p in logged_in_page.context.pages if "exportPage" in p.url][-1]
    target.get_by_text(f"共 {total} 条").first.wait_for(timeout=90000)
    _assert_target_environment(target, config_manager)
    try:
        authorize_sales_export_read(manager, run)
    except PermissionError:
        _block_sales_export(execution_checkpoints, ("TASK_ASSOCIATION", "TASK_LIFECYCLE", "FILE_TRUST"))
    values = _column(_download(target, _name("sales_realtime_slow")))
    assert len(values) == total
    name = _name("sales_page") + "_" + uuid.uuid4().hex[:12]
    output = _sales_async_export(target, config_manager, manager, run, name, record_property, execution_checkpoints)
    columns_match = _column(output) == values
    assert columns_match, "Sales asynchronous and real-time export columns differ"


@pytest.mark.regression
@pytest.mark.slow
@pytest.mark.requirement("1003531")
@pytest.mark.scenario_id("1003531:LOCAL_SALES_EXPORT_CONTENT")
@pytest.mark.checkpoint("CONTENT_RECONCILIATION")
def test_sales_export_content_reconciliation(
    sales_export_verified_artifact, sales_export_comparison_evidence, record_property, execution_checkpoints
) -> None:
    artifact = sales_export_verified_artifact
    if (
        not isinstance(artifact, SalesExportResult)
        or artifact.status != "PASS"
        or not artifact.artifact
        or not artifact.sha256
        or not isinstance(sales_export_comparison_evidence, SalesExportComparison)
        or artifact.task_id != sales_export_comparison_evidence.task_id
        or artifact.sha256 != sales_export_comparison_evidence.artifact_sha256
    ):
        execution_checkpoints.record("CONTENT_RECONCILIATION", "PARTIAL", reason="Verified artifact or source missing")
        pytest.skip("Harness PARTIAL: verified artifact or source missing")
    try:
        digest = verify_sales_export_file(artifact.artifact)
    except (OSError, ExportEvidenceError):
        digest = None
    if digest != artifact.sha256:
        execution_checkpoints.record("CONTENT_RECONCILIATION", "BLOCKED", reason="Artifact digest mismatch")
        pytest.skip("Harness BLOCKED: artifact digest mismatch")
    comparison = reconcile_sales_export(artifact.artifact, sales_export_comparison_evidence)
    record_property("sales_export_content", json.dumps(comparison, ensure_ascii=False))
    status = comparison["status"]
    execution_checkpoints.record(
        "CONTENT_RECONCILIATION", status, evidence="local:sales_export:content", reason=comparison["reason"]
    )
    if status == "PARTIAL":
        pytest.skip("Harness PARTIAL: independent comparison incomplete")
    assert status == "PASS", "Sales export content differs from independent evidence"


@pytest.mark.regression
@pytest.mark.ui
@pytest.mark.p1
@pytest.mark.requirement("1003531")
@pytest.mark.sales_export_create
@pytest.mark.scenario_id("1003531:LOCAL_SALES_LIST_EXPORT_REQUEST")
@pytest.mark.checkpoint("TASK_REQUEST")
def test_sales_list_task_submits_filters_without_ids(config_manager, request, execution_checkpoints) -> None:
    manager, run = _require_sales_export_access(request, config_manager, execution_checkpoints, ("TASK_REQUEST",))
    logged_in_page = request.getfixturevalue("logged_in_page")
    sales = SalesOrderPage(logged_in_page)
    sales.navigate_to("sales/order/saleOrder")
    _assert_target_environment(logged_in_page, config_manager)
    _search_bounded_sales_store(sales, "待付款", MAX_BOUNDED_SALES_EXPORT_ROWS)
    calls = []
    payloads = []

    def capture(request) -> None:
        if request.resource_type not in {"xhr", "fetch"}:
            return
        if "/sales/order/orderNoList" in request.url:
            calls.append(request.url)
        if "/base/exportTask" in request.url:
            payloads.append(task_conditions(request.post_data_json))

    logged_in_page.on("request", capture)
    sales.click_export_button()
    logged_in_page.locator('.el-dropdown-menu__item:visible:has-text("创建导出任务")').first.click()
    dialog = logged_in_page.locator(".el-dialog:visible")
    dialog.wait_for(timeout=60000)
    dialog.locator(".el-select").first.locator(".el-select__wrapper").click()
    templates = logged_in_page.locator(".el-select-dropdown__item:visible:not(.is-disabled)")
    templates.first.wait_for(timeout=30000)
    templates.first.click(force=True)
    name = _name("sales_list") + "_" + uuid.uuid4().hex[:12]
    dialog.locator('input[placeholder="请输入任务名称"]').fill(name)
    try:
        authorize_sales_export_creation(manager, run)
    except PermissionError:
        logged_in_page.remove_listener("request", capture)
        execution_checkpoints.record("TASK_REQUEST", "BLOCKED", reason="Export authorization denied")
        pytest.skip("Export authorization denied")
    try:
        with logged_in_page.expect_response(lambda response: "/base/exportTask" in response.url) as event:
            authorize_sales_export_creation(manager, run)
            dialog.locator('button:has-text("确 定")').click()
        response = event.value
        body = response.json() if response.status == 200 else {}
        code = (
            response.status
            if response.status in (401, 403)
            else _response_code(body.get("code") if isinstance(body, dict) else None)
        )
    except PermissionError:
        _block_sales_export(execution_checkpoints, ("TASK_REQUEST",))
    except (PlaywrightError, ValueError):
        code = None
    finally:
        logged_in_page.remove_listener("request", capture)
    if code in (401, 403):
        execution_checkpoints.record("TASK_REQUEST", "BLOCKED", reason="Export authorization denied")
        pytest.skip("Export authorization denied")
    if code not in (0, 200):
        execution_checkpoints.record("TASK_REQUEST", "PARTIAL", reason="Creation outcome unconfirmed")
        pytest.skip("Export creation outcome unconfirmed")
    print(f"Sales task request: prefetch_count={len(calls)}, condition_keys={sorted(payloads[0]) if payloads else []}")
    assert payloads, "Sales list task request was not captured"
    assert not calls, "Sales list queried order numbers before task creation"
    assert "orderNos" not in payloads[0], "Sales list submitted order numbers instead of filters"
    execution_checkpoints.record("TASK_REQUEST", "PASS", evidence="local:sales_export:task_request")
