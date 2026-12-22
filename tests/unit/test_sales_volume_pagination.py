"""Phase 3C first batch: isolated order-source pagination contracts."""

import pytest

from modules.auto_test.tests import test_sales_volume_regression as report
from modules.auto_test.core.sales_volume_contract import OrderSourcePaginationError, iter_order_source_pages


class Response:
    def __init__(self, body):
        self.body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self.body


class Session:
    def __init__(self, pages, details=None):
        self.pages = pages
        self.details = details or {}
        self.requests = []

    def post(self, url, *, json, timeout):
        self.requests.append((url, dict(json)))
        if url.endswith("batchListNew"):
            rows, total = self.pages[json["pageNum"] - 1]
            return Response({"code": 200, "data": {"tableDataInfo": {"rows": rows, "total": total}}})
        return Response({"code": 200, "data": {n: self.details.get(n, []) for n in json["orderNoList"]}})


def test_full_order_scan_rejects_changing_total():
    client = Session([([{"orderNo": "A"}], 3), ([{"orderNo": "B"}], 2)])
    with pytest.raises(report.OrderSourceScanLimitError, match="changed"):
        report._fetch_order_data(client, "https://example.invalid", ("start", "end"), [])


def test_bundle_search_rejects_duplicate_across_pages_before_returning_sample():
    client = Session([([{"orderNo": "A"}], 2), ([{"orderNo": "A"}], 2)])
    original_post = client.post
    detail_calls = 0

    def post(url, **kwargs):
        nonlocal detail_calls
        if url.endswith("queryAllList"):
            detail_calls += 1
            if detail_calls == 2:
                return Response({"code": 200, "data": {"A": [{"detail": [{"itemId": "child"}]}]}})
        return original_post(url, **kwargs)

    client.post = post
    with pytest.raises(report.OrderSourceScanLimitError, match="duplicate"):
        report._fetch_bundle_order_sample(
            client, "https://example.invalid", ("start", "end"), [], max_pages=3, deadline=None
        )


@pytest.mark.parametrize(
    ("pages", "reason"),
    [
        ([{"rows": [], "total": 1}], "empty page"),
        ([{"rows": [{"orderNo": "A"}], "total": True}], "invalid"),
        ([{"rows": [{"orderNo": "A"}], "total": -1}], "invalid"),
        ([{"rows": [{"orderNo": "A"}], "total": "1"}], "invalid"),
        ([{"rows": None, "total": 0}], "invalid"),
        ([{"rows": [{"orderNo": " "}], "total": 1}], "missing"),
        ([{"rows": [{"orderNo": False}], "total": 1}], "missing"),
        ([{"rows": [{"orderNo": "A"}, {"orderNo": "A"}], "total": 2}], "duplicate"),
        ([{"rows": [{"orderNo": "A"}], "total": 0}], "exceeds"),
    ],
)
def test_invalid_order_pages_cannot_establish_complete_scope(pages, reason):
    with pytest.raises(OrderSourcePaginationError, match=reason):
        list(iter_order_source_pages(lambda number: pages[number - 1], max_pages=3))


def test_page_budget_and_early_sample_have_distinct_outcomes():
    calls = []

    def fetch(number):
        calls.append(number)
        return {"rows": [{"orderNo": str(number)}], "total": 3}

    pages = iter_order_source_pages(fetch, max_pages=2)
    assert next(pages)[1] == [{"orderNo": "1"}]
    pages.close()
    assert calls == [1]
    with pytest.raises(OrderSourcePaginationError, match="exceeded 2 pages"):
        list(iter_order_source_pages(fetch, max_pages=2))
    assert calls == [1, 1, 2]


def test_complete_scan_and_bundle_sample_keep_distinct_scope():
    client = Session([([{"orderNo": "A"}], 2), ([{"orderNo": "B"}], 2)], {"A": [{"detail": [{"itemId": "child"}]}]})
    bundles, active, details = report._fetch_bundle_order_sample(
        client, "https://example.invalid", ("start", "end"), ["store"], max_pages=3, deadline=None
    )
    assert len(bundles) == 1 and active == [{"orderNo": "A"}] and set(details) == {"A"}
    assert len([url for url, _ in client.requests if url.endswith("batchListNew")]) == 1
    orders, details = report._fetch_order_data(
        client, "https://example.invalid", ("start", "end"), ["store"], item_ids=["sku"]
    )
    assert [o["orderNo"] for o in orders] == ["A", "B"] and set(details) == {"A", "B"}
    requests = [payload for url, payload in client.requests if url.endswith("batchListNew")]
    assert requests[-1]["itemIds"] == ["sku"] and requests[-1]["storeIds"] == "store"


def test_empty_source_is_no_sample_and_invalid_budget_never_fetches():
    client = Session([([], 0)])
    with pytest.raises(report.NoOrderSampleError):
        report._fetch_order_data(client, "https://example.invalid", ("start", "end"), [])
    with pytest.raises(report.NoOrderSampleError):
        report._fetch_bundle_order_sample(
            client, "https://example.invalid", ("start", "end"), [], max_pages=1, deadline=None
        )
    with pytest.raises(ValueError, match="max_pages"):
        list(iter_order_source_pages(lambda _: pytest.fail("unexpected fetch"), max_pages=0))
