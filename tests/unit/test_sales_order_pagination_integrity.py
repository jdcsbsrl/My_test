"""Phase 3B 首批分页完整性离线反例及 UI 证据边界。"""

from contextlib import nullcontext

import pytest

import modules.auto_test.core.sales_order_delivery_status_regression as regression
from modules.auto_test.tests.test_pagination_requirement_1004106 import _verify_page_identity
from tests.unit.test_sales_order_delivery_status_regression import _Client


def row(number, status="20"):
    return {"orderNo": str(number), "deliveryStatus": status}


@pytest.mark.parametrize(
    "pages,max_pages,status,complete,reason",
    [
        ([([], 0)], 2, "NO_SAMPLE", True, None),
        ([([row(1)], 1)], 2, "PASS", True, None),
        ([([row(1)], 1)], 2, "PASS", True, None),
        ([([row(1), row(2)], 2)], 2, "PASS", True, None),
        ([([row(1), row(2)], 3), ([row(3)], 3)], 2, "PASS", True, None),
        ([([row(1), row(2)], 5), ([row(3), row(4)], 5), ([row(5)], 5)], 3, "PASS", True, None),
        ([([row(1), row(1)], 2)], 2, "PARTIAL", False, "DUPLICATE_ORDER_NO"),
        ([([row(1), row(2)], 4), ([row(2), row(3)], 4)], 2, "PARTIAL", False, "DUPLICATE_ORDER_NO"),
        ([([row(1), row(2)], 4), ([row(1), row(2)], 4)], 2, "PARTIAL", False, "DUPLICATE_ORDER_NO"),
        (
            [([{"deliveryStatus": "20"}, row(2)], 3), ([{"deliveryStatus": "20"}], 3)],
            2,
            "PARTIAL",
            False,
            "MISSING_ORDER_NO",
        ),
        ([([row(1), row(2)], 4), ([], 4)], 2, "PARTIAL", False, "EMPTY_PAGE_BEFORE_TOTAL"),
        ([([row(1), row(2)], 5), ([row(3), row(4)], 4)], 3, "PARTIAL", False, "TOTAL_CHANGED"),
        ([([row(1), row(2)], 4), ([row(3), row(4)], 5)], 3, "PARTIAL", False, "TOTAL_CHANGED"),
        ([([row(1), row(2)], 1)], 3, "PARTIAL", False, "ROWS_EXCEED_TOTAL"),
        ([([row(1), row(2)], 5)], 1, "PARTIAL", False, "MAX_PAGES"),
        ([([row(1), row(2)], 4), TimeoutError("simulated")], 3, "BLOCKED", False, None),
        ([([row(1), row(2)], None), ([row(3)], None)], 3, "PASS", True, None),
        ([([row(1, "30"), row(2)], 5), ([row(3), row(4)], 4)], 3, "FAIL", False, "TOTAL_CHANGED"),
    ],
    ids=[f"P{i:02d}" for i in range(1, 19)],
)
def test_pagination_matrix(pages, max_pages, status, complete, reason):
    client = _Client(pages)
    result = regression.query_status(client, "sim", "20", 2, max_pages)
    assert result["status"] == status
    assert result["complete"] is complete
    assert result["pages_checked"] == sum(not isinstance(p, Exception) for p in pages)
    if reason:
        assert reason in result["integrity_reasons"]
    if status == "BLOCKED":
        assert result["stop_reason"] == "QUERY_TIMEOUT"
    if reason == "TOTAL_CHANGED":
        assert result["first_total"] == pages[0][1]
        assert result["last_total"] == pages[-1][1]
        assert result["total_changed"] is True
        assert [x["total"] for x in result["total_observations"]] == [p[1] for p in pages]


def test_P01_transient_empty_preserves_existing_semantics():
    result = regression.query_status(_Client([([], 0)]), "sim", "10", 2, 1)
    assert result["status"] == "EMPTY_OK" and not result["row_status_verified"]


def test_P19_P20_ui_identity_remains_unconfirmed_or_partial():
    first = {"rows_fingerprint": "a", "identity_fingerprints": ["1", "2"]}
    second = {"rows_fingerprint": "b", "identity_fingerprints": ["3", "4"]}
    assert _verify_page_identity(first, second, 4, 2, None)[0] == "PARTIAL"
    assert _verify_page_identity(first, second, 5, 2, "confirmed_key")[0] == "PARTIAL"
    assert _verify_page_identity(first, first, 4, 2, None)[0] == "FAIL"


def test_P21_existing_run_and_report_contract(monkeypatch):
    client = _Client([([row(1)], 1)])
    monkeypatch.setattr(regression, "regression_session", lambda env: nullcontext(client))
    report = regression.run("test", 2, 1, ["20"])
    result = report["results"][0]
    assert report["overall"] == "PASS" and report["read_only"]
    assert {
        "label",
        "select_type",
        "select_flag",
        "status",
        "pages_checked",
        "rows_checked",
        "reported_total",
        "complete",
        "missing_status_count",
        "mismatch_count",
        "duplicate_order_count",
        "missing_order_no_count",
        "observed_status_counts",
        "row_status_verified",
    } <= result.keys()


@pytest.mark.parametrize(
    "pages,old_result",
    [
        ([([row(1), row(2)], 5), ([row(3), row(4)], 4)], ("PASS", 4, 4, True)),
        ([([row(1), row(2)], 1)], ("PASS", 2, 1, True)),
    ],
    ids=["decreasing-total", "overfull-first-page"],
)
def test_P22_known_old_false_pass_is_corrected(pages, old_result):
    result = regression.query_status(_Client(pages), "sim", "20", 2, 3)
    actual = tuple(result[k] for k in ("status", "rows_checked", "reported_total", "complete"))
    assert actual != old_result
    assert actual[0] == "PARTIAL" and actual[3] is False
    assert result["integrity_reasons"] and result["stop_reason"] == "INCONSISTENT_PAGINATION"


@pytest.mark.parametrize("total,rows", [(True, [row(1)]), (False, []), (1.9, [row(1)])], ids=["P23", "P24", "P25"])
def test_invalid_total_is_blocked(total, rows):
    with pytest.raises(regression.ResponseShapeError):
        regression.extract_page({"data": {"rows": rows, "total": total}})
    result = regression.query_status(_Client([(rows, total)]), "sim", "20", 2, 2)
    assert result["status"] == "BLOCKED" and result["complete"] is False
    assert result["error_type"] == "ResponseShapeError"
    assert result["first_total"] is result["last_total"] is result["reported_total"] is None
    assert result["total_observations"] == [] and result["pages_checked"] == 0


def test_P26_fraction_on_later_page_is_not_truncated():
    result = regression.query_status(_Client([([row(1), row(2)], 4), ([row(3), row(4)], 4.9)]), "sim", "20", 2, 3)
    assert result["status"] == "BLOCKED" and not result["complete"]
    assert result["error_type"] == "ResponseShapeError" and result["failed_page"] == 2
    assert result["total_observations"] == [{"page": 1, "total": 4}]
    assert result["first_total"] == result["last_total"] == result["reported_total"] == 4
    assert result["rows_checked"] == 2


@pytest.mark.parametrize(
    "total",
    [-1, "-1", float("nan"), float("inf"), float("-inf"), 1.0, "1.9", "NaN", "1_0"],
    ids=[
        "negative",
        "negative-string",
        "nan",
        "inf",
        "negative-inf",
        "integral-float",
        "decimal-string",
        "nan-string",
        "underscore",
    ],
)
def test_P27_invalid_total_shapes(total):
    with pytest.raises(regression.ResponseShapeError):
        regression.extract_page({"data": {"rows": [], "total": total}})


@pytest.mark.parametrize("total,expected", [("1", 1), ("  +12  ", 12), ("0", 0), (0, 0), (12, 12)])
def test_P28_integer_totals_remain_compatible(total, expected):
    assert regression.extract_page({"data": {"rows": [], "total": total}}) == ([], expected)
    assert regression.extract_page({"data": {"rows": None, "total": "0"}}) == ([], 0)


def test_P29_run_cannot_pass_invalid_total(monkeypatch):
    client = _Client([([row(1)], 1.9)])
    monkeypatch.setattr(regression, "regression_session", lambda env: nullcontext(client))
    report = regression.run("test", 2, 1, ["20"])
    assert report["overall"] == "INCOMPLETE"
    assert report["results"][0]["status"] == "BLOCKED"


def test_P30_confirmed_mismatch_precedes_later_invalid_total():
    result = regression.query_status(_Client([([row(1, "30"), row(2)], 4), ([row(3), row(4)], 4.9)]), "sim", "20", 2, 3)
    assert result["status"] == "FAIL" and not result["complete"]
    assert result["mismatch_count"] == 1 and result["error_type"] == "ResponseShapeError"
    assert result["total_observations"] == [{"page": 1, "total": 4}]


@pytest.mark.parametrize(
    "totals,first,last,reported,changed,reasons",
    [
        ((4, None), 4, None, 4, False, ["TOTAL_AVAILABILITY_CHANGED"]),
        ((None, 4), 4, 4, 4, False, ["TOTAL_AVAILABILITY_CHANGED"]),
        ((4, 5), 4, 5, 5, True, ["TOTAL_CHANGED"]),
        ((None, None), None, None, None, False, []),
    ],
    ids=["P31", "P32", "P33", "P34"],
)
def test_total_observation_summary(totals, first, last, reported, changed, reasons):
    second_rows = [row(3)] if totals == (None, None) else [row(3), row(4)]
    result = regression.query_status(
        _Client([([row(1), row(2)], totals[0]), (second_rows, totals[1])]), "sim", "20", 2, 2
    )
    assert result["first_total"] == first and result["last_total"] == last
    assert result["reported_total"] == reported and result["total_changed"] is changed
    assert result["total_observations"] == [{"page": i, "total": t} for i, t in enumerate(totals, 1)]
    assert result["integrity_reasons"] == reasons
    assert result["status"] == ("PARTIAL" if reasons else "PASS")


def test_P35_first_request_failure_has_no_observations():
    result = regression.query_status(_Client([OSError("simulated")]), "sim", "20", 2, 2)
    assert result["status"] == "BLOCKED" and result["pages_checked"] == 0
    assert result["first_total"] is result["last_total"] is result["reported_total"] is None
    assert result["total_observations"] == [] and result["failed_page"] == 1


@pytest.mark.parametrize(
    "order,status,reason",
    [
        ({"deliveryStatus": "20"}, "PARTIAL", "MISSING_ORDER_NO"),
        (row(1), "PASS", None),
        ({"deliveryStatus": "30"}, "FAIL", "MISSING_ORDER_NO"),
        ({"deliveryStatus": "10"}, "PARTIAL", "MISSING_ORDER_NO"),
    ],
    ids=["P36", "P37", "P38", "P39"],
)
def test_single_page_identity_contract(order, status, reason):
    flag = "10" if order.get("deliveryStatus") == "10" else "20"
    result = regression.query_status(_Client([([order], 1)]), "sim", flag, 500, 1)
    assert result["status"] == status
    assert result["complete"] is (reason is None)
    if reason:
        assert reason in result["integrity_reasons"] and result["missing_order_no_count"] == 1
