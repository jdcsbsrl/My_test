"""Offline Phase 3B batch 3 ordering evidence contracts."""

from decimal import Decimal
from types import SimpleNamespace

import pytest

from modules.auto_test.core.sales_order_sort_audit import (
    InvalidSortValue,
    SalesOrderSortAuditor,
    SORT_FIELDS,
    normalize_sort_value,
)

MONEY = next(f for f in SORT_FIELDS if f.value_kind == "decimal")
TIME = next(f for f in SORT_FIELDS if f.value_kind == "datetime")


class Pages(SalesOrderSortAuditor):
    def __init__(self, pages, *, size=2, budget=2):
        super().__init__(None, "test", page_size=size, max_pages=budget)
        self.pages = pages
        self.reads = []

    def _query_page(self, field, direction, page_num):
        self.reads.append(page_num)
        entry = self.pages[page_num]
        if isinstance(entry, BaseException):
            raise entry
        values, total = entry
        return [{"orderNo": str(page_num * 100 + i), field.response_key: v} for i, v in enumerate(values)], total


def audit(pages, direction="asc", **kwargs):
    return Pages(pages, **kwargs)._audit_direction(MONEY, direction, {}, {}, {})


@pytest.mark.parametrize(
    "pages,direction,status",
    [
        pytest.param({1: ([1, 2], 2)}, "asc", "pass", id="S01"),
        pytest.param({1: ([2, 1], 2)}, "desc", "pass", id="S02"),
        pytest.param({1: ([2, 1], 2)}, "asc", "fail_nonmonotonic", id="S03"),
        pytest.param({1: ([1, 4], 4), 2: ([3, 5], 4)}, "asc", "fail_nonmonotonic", id="S04"),
        pytest.param({1: ([1, 1], 3), 2: ([2], 3)}, "asc", "pass", id="S05"),
        pytest.param({1: ([1, 1], 2)}, "asc", "inconclusive_insufficient_variation", id="S06"),
        pytest.param({1: ([], 0)}, "asc", "inconclusive_insufficient_values", id="S07-empty"),
        pytest.param({1: ([1], 1)}, "asc", "inconclusive_insufficient_values", id="S07-single"),
        pytest.param({1: ([None, 1], 2)}, "asc", "inconclusive_null_ordering", id="S09"),
        pytest.param({1: (["2", 10], 2)}, "asc", "pass", id="S10"),
        pytest.param({1: (["0.100000000000000001", "0.100000000000000002"], 2)}, "asc", "pass", id="S11"),
        pytest.param({1: (["NaN", 1], 2)}, "asc", "inconclusive_unparseable_values", id="S14"),
        pytest.param({1: ([2, 1], 4), 2: PermissionError()}, "asc", "fail_nonmonotonic", id="S21"),
    ],
)
def test_observed_ordering(pages, direction, status):
    result = audit(pages, direction)
    assert result["status"] == status
    assert result["full_result_ordering"] == "UNCONFIRMED"


def test_null_placement_has_no_confirmed_policy():
    result = audit({1: ([1, None], 2)})
    assert result["status"] == "inconclusive_null_ordering"
    assert result["null_ordering"] == "unconfirmed"


def test_time_offsets_and_precision():
    assert normalize_sort_value(TIME, "2026-01-01T08:00:00+08:00") == normalize_sort_value(TIME, "2026-01-01T00:00:00Z")
    assert normalize_sort_value(MONEY, "0.100000000000000001") == Decimal("0.100000000000000001")
    with pytest.raises(InvalidSortValue):
        normalize_sort_value(MONEY, "Infinity")
    with pytest.raises(InvalidSortValue):
        normalize_sort_value(TIME, "invalid")


def test_missing_identity_duplicates_and_missing_field():
    auditor = Pages({1: ([1, 2], 2)}, size=3)
    auditor._query_page = lambda *_: (
        [{"orderNo": "A", MONEY.response_key: 1}, {"orderNo": "A", MONEY.response_key: 2}, {MONEY.response_key: 3}],
        3,
    )
    result = auditor._audit_direction(MONEY, "asc", {}, {}, {})
    assert result["status"] == "inconclusive_order_identity"
    assert result["duplicate_order_count"] == result["missing_identity_count"] == 1
    auditor._query_page = lambda *_: ([{"orderNo": "A"}, {"orderNo": "B", MONEY.response_key: 2}], 2)
    assert auditor._audit_direction(MONEY, "asc", {}, {}, {})["status"] == "inconclusive_unparseable_values"


def test_snapshot_change_budget_and_nonadjacent_tail():
    result = audit({1: ([10, 20], 10), 2: ([30, 40], 10), 5: ([1, 2], 10)})
    assert result["status"] == "pass" and result["inversions"] == 0
    assert result["sampled_pages"] == [1, 2, 5]
    assert result["full_result_ordering"] == "UNCONFIRMED" and result["stop_reason"] == "page_budget"
    changed = audit({1: ([1, 2], 4), 2: ([3, 4], 5), 3: ([5], 5)})
    assert changed["status"] == "inconclusive_snapshot_changed" and changed["total_changed"]


def test_catalog_failure_does_not_hide_other_fields():
    country = next(f for f in SORT_FIELDS if f.value_kind == "country")
    auditor = Pages({1: ([1, 2], 2)}, size=3)

    def denied():
        raise PermissionError()

    auditor._load_country_codes = denied
    report = auditor.run([country, MONEY], directions=["asc"])
    assert [r["status"] for r in report["results"]] == ["inconclusive_catalog_unavailable", "pass"]


def test_requested_ordering_parameters():
    client = SimpleNamespace(post=lambda *a, **k: None)
    auditor = SalesOrderSortAuditor(client, "test", page_size=2)
    calls = []
    auditor._post_json = lambda path, payload: calls.append((path, payload)) or {
        "data": {"rows": [], "tableDataInfo": {"total": 0}}
    }
    auditor._query_page(MONEY, "desc", 2)
    assert calls[0][1]["orderByColumn"] == MONEY.order_by_column
    assert calls[0][1]["isAsc"] == "desc" and calls[0][1]["pageNum"] == 2


import os
import subprocess
import sys
import uuid
import json
from pathlib import Path


@pytest.mark.parametrize(
    "mode,exit_code,overall,status",
    [
        pytest.param("normal", 0, "passed", "pass", id="S24"),
        pytest.param("failure", 1, "failed", "fail_nonmonotonic", id="S25"),
        pytest.param("missing", 0, "warning", "inconclusive_unparseable_values", id="S26"),
        pytest.param("boundary", 1, "failed", "fail_nonmonotonic", id="S33"),
    ],
)
def test_real_cli_with_local_session(mode, exit_code, overall, status):
    root = Path(__file__).resolve().parents[2]
    work = root / ".runtime" / "cache" / ("phase3b3-cli-" + uuid.uuid4().hex)
    work.mkdir(parents=True)
    script = work / "run_local.py"
    script.write_text(
        """
import os
import runpy
import sys
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from modules.auto_test.core.sales_order_sort_audit import SORT_FIELDS

class Response:
    def __init__(self, data):
        self.data = data
    def raise_for_status(self):
        pass
    def json(self):
        return self.data

class Client:
    def post(self, path, *, json, timeout):
        mode = os.environ["SORT_LOCAL_MODE"]
        n = json["pageNum"]
        if mode == "failure" and n == 2:
            raise PermissionError("local denial")
        values = [3, 1] if mode == "failure" else [2*n-1, 2*n]
        if mode == "boundary":
            values = {1: [1, 5], 2: [2, 3], 3: [6, 7]}[n]
        rows = [{"orderNo": str(2*n+i), "orderPriceAmount": v} for i, v in enumerate(values)]
        if mode == "missing":
            for row in rows:
                row.pop("orderPriceAmount")
        total = (7 if n == 3 else 6) if mode == "boundary" else 4
        return Response({"code": 200, "data": {"rows": rows, "tableDataInfo": {"total": total}}})

@contextmanager
def session(env):
    yield Client()

sys.argv = ["auto_test", "sort-audit", "--env", "test", "--field", SORT_FIELDS[1].label,
            "--direction", "asc", "--page-size", "2", "--max-pages", "2", "--execute"]
with patch("modules.auto_test.core.regression_session.regression_session", session), \\
     patch("modules.trae_test.utils.runtime_paths.runtime_dir", lambda kind: Path(os.environ["SORT_LOCAL_ROOT"])):
    runpy.run_module("modules.auto_test", run_name="__main__")
""",
        encoding="utf-8",
    )
    env = os.environ.copy()
    env.update(
        SORT_LOCAL_MODE=mode,
        SORT_LOCAL_ROOT=str(work),
        PYTHONPATH=str(root),
        AUTO_TEST_AUTHORIZED="true",
        TEST_ENV="test",
        PYTHONIOENCODING="utf-8",
    )
    result = subprocess.run(
        [sys.executable, str(script)],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert result.returncode == exit_code, result.stdout + result.stderr
    reports = list((work / "sales_order_sort").glob("*.json"))
    assert len(reports) == 1
    report = json.loads(reports[0].read_text(encoding="utf-8"))
    assert report["overall"] == overall and report["results"][0]["status"] == status
    assert report["results"][0]["full_result_ordering"] == "UNCONFIRMED"
    assert reports[0].with_suffix(".md").is_file()
    if mode == "failure":
        assert report["results"][0]["read_error"] == "PermissionError"
    if mode == "boundary":
        assert report["results"][0]["boundary_inversions"] == 1
        assert report["results"][0]["total_changed"]


@pytest.mark.parametrize("total", [True, False, 1.5, -1, "NaN", "1.5"])
def test_invalid_total_is_not_silently_truncated(total):
    from modules.auto_test.core.sales_order_sort_audit import SortAuditError, extract_total_count

    with pytest.raises(SortAuditError):
        extract_total_count({"data": {"tableDataInfo": {"total": total}}})


def test_contradictory_total_cannot_prove_observed_page_completeness():
    result = audit({1: ([1, 2], 1)})
    assert result["pagination_contradiction"]
    assert result["status"] == "inconclusive_snapshot_changed"
    assert result["full_result_ordering"] == "UNCONFIRMED"


def audit_identified(pages, direction="asc"):
    auditor = Pages({})

    def query(field, _direction, number):
        entry = pages[number]
        if isinstance(entry, BaseException):
            raise entry
        values, total, identities = entry
        return [{"orderNo": key, field.response_key: value} for key, value in zip(identities, values)], total

    auditor._query_page = query
    return auditor._audit_direction(MONEY, direction, {}, {}, {})


@pytest.mark.parametrize(
    "tail",
    [
        pytest.param(([6, 7], 7, ["e", "f"]), id="S27-total"),
        pytest.param(([6, 7], 6, [None, "f"]), id="S28-missing-id"),
        pytest.param(([6, 7], 6, ["c", "f"]), id="S29-duplicate"),
        pytest.param(TimeoutError(), id="S30-timeout"),
    ],
)
def test_later_page_cannot_erase_confirmed_boundary_failure(tail):
    result = audit_identified({1: ([1, 5], 6, ["a", "b"]), 2: ([2, 3], 6, ["c", "d"]), 3: tail})
    assert result["status"] == "fail_nonmonotonic"
    assert result["boundary_inversions"] == 1 and result["inversions"] == 1
    if isinstance(tail, BaseException):
        assert result["read_error"] == "TimeoutError"
    elif tail[1] == 7:
        assert result["total_changed"]
    elif tail[2][0] is None:
        assert result["missing_identity_count"] == 1
    else:
        assert result["duplicate_order_count"] == 1


def test_incomparable_adjacent_pages_do_not_confirm_failure():
    result = audit_identified({1: ([1, 5], 4, ["a", "b"]), 2: ([2, 3], 5, ["c", "d"]), 3: ([6], 5, ["e"])})
    assert result["status"] == "inconclusive_snapshot_changed"
    assert result["boundary_inversions"] == 0
    assert result["unconfirmed_boundaries"][0] == {"pages": [1, 2], "reasons": ["total_changed"]}


def test_descending_confirmed_boundary_survives_later_change():
    result = audit_identified(
        {1: ([9, 4], 6, ["a", "b"]), 2: ([8, 6], 6, ["c", "d"]), 3: ([3, 2], 7, ["e", "f"])}, "desc"
    )
    assert result["status"] == "fail_nonmonotonic" and result["boundary_inversions"] == 1


@pytest.mark.parametrize(
    "total,tail,expected,reason",
    [
        pytest.param(4, [], 2, "too_few_rows", id="S34"),
        pytest.param(3, [], 1, "too_few_rows", id="S35"),
        pytest.param(4, [3], 2, "too_few_rows", id="S36"),
        pytest.param(3, [3, 4], 1, "too_many_rows", id="S37"),
        pytest.param(4, [3, 4], 2, None, id="S38"),
        pytest.param(3, [3], 1, None, id="S39"),
    ],
)
def test_expected_rows_for_each_requested_page(total, tail, expected, reason):
    result = audit({1: ([1, 2], total), 2: (tail, total)})
    if reason:
        assert result["status"] != "pass" and result["pagination_contradiction"]
        assert result["page_row_mismatches"] == [
            {"page": 2, "total": total, "expected_rows": expected, "actual_rows": len(tail), "reason": reason}
        ]
    else:
        assert result["status"] == "pass" and not result["page_row_mismatches"]


def test_noncontiguous_tail_checks_its_own_expected_rows():
    result = audit({1: ([1, 2], 7), 2: ([3, 4], 7), 4: ([], 7)})
    assert result["sampled_pages"] == [1, 2, 4]
    assert result["status"] == "inconclusive_snapshot_changed"
    assert result["page_row_mismatches"] == [
        {"page": 4, "total": 7, "expected_rows": 1, "actual_rows": 0, "reason": "too_few_rows"}
    ]


def test_confirmed_inversion_precedes_row_count_mismatch():
    result = audit({1: ([2, 1], 4), 2: ([], 4)})
    assert result["status"] == "fail_nonmonotonic" and result["pagination_contradiction"]


def test_unknown_total_keeps_short_page_contract():
    result = audit({1: ([1, 2], None), 2: ([3], None)})
    assert result["status"] == "pass" and not result["page_row_mismatches"]
    assert result["stop_reason"] == "short_page"


@pytest.mark.parametrize(
    "pages,direction,status,changes",
    [
        pytest.param(
            {1: ([1, 1], 8), 2: ([1, 1], 8), 4: ([0, 0], 8)}, "asc", "inconclusive_insufficient_variation", 0, id="S43"
        ),
        pytest.param({1: ([1, 1], 4), 2: ([2, 2], 4)}, "asc", "pass", 1, id="S44"),
        pytest.param({1: ([1, 1], 8), 2: ([1, 1], 8), 4: ([2, 3], 8)}, "asc", "pass", 1, id="S45"),
        pytest.param({1: ([1, 1], 4), 2: ([1, 1], 4)}, "asc", "inconclusive_insufficient_variation", 0, id="S46"),
        pytest.param({1: ([1, 1], 8), 2: ([1, 1], 8), 4: ([3, 2], 8)}, "asc", "fail_nonmonotonic", 1, id="S47"),
        pytest.param({1: ([3, 3], 8), 2: ([3, 3], 8), 4: ([2, 1], 8)}, "desc", "pass", 1, id="S48"),
    ],
)
def test_variation_uses_only_comparable_pairs(pages, direction, status, changes):
    result = audit(pages, direction)
    assert result["status"] == status and result["comparable_change_pairs"] == changes
    assert result["full_result_ordering"] == "UNCONFIRMED"
