"""Sales-order async export correlation and XLSX artifact verification.

Transport and authorization are supplied by the caller. Creation is invoked at most once.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
import zipfile
import zlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from modules.auto_test.core.execution_auth import ExecutionAuthorizationError, check_authorization
from modules.auto_test.core.execution_models import ExecutionContext
from modules.auto_test.core.export_task_pagination import collect_export_task_pages, validated_export_task_id
from modules.auto_test.core.pagination_contract import expected_rows_on_page
from modules.auto_test.core.sales_volume_contract import export_task_id
from modules.auto_test.core.test_data_lifecycle import (
    CleanupOwnershipError,
    DataOperationGrant,
    TestDataLifecycleManager,
)
from modules.trae_test.utils.runtime_paths import runtime_dir


class ExportEvidenceError(ValueError):
    """The available evidence cannot establish the requested association."""


@dataclass(frozen=True)
class SalesExportRun:
    """Current Harness context and explicitly configured tenant, independent of grants."""

    context: ExecutionContext
    tenant_id: str

    @classmethod
    def from_harness(cls, context: ExecutionContext) -> "SalesExportRun":
        if not isinstance(context, ExecutionContext):
            raise PermissionError("Export runtime context unavailable")
        tenants = {
            os.environ[key].strip()
            for key in ("TEST_TENANT_ID", "AUTO_TEST_TENANT_ID", "TENANT_ID")
            if os.environ.get(key, "").strip()
        }
        if len(tenants) != 1:
            raise PermissionError("Export runtime tenant unavailable or conflicting")
        return cls(context, tenants.pop())

    def verify(self, manager: TestDataLifecycleManager) -> None:
        current = self.from_harness(self.context)
        run_id = os.getenv("TEST_RUN_ID") or os.getenv("PYTEST_XDIST_TESTRUNUID")
        worker = os.getenv("PYTEST_XDIST_WORKER", "master")
        if (
            current.tenant_id != self.tenant_id
            or (run_id and run_id != self.context.run_id)
            or worker != self.context.worker_id
            or (manager.env, manager.run_id, manager.worker_id, manager.tenant_id, manager.simulation_only)
            != (
                self.context.environment,
                self.context.run_id,
                self.context.worker_id,
                self.tenant_id,
                self.context.simulation,
            )
        ):
            raise PermissionError("Export runtime identity mismatch")


def load_sales_export_grants() -> dict[str, DataOperationGrant]:
    """Consume only an explicitly supplied operator-controlled grant file. No grants are inferred."""
    location = os.getenv("SALES_EXPORT_GRANTS_FILE", "").strip()
    if not location:
        return {}
    path = Path(location)
    if not path.is_absolute() or location.startswith(("\\\\", "//")):
        raise PermissionError("Export grant input unavailable")
    try:
        if not path.is_file() or path.stat().st_size > 16384:
            raise ValueError
        rows = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(rows, list) or not rows:
            raise ValueError
        grants = {}
        for row in rows:
            if not isinstance(row, dict) or set(row) != {
                "environment",
                "run_id",
                "worker_id",
                "tenant_id",
                "operations",
                "authorized_by",
                "simulation_only",
            }:
                raise ValueError
            if (
                not all(
                    isinstance(row[k], str) and row[k].strip()
                    for k in ("environment", "run_id", "worker_id", "tenant_id", "authorized_by")
                )
                or not isinstance(row["simulation_only"], bool)
                or not isinstance(row["operations"], list)
                or len(row["operations"]) != 1
            ):
                raise ValueError
            operation = row["operations"][0]
            key = {
                "create:export:sales_order": "create:export:sales_order",
                "read": "read:sales_order_export_tasks",
            }.get(operation)
            if key is None or key in grants:
                raise ValueError
            grants[key] = DataOperationGrant(
                row["environment"],
                row["run_id"],
                row["worker_id"],
                row["tenant_id"],
                frozenset({operation}),
                row["authorized_by"],
                row["simulation_only"],
            )
        return grants
    except (OSError, ValueError, TypeError):
        raise PermissionError("Export grant input invalid") from None


def authorize_sales_export_creation(manager: TestDataLifecycleManager, run: SalesExportRun) -> None:
    """Require the existing scoped operation grant in addition to base authorization."""
    try:
        run.verify(manager)
        check_authorization()
    except ExecutionAuthorizationError:
        raise PermissionError("Export creation permission denied") from None
    grant = manager.operation_grants.get("create:export:sales_order")
    if (
        manager.env not in {"test", "uat"}
        or not isinstance(grant, DataOperationGrant)
        or grant.simulation_only != manager.simulation_only
        or not grant.authorized_by.strip()
        or "create:export:sales_order" not in grant.operations
        or grant.environment != manager.env
        or (grant.run_id, grant.worker_id, grant.tenant_id) != (manager.run_id, manager.worker_id, manager.tenant_id)
    ):
        raise PermissionError("Export creation permission denied")


def authorize_sales_export_read(manager: TestDataLifecycleManager, run: SalesExportRun) -> None:
    try:
        run.verify(manager)
        manager.authorize_source_read("sales_order_export_tasks", manager.env)
    except (ExecutionAuthorizationError, CleanupOwnershipError):
        raise PermissionError("Export read permission denied") from None


@dataclass(frozen=True)
class SalesExportScope:
    environment: str
    creator_id: str
    export_type: str
    conditions: Mapping[str, Any]
    task_name: str
    run_id: str
    template_fields: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if (
            self.environment not in {"test", "uat"}
            or not all(
                isinstance(v, str) and v.strip()
                for v in (self.creator_id, self.export_type, self.task_name, self.run_id)
            )
            or not isinstance(self.conditions, Mapping)
            or not self.conditions
        ):
            raise ValueError("Export scope requires environment, creator, type, conditions and run identity")


@dataclass(frozen=True)
class DownloadedExport:
    task_id: str
    content: bytes = field(repr=False)
    content_type: str = ""


@dataclass
class SalesExportResult:
    status: str
    reason: str
    task_id: str | None = None
    artifact: Path | None = None
    sha256: str | None = None
    events: list[str] = field(default_factory=list)


def _conditions(task: Mapping[str, Any]) -> Any:
    value = task.get("taskConditions")
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


def _task_matches(task: Mapping[str, Any], scope: SalesExportScope) -> bool:
    def normalized(value: Any) -> Any:
        if isinstance(value, str) and value.lstrip().startswith(("{", "[")):
            try:
                return json.loads(value)
            except ValueError:
                return value
        return value

    def same_json(left: Any, right: Any) -> bool:
        # Python considers True == 1. Request evidence must preserve JSON types.
        try:
            return json.dumps(left, sort_keys=True, allow_nan=False) == json.dumps(
                right, sort_keys=True, allow_nan=False
            )
        except (TypeError, ValueError):
            return False

    return (
        str(task.get("createBy") or "") == scope.creator_id
        and str(task.get("exportType") or "") == scope.export_type
        and same_json(_conditions(task), dict(scope.conditions))
        and all(
            key in task and same_json(normalized(task[key]), normalized(value))
            for key, value in scope.template_fields.items()
        )
        and ("environment" not in task or task["environment"] == scope.environment)
    )


def _task_identity(task: Mapping[str, Any]) -> str | None:
    """Validate every supplied identity alias; only absent aliases mean no ID."""
    try:
        return validated_export_task_id(task)
    except ValueError as exc:
        raise ExportEvidenceError(str(exc)) from exc


def _snapshot(fetch_page: Callable, page_size: int, max_pages: int) -> list[Mapping[str, Any]]:
    """Reuse task pagination while checking each page's own count and identity."""
    total_seen: int | None = None
    ids: set[str] = set()

    def checked_page(number: int, size: int) -> Mapping[str, Any]:
        nonlocal total_seen
        body = fetch_page(number, size)
        if isinstance(body, Mapping) and body.get("code") in (401, 403, "401", "403"):
            raise PermissionError("Task list permission denied")
        if not isinstance(body, Mapping) or body.get("code") != 200:
            raise ExportEvidenceError("task_list_unavailable")
        total, rows = body.get("total"), body.get("rows")
        if isinstance(total, bool) or not isinstance(total, int) or total < 0 or not isinstance(rows, list):
            raise ExportEvidenceError("invalid_task_page")
        if total_seen is not None and total != total_seen:
            raise ExportEvidenceError("task_list_changed")
        total_seen = total
        expected = expected_rows_on_page(total, number, size)
        if len(rows) != expected:
            raise ExportEvidenceError("incomplete_task_page")
        for row in rows:
            if not isinstance(row, Mapping):
                raise ExportEvidenceError("invalid_task_row")
            identity = _task_identity(row)
            if identity is None:
                raise ExportEvidenceError("missing_task_id")
            if identity in ids:
                raise ExportEvidenceError("duplicate_task_id")
            ids.add(identity)
        return body

    try:
        return collect_export_task_pages(checked_page, page_size=page_size, max_pages=max_pages)
    except ExportEvidenceError:
        raise
    except ValueError as exc:
        raise ExportEvidenceError("task_pagination_incomplete") from exc


def _created_id(response: Mapping[str, Any]) -> str | None:
    data = response.get("data")
    if isinstance(data, Mapping):
        return _task_identity(data)
    if data is not None:
        raise ExportEvidenceError("invalid_task_id")
    return None


def _response_code(value: Any) -> int | None:
    """Accept only explicit integer or decimal-string response codes."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value in {"0", "200", "401", "403", "500"}:
        return int(value)
    return None


def _verify_xlsx(content: bytes, content_type: str) -> str:
    if (
        not content
        or content_type.lower().split(";", 1)[0].strip()
        in {
            "text/html",
            "application/json",
            "text/plain",
        }
        or not content.startswith(b"PK\x03\x04")
    ):
        raise ExportEvidenceError("not_xlsx")
    try:
        with zipfile.ZipFile(BytesIO(content)) as archive:
            if archive.testzip() is not None:
                raise ExportEvidenceError("corrupt_xlsx")
        book = load_workbook(BytesIO(content), read_only=True, data_only=True)
        try:
            if not book.worksheets:
                raise ExportEvidenceError("empty_workbook_structure")
            for sheet in book.worksheets:
                for _ in sheet.iter_rows(values_only=True):
                    pass
        finally:
            book.close()
    except (
        OSError,
        ValueError,
        KeyError,
        EOFError,
        SyntaxError,
        TypeError,
        zipfile.BadZipFile,
        zlib.error,
        InvalidFileException,
    ) as exc:
        raise ExportEvidenceError("corrupt_xlsx") from exc
    return hashlib.sha256(content).hexdigest()


def verify_sales_export_file(path: Path) -> str:
    """Verify the structure of an already bound download and return its digest."""
    return _verify_xlsx(path.read_bytes(), "")


def run_sales_export(
    scope: SalesExportScope | Callable[[], SalesExportScope],
    *,
    authorize_create: Callable[[], None],
    authorize_read: Callable[[], None],
    create: Callable[[], Mapping[str, Any]],
    fetch_page: Callable,
    download: Callable[[Mapping[str, Any]], DownloadedExport],
    page_size: int = 100,
    max_pages: int = 20,
    max_polls: int = 20,
    poll_seconds: float = 3,
    max_download_attempts: int = 3,
    max_queries: int = 100,
    sleep: Callable[[float], None] = time.sleep,
    status_map: Mapping[str, str] | None = None,
) -> SalesExportResult:
    """Create once, correlate using a complete snapshot, then poll and verify the bound file.

    Existing shared task-list observations associate 1 with a published file and 2
    with an error description. Sales-specific state semantics remain unverified.
    Additional states require an explicitly supplied, independently confirmed mapping.
    """
    if min(page_size, max_pages, max_polls, max_download_attempts, max_queries) < 1 or poll_seconds < 0:
        raise ValueError("Invalid export query budget")
    states = {"1": "success", "2": "failed"} if status_map is None else dict(status_map)
    events: list[str] = []
    task_id: str | None = None
    explicit_id: str | None = None
    queries = 0

    def result(status: str, reason: str, **kwargs: Any) -> SalesExportResult:
        return SalesExportResult(status, reason, task_id, events=list(events), **kwargs)

    def authorized_page(number: int, size: int) -> Mapping[str, Any]:
        nonlocal queries
        authorize_read()
        if queries >= max_queries:
            raise ExportEvidenceError("query_budget_exhausted")
        queries += 1
        return fetch_page(number, size)

    try:
        authorize_create()
        previous = {export_task_id(t) for t in _snapshot(authorized_page, page_size, max_pages)}
        events.append("baseline_complete")
        authorize_create()
    except PermissionError:
        return result("BLOCKED", "authorization_denied")
    except (OSError, ExportEvidenceError) as exc:
        return result("PARTIAL", type(exc).__name__ if not isinstance(exc, ExportEvidenceError) else str(exc))

    # A transport failure can occur after the server accepted the request. Never replay it.
    try:
        response = create()
    except PermissionError:
        return result("BLOCKED", "creation_permission_denied")
    except (OSError, TimeoutError):
        events.append("creation_outcome_unknown")
    else:
        if not isinstance(response, Mapping):
            events.append("creation_outcome_unknown")
        else:
            raw_code = response.get("code")
            code = _response_code(raw_code)
            if code in {401, 403}:
                return result("BLOCKED", "creation_permission_denied")
            try:
                task_id = _created_id(response)
            except ExportEvidenceError as exc:
                events.append("creation_identity_invalid")
                return result("PARTIAL", str(exc))
            explicit_id = task_id
            if isinstance(raw_code, bool):
                events.append("creation_outcome_unknown")
                return result("PARTIAL", "invalid_creation_code")
            if code not in {0, 200}:
                events.append("creation_outcome_unknown")
            else:
                events.append("creation_acknowledged" if task_id else "creation_id_unavailable")
    if callable(scope):
        try:
            scope = scope()
        except (ValueError, KeyError, TypeError):
            return result("PARTIAL", "creation_request_evidence_missing")
        events.append("request_scope_captured")
    if task_id in previous:
        return result("PARTIAL", "creation_id_preexisting")

    for attempt in range(max_polls):
        try:
            tasks = _snapshot(authorized_page, page_size, max_pages)
        except PermissionError:
            return result("BLOCKED", "task_list_permission_denied")
        except (OSError, ExportEvidenceError) as exc:
            detail = str(exc) if isinstance(exc, ExportEvidenceError) else type(exc).__name__
            events.append("task_list_unavailable:" + detail)
            if detail == "query_budget_exhausted":
                return result("PARTIAL", detail)
            if attempt + 1 < max_polls:
                sleep(poll_seconds)
            continue
        candidates = [
            t
            for t in tasks
            if export_task_id(t) not in previous
            and _task_matches(t, scope)
            and (export_task_id(t) == explicit_id if explicit_id else t.get("taskName") == scope.task_name)
        ]
        if len(candidates) > 1:
            return result("PARTIAL", "ambiguous_task")
        if candidates:
            task = candidates[0]
            found_id = export_task_id(task)
            if task_id and found_id != task_id:
                return result("PARTIAL", "task_identity_mismatch")
            task_id = found_id
            if "task_associated" not in events:
                events.append("task_associated")
            state = states.get(str(task.get("status")), "unconfirmed")
            if state == "failed":
                events.append("task_failed")
                return result("FAIL", "task_failed")
            if state in {"cancelled", "expired"}:
                return result("PARTIAL", "task_" + state)
            if state == "success" and task.get("fileUrl"):
                events.append("task_completed")
                if task.get("fileTaskId") is not None and str(task["fileTaskId"]) != task_id:
                    return result("PARTIAL", "file_task_mismatch")
                for download_attempt in range(max_download_attempts):
                    try:
                        authorize_read()
                        artifact = download(task)
                        if artifact.task_id != task_id:
                            return result("PARTIAL", "file_task_mismatch")
                        digest = _verify_xlsx(artifact.content, artifact.content_type)
                        break
                    except PermissionError:
                        return result("BLOCKED", "download_permission_denied")
                    except (OSError, ExportEvidenceError) as exc:
                        reason = str(exc) if isinstance(exc, ExportEvidenceError) else "download_unavailable"
                        events.append("download_retryable:" + reason)
                        if download_attempt + 1 == max_download_attempts:
                            return result("PARTIAL", reason)
                        sleep(poll_seconds)
                run_key = hashlib.sha256(scope.run_id.encode("utf-8")).hexdigest()[:16]
                directory = runtime_dir("downloads") / "runs" / run_key / "sales_order_exports"
                directory.mkdir(parents=True, exist_ok=True)
                path = directory / (uuid.uuid4().hex + ".xlsx")
                with path.open("xb") as output:
                    output.write(artifact.content)
                events.append("task_file_verified")
                return result("PASS", "task_file_verified", artifact=path, sha256=digest)
            events.append("file_pending" if state == "success" else "state_" + state)
        else:
            events.append("task_not_uniquely_observed")
        if attempt + 1 < max_polls:
            sleep(poll_seconds)
    return result("PARTIAL", "poll_budget_exhausted")
