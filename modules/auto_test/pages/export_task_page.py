"""Export task list interactions for manual TEST/UAT slow regressions."""

import base64
import json
import os
import time
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from playwright.sync_api import Error as PlaywrightError, Page, TimeoutError as PlaywrightTimeoutError


class ExportTaskPage:
    def __init__(self, page: Page) -> None:
        self.page = page

    def row(self, task_name: str):
        return self.page.locator("tr").filter(has_text=task_name).first

    def current_creator_id(self) -> str | None:
        """Read only the authenticated identity claim used by the task-list contract."""
        from modules.auto_test.core.sales_volume_contract import token_user_id

        token = self.page.evaluate("""() => {
            for (const key of ['Admin-Token', 'access_token', 'accessToken', 'token', 'Authorization']) {
                const value = localStorage.getItem(key) || sessionStorage.getItem(key);
                if (value) return value.replace(/^Bearer\\s+/i, '');
            }
            return '';
        }""")
        return token_user_id(token)

    def _read_task_resource(self, url: str, *, binary: bool = False) -> dict:
        """Read a same-origin resource in the current authenticated browser session."""
        resolved = urljoin(self.page.url, url)
        target, origin = urlsplit(resolved), urlsplit(self.page.url)
        if (
            target.scheme not in {"http", "https"}
            or target.username
            or target.password
            or target.fragment
            or ".." in target.path.split("/")
            or "\\" in target.path
            or (target.scheme, target.netloc) != (origin.scheme, origin.netloc)
        ):
            raise PermissionError("Export resource must be same-origin")
        try:
            response = self.page.evaluate(
                """async ({url, binary}) => {
                const read = key => localStorage.getItem(key) || sessionStorage.getItem(key) || '';
                let token = '';
                for (const key of ['Admin-Token', 'access_token', 'accessToken', 'token', 'Authorization']) {
                    token = read(key);
                    if (token) break;
                }
                const headers = {};
                if (token) {
                    headers.Authorization = token.startsWith('Bearer ') ? token : `Bearer ${token}`;
                    headers['Admin-Token'] = token.replace(/^Bearer\\s+/i, '');
                }
                const client = read('clientid') || read('client_id') || read('Clientid') || read('CLIENT_ID');
                if (client) headers.clientid = client;
                const response = await fetch(url, {headers, credentials: 'include', redirect: 'error',
                                                    signal: AbortSignal.timeout(60000)});
                if (!response.ok) return {status: response.status};
                const contentType = response.headers.get('content-type') || '';
                if (!binary) return {status: response.status, text: await response.text()};
                const bytes = new Uint8Array(await response.arrayBuffer());
                let data = '';
                for (let i = 0; i < bytes.length; i += 8192)
                    data += String.fromCharCode(...bytes.subarray(i, i + 8192));
                return {status: response.status, contentType, base64: btoa(data)};
            }""",
                {"url": resolved, "binary": binary},
            )
        except PlaywrightError:
            raise OSError("Export resource unavailable") from None
        if response["status"] in {401, 403}:
            raise PermissionError("Export resource denied")
        if not 200 <= response["status"] < 300:
            raise OSError("Export resource unavailable")
        return response

    def fetch_sales_task_page(self, api_root: str, task_name: str, number: int, size: int) -> dict:
        url = (
            api_root.rstrip("/")
            + "/oms-admin/base/exportTask/list?"
            + urlencode({"taskName": task_name, "pageNum": number, "pageSize": size})
        )
        try:
            body = json.loads(self._read_task_resource(url)["text"])
        except (ValueError, KeyError):
            raise OSError("Export task list is not JSON") from None
        return body

    def download_sales_task(self, task):
        from modules.auto_test.core.sales_order_export_lifecycle import DownloadedExport
        from modules.auto_test.core.sales_volume_contract import export_task_id

        response = self._read_task_resource(str(task["fileUrl"]), binary=True)
        return DownloadedExport(
            export_task_id(task), base64.b64decode(response.get("base64", "")), response.get("contentType", "")
        )

    def wait_for_success(self, task_name: str, timeout_ms: int | None = None) -> str:
        if timeout_ms is None:
            timeout_ms = int(os.getenv("EXPORT_TASK_TIMEOUT_MS", "300000"))
        if timeout_ms < 10000:
            raise ValueError("EXPORT_TASK_TIMEOUT_MS must be at least 10000")
        poll_interval_ms = int(os.getenv("EXPORT_TASK_POLL_INTERVAL_MS", "3000"))
        if poll_interval_ms < 1000 or poll_interval_ms > 30000:
            raise ValueError("EXPORT_TASK_POLL_INTERVAL_MS must be between 1000 and 30000")
        deadline = time.monotonic() + timeout_ms / 1000
        search_input = self.page.locator('input[placeholder="请输入任务名称"]')
        search_button = self.page.locator('button:visible:has-text("搜索"), button:visible:has-text("查询")').first
        last_query: dict[str, object] = {
            "http": None,
            "code": None,
            "total": None,
            "rows": None,
            "matching_rows": None,
            "query_task_name": None,
        }
        while time.monotonic() <= deadline:
            remaining_ms = max(1000, int((deadline - time.monotonic()) * 1000))
            if search_input.count() and search_button.count():
                search_input.fill(task_name)
                try:
                    with self.page.expect_response(
                        lambda response: "/base/exportTask/list" in response.url,
                        timeout=min(5000, remaining_ms),
                    ) as response_event:
                        search_button.click()
                    response = response_event.value
                    try:
                        payload = response.json()
                    except Exception:
                        payload = {}
                    data = payload.get("data") if isinstance(payload, dict) else None
                    rows = payload.get("rows") if isinstance(payload, dict) else None
                    if rows is None and isinstance(data, dict):
                        rows = data.get("rows")
                    rows = rows if isinstance(rows, list) else []
                    total = payload.get("total") if isinstance(payload, dict) else None
                    if total is None and isinstance(data, dict):
                        total = data.get("total")
                    query = parse_qs(urlsplit(response.url).query)
                    last_query = {
                        "http": response.status,
                        "code": payload.get("code") if isinstance(payload, dict) else None,
                        "total": total,
                        "rows": len(rows),
                        "matching_rows": sum(1 for item in rows if task_name in str(item)),
                        "query_task_name": query.get("taskName"),
                    }
                except PlaywrightTimeoutError:
                    # Some task-list versions filter already loaded rows in the browser.
                    pass
            else:
                self.page.reload(wait_until="domcontentloaded")
            row = self.row(task_name)
            if row.count():
                state = row.inner_text()
                if "成功" in state:
                    return state
                if "失败" in state:
                    raise AssertionError(f"Export task failed: {task_name}: {state}")
            remaining_ms = int((deadline - time.monotonic()) * 1000)
            if remaining_ms > 0:
                self.page.wait_for_timeout(min(poll_interval_ms, remaining_ms))
        raise TimeoutError(
            "[AUTOMATION OBSERVATION] exportTask/list did not return a matching task within the poll window: "
            f"task_name={task_name}; last_task_list_query={last_query}"
        )

    def download(self, task_name: str, destination: Path) -> Path:
        self.wait_for_success(task_name)
        with self.page.expect_download(timeout=120000) as download_info:
            self.row(task_name).get_by_text("下载", exact=True).click()
        download_info.value.save_as(str(destination))
        return destination
