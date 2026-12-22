"""Cross-domain export-task pagination contracts using synthetic pages."""

import pytest

from modules.auto_test.core.export_task_pagination import collect_export_task_pages
from modules.auto_test.core.sales_volume_contract import list_export_tasks


def test_task_pages_must_have_a_stable_total():
    pages = [
        {"code": 200, "total": 3, "rows": [{"id": 1}, {"id": 2}]},
        {"code": 200, "total": 2, "rows": []},
    ]
    with pytest.raises(ValueError, match="total changed"):
        list_export_tasks(lambda number, size: pages[number - 1], page_size=2)


def test_task_pages_cannot_exceed_reported_total():
    with pytest.raises(ValueError, match="page count"):
        list_export_tasks(lambda number, size: {"code": 200, "total": 1, "rows": [{"id": 1}, {"id": 2}]})


def test_task_pages_preserve_empty_and_complete_results():
    assert list_export_tasks(lambda number, size: {"code": 200, "total": 0, "rows": []}) == []
    pages = [
        {"code": 200, "total": 3, "rows": [{"id": 1}, {"id": 2}]},
        {"code": 200, "total": 3, "rows": [{"id": 3}]},
    ]
    assert list_export_tasks(lambda number, size: pages[number - 1], page_size=2) == [{"id": 1}, {"id": 2}, {"id": 3}]


@pytest.mark.parametrize("limits", [{"page_size": 0}, {"max_pages": 0}, {"page_size": True}])
def test_invalid_pagination_limits_are_rejected(limits):
    with pytest.raises(ValueError, match="limits"):
        collect_export_task_pages(lambda *_: pytest.fail("must not fetch"), **limits)


@pytest.mark.parametrize(
    "body",
    [
        {"code": 200, "total": True, "rows": []},
        {"code": 200, "total": -1, "rows": []},
        {"code": 200, "total": 1, "rows": [None]},
        {"code": 500, "total": 0, "rows": []},
    ],
)
def test_invalid_task_pages_are_rejected(body):
    with pytest.raises(ValueError):
        collect_export_task_pages(lambda *_: body)


def test_page_budget_does_not_return_partial_tasks():
    with pytest.raises(ValueError, match="safety limit"):
        collect_export_task_pages(lambda *_: {"code": 200, "total": 2, "rows": [{"id": 1}]}, page_size=1, max_pages=1)


def test_empty_null_rows_are_supported():
    assert collect_export_task_pages(lambda *_: {"code": 200, "total": 0, "rows": None}) == []
