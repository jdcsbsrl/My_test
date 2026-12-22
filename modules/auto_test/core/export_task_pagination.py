"""Shared pagination for export-task list responses."""

from collections.abc import Callable, Mapping
from typing import Any

from modules.auto_test.core.pagination_contract import expected_rows_on_page


def validated_export_task_id(task: Mapping[str, Any]) -> str | None:
    """Check every supplied task identity alias, preserving JSON types."""
    identities = set()
    for key in ("id", "taskId", "exportTaskId"):
        if key not in task:
            continue
        value = task[key]
        if (
            isinstance(value, bool)
            or not isinstance(value, (str, int))
            or not str(value).strip()
            or str(value) != str(value).strip()
        ):
            raise ValueError("invalid_task_id")
        identities.add(str(value))
    if len(identities) > 1:
        raise ValueError("conflicting_task_ids")
    return next(iter(identities), None)


def collect_export_task_pages(
    fetch_page: Callable[[int, int], Mapping[str, Any]], *, page_size: int = 100, max_pages: int = 200
) -> list[Mapping[str, Any]]:
    """Collect complete pages. Task identity and permission checks belong to callers."""
    if type(page_size) is not int or page_size < 1 or type(max_pages) is not int or max_pages < 1:
        raise ValueError("Invalid export task pagination limits")
    tasks = []
    first_total = None
    for page in range(1, max_pages + 1):
        body = fetch_page(page, page_size)
        if not isinstance(body, Mapping) or body.get("code") != 200:
            raise ValueError("Task list returned an invalid response")
        total, rows = body.get("total"), body.get("rows")
        if rows is None and type(total) is int and total == 0:
            rows = []
        if type(total) is not int or total < 0 or not isinstance(rows, list):
            raise ValueError("Task list returned an invalid response")
        if first_total is None:
            first_total = total
        elif total != first_total:
            raise ValueError("Task list total changed during pagination")
        expected = expected_rows_on_page(total, page, page_size)
        if len(rows) != expected or not all(isinstance(row, Mapping) for row in rows):
            raise ValueError("Task pagination page count or rows are invalid")
        tasks.extend(rows)
        if len(tasks) == total:
            return tasks
    raise ValueError("Task pagination exceeded its safety limit")
