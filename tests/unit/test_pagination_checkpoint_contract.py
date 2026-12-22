"""Offline checks for the 1004106 pagination identity evidence adapter."""

from __future__ import annotations

import hashlib
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from playwright.sync_api import Error as PlaywrightError

from modules.auto_test.tests.test_pagination_requirement_1004106 import (
    _full_page_2000_checkpoint_result,
    _navigation_checkpoint_status,
    _row_count_checkpoint_result,
    _response_summary,
    _snapshot_evidence_status,
    _verify_page_identity,
)


def _response(rows, total):
    request = SimpleNamespace(post_data_json={"pageSize": 2, "pageNum": 1}, url="https://local.test/list")
    return SimpleNamespace(
        request=request,
        url="https://local.test/list",
        status=200,
        headers={"content-type": "application/json"},
        json=lambda: {"code": 0, "total": total, "rows": rows},
    )


def _identity(value):
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()


def test_pagination_identity_requires_a_business_key_for_cross_page_proof():
    first = _response_summary(_response([{"record_id": 1}, {"record_id": 2}], 3))
    second = _response_summary(_response([{"record_id": 3}], 3))

    status, reason = _verify_page_identity(first, second, total=3, size=2, field=None)

    assert status == "PARTIAL"
    assert "unique-key" in reason


def test_pagination_identity_detects_overlap_and_missing_rows():
    first = _response_summary(_response([{"record_id": 1}, {"record_id": 2}], 3), "record_id")
    overlap = _response_summary(_response([{"record_id": 2}], 3), "record_id")
    missing = _response_summary(_response([{"record_id": 3}], 4), "record_id")

    overlap_status, overlap_reason = _verify_page_identity(first, overlap, total=3, size=2, field="record_id")
    missing_status, missing_reason = _verify_page_identity(first, missing, total=4, size=2, field="record_id")

    assert overlap_status == "FAIL" and "overlap" in overlap_reason
    assert missing_status == "FAIL" and "every unique record" in missing_reason


def test_pagination_identity_limits_coverage_to_observed_pages():
    first = _response_summary(_response([{"record_id": 1}, {"record_id": 2}], 5), "record_id")
    second = _response_summary(_response([{"record_id": 3}, {"record_id": 4}], 5), "record_id")

    status, reason = _verify_page_identity(first, second, total=5, size=2, field="record_id")

    assert status == "PARTIAL"
    assert "first two pages" in reason


def test_pagination_identity_marks_single_page_as_not_applicable():
    status, reason = _verify_page_identity(None, None, total=20, size=20, field="record_id")

    assert status == "NOT_APPLICABLE"
    assert "no second page" in reason


def test_response_summary_hashes_business_keys_instead_of_persisting_them():
    summary = _response_summary(_response([{"record_id": "ORDER-PRIVATE-1"}], 1), "record_id")

    assert summary["identity_fingerprints"] == [_identity("ORDER-PRIVATE-1")]
    assert "ORDER-PRIVATE-1" not in str(summary)


def test_row_count_failure_is_not_hidden_by_other_unparsed_sizes():
    status, reason = _row_count_checkpoint_result(["page size 20 returned 19 rows"], [2000, 1000])

    assert status == "FAIL"
    assert "19 rows" in reason
    assert "1000, 2000" in reason


def test_full_2000_page_separates_missing_count_from_wrong_count():
    parse_status, parse_reason = _full_page_2000_checkpoint_result(
        2000, {"rows": None, "response_parse_error": "JSONDecodeError"}
    )
    short_status, short_reason = _full_page_2000_checkpoint_result(2000, {"rows": 1999})
    shortage_status, shortage_reason = _full_page_2000_checkpoint_result(1999, {"rows": 1999})

    assert parse_status == "PARTIAL" and "JSONDecodeError" in parse_reason
    assert short_status == "FAIL" and "1999" in short_reason
    assert shortage_status == "DATA_NOT_READY" and "1999" in shortage_reason


def test_page_size_captures_response_before_waiting_for_ui(monkeypatch):
    import modules.auto_test.tests.test_pagination_requirement_1004106 as pagination

    response = _response([{"record_id": 1}], 1)
    available = True
    original_json = response.json

    def read_body():
        assert available, "response body was evicted while waiting for the UI"
        return original_json()

    def wait_for_ui(_pattern, **_kwargs):
        nonlocal available
        available = False

    response.json = read_body
    option = Mock()
    option.inner_text.return_value = "100"
    option.get_attribute.return_value = "100"
    native = Mock()
    native.count.return_value = 1
    native.locator.return_value.filter.return_value.all.return_value = [option]
    control = Mock()
    control.locator.return_value.first = native
    page = Mock()
    page.expect_response.return_value = nullcontext(SimpleNamespace(value=response))
    sizes = iter((20, 100))
    monkeypatch.setattr(pagination, "_selected_size", lambda _control: next(sizes))
    monkeypatch.setattr(pagination, "expect", lambda _control: SimpleNamespace(to_contain_text=wait_for_ui))

    summary = pagination._select_size(page, control, 100, endpoint_fragment="list", unique_key_field="record_id")

    assert summary["rows"] == 1
    assert summary["identity_fingerprints"] == [_identity(1)]


def test_unparsed_responses_do_not_prove_identical_pages_or_navigation():
    unavailable = {"rows": None, "rows_fingerprint": None, "total": None, "response_parse_error": "Error"}
    status, reason = _verify_page_identity(unavailable, unavailable, total=5000, size=2000, field=None)
    assert status == "PARTIAL" and "unavailable" in reason
    assert _navigation_checkpoint_status([], unavailable, unavailable, total=5000, size=2000) == "PARTIAL"
    assert _navigation_checkpoint_status(["button disabled"], unavailable, unavailable, total=5000, size=2000) == "FAIL"
    assert _snapshot_evidence_status([], [unavailable]) == "PARTIAL"


def test_snapshot_changes_and_missing_totals_are_incomplete_evidence():
    assert _snapshot_evidence_status(["total changed"], [{"total": 10}]) == "PARTIAL"
    assert _snapshot_evidence_status([], [{"total": 10}, {"total": None}]) == "PARTIAL"
    assert _snapshot_evidence_status([], [{"total": 10}, {"total": 10}]) == "PASS"


def test_verified_navigation_still_checks_observed_row_counts():
    first, second = {"rows": 2}, {"rows": 2}
    assert _navigation_checkpoint_status([], first, second, total=4, size=2) == "PASS"
    assert _navigation_checkpoint_status([], first, None, total=4, size=2) == "PARTIAL"
    assert _navigation_checkpoint_status(["wrong row count"], first, second, total=4, size=2) == "FAIL"


@pytest.mark.parametrize(
    "same_origin,endpoint,error,expected_calls",
    [
        (True, "sales/order/batchListNew", "Request content was evicted from inspector cache", 1),
        (False, "sales/order/batchListNew", "Request content was evicted from inspector cache", 0),
        (True, "other", "Request content was evicted from inspector cache", 0),
        (True, "sales/order/batchListNew", "Target closed", 0),
    ],
)
def test_evicted_response_replays_only_same_origin_read_only_query(same_origin, endpoint, error, expected_calls):
    page = Mock(url="https://local.test/oms-ui")
    response = _response([], 0)
    response.url = f"https://{'local.test' if same_origin else 'other.test'}/oms-admin/{endpoint}"
    response.request = Mock(method="POST", post_data='{"pageSize":2000}')
    response.request.all_headers.return_value = {"content-type": "application/json"}
    response.json = Mock(side_effect=PlaywrightError(error))
    replay = Mock(status=200)
    replay.json.return_value = {"code": 200, "rows": [{"id": 1}], "total": 1}
    page.context.request.post.return_value = replay
    from modules.auto_test.tests.test_pagination_requirement_1004106 import _browser_response_summary

    result = _browser_response_summary(page, response, "id")
    assert page.context.request.post.call_count == expected_calls
    if expected_calls:
        assert result["rows"] == 1 and result["body_source"] == "read_only_replay"
        replay.dispose.assert_called_once()
    else:
        assert result["rows"] is None
