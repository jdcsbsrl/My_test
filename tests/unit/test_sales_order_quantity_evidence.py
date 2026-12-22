"""Offline evidence contracts for 1003845. All order and scope values are synthetic."""

from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import quote

import pytest

from modules.auto_test.core.data_selection import (
    DataCondition,
    DataRequest,
    DataSample,
    DataScope,
    MemorySampleSource,
    SampleRef,
)
from modules.auto_test.core.sales_order_quantity_filter import (
    CandidateOrders,
    OrderEvidenceScope,
    OrderFilterPage,
    OrderMetricsUnavailable,
    OrderProductMetrics,
    QuantityFilter,
    assess_quantity_filter,
    metrics_by_order,
    order_product_metrics,
)
from modules.auto_test.core.test_data_factory import EnhancedTestDataFactory
from modules.auto_test.pages.sales_order_fixed_category_page import (
    FilterRequestMismatch,
    SalesOrderFixedCategoryPage,
    verify_filter_request,
)
from modules.auto_test.tests import test_sales_order_fixed_category_1003845 as ui


@pytest.mark.parametrize(
    "fixed,dto,valid",
    [
        ("35/3", "35/3", True),
        ("35/3", "35/2", False),
        ("35/3", "28/3", False),
        ("28/3", "35/3", False),
        ("35/3", "bad%ZZ", False),
        ("35/3", None, False),
        ("35/3", "", False),
        ("50/1", "50/1", True),
        ("51/3", "51/3", True),
        ("52/3", "52/3", True),
        ("28/3", "28/3", True),
    ],
)
def test_q01_q07_q11_dual_filter_semantics(fixed, dto, valid):
    def condition(value):
        kind, flag = value.split("/")
        return [{"selectType": kind, "selectFlag": flag}]

    conditions = condition(fixed)
    payload = {"fixedClassId": conditions}
    if dto is not None:
        payload["salesOrderQueryClassDto"] = (
            dto if dto in ("", "bad%ZZ") else quote(json.dumps(condition(dto), indent=2), safe="")
        )
    kind, flag = fixed.split("/")
    if valid:
        verify_filter_request(payload, kind, flag)
    else:
        with pytest.raises(FilterRequestMismatch):
            verify_filter_request(payload, kind, flag)


@pytest.mark.parametrize(
    "encoded",
    [
        "%FF",
        "%5B",
        "null",
        "{}",
        "%5B%5D",
        quote('[{"selectType":"35","selectFlag":"3","selectFlag":"2"}]', safe=""),
        quote('[{"selectType":"35","selectFlag":3}]', safe=""),
    ],
)
def test_q05_invalid_or_ambiguous_filter_dto_is_rejected(encoded):
    payload = {"fixedClassId": [{"selectType": "35", "selectFlag": "3"}], "salesOrderQueryClassDto": encoded}
    with pytest.raises(FilterRequestMismatch):
        verify_filter_request(payload, "35", "3")


def product(sku="A", quantity=1):
    return {"itemId": sku, "quantity": quantity}


def page(number, keys, total):
    return OrderFilterPage(number, [{"orderNo": key} for key in keys], total)


SCOPE = OrderEvidenceScope("test", "synthetic-role", "synthetic-visibility", "snapshot-1")
CONDITION = QuantityFilter("52", 3)


def assess(pages, details, **kwargs):
    options = {"page_size": 2, "max_pages": 4}
    options.update(kwargs)
    return assess_quantity_filter(CONDITION, pages, {"data": details}, **options)


def universe(details, **kwargs):
    return CandidateOrders("independent", SCOPE, details, independent=True, complete=True, **kwargs)


def comparable(details):
    return {"result_source": "filtered", "result_scope": SCOPE, "candidates": universe(details)}


@pytest.mark.parametrize(
    "kind,value,metrics,expected",
    [
        ("50", 1, (1, 1), True),
        ("50", 1, (1, 2), False),
        ("50", 0, (1, 2), True),
        ("50", 0, (2, 1), True),
        ("50", 0, (1, 1), False),
        ("50", 0, (0, 0), False),
        ("51", 3, (1, 3), False),
        ("51", 3, (1, 4), True),
        ("52", 3, (2, 3), True),
        ("52", 3, (1, 4), False),
        ("multi_kind", 2, (2, 2), True),
        ("multi_kind", 2, (1, 5), False),
    ],
)
def test_confirmed_filter_boundaries(kind, value, metrics, expected):
    assert QuantityFilter(kind, value).matches(OrderProductMetrics(*metrics)) is expected


@pytest.mark.parametrize("kind,value", [("50", 2), ("51", 7), ("52", 11), ("multi_kind", 0), ("52", True)])
def test_unconfirmed_filter_options_rejected(kind, value):
    with pytest.raises(ValueError):
        QuantityFilter(kind, value)


def test_final_inventory_skus_are_deduplicated_and_group_shell_is_excluded():
    items = [product("A", 1), {"groupSkuId": "GROUP", "quantity": 99, "detail": [product("A", 2), product("B", 3)]}]
    assert order_product_metrics(items, require_complete=True) == OrderProductMetrics(2, 6)
    assert metrics_by_order({"data": {"O1": items}}, require_complete=True)["O1"] == OrderProductMetrics(2, 6)


def test_group_children_with_matching_parent_identity_are_inventory_skus():
    items = [
        {
            "groupSkuId": "G",
            "detail": [
                {"groupSkuId": "G", "itemId": "A", "quantity": 2, "detail": []},
                {"groupSkuId": "G", "itemId": "B", "quantity": 1},
                {"groupSkuId": "G", "itemId": "A", "quantity": 1},
            ],
        }
    ]
    assert order_product_metrics(items, require_complete=True) == OrderProductMetrics(2, 4)
    assert QuantityFilter("35", 2).matches(order_product_metrics(items, require_complete=True))


@pytest.mark.parametrize(
    "parent,child_group,detail",
    [
        ("G", "G", [{"itemId": "B", "quantity": 1}]),
        ("G", "G", "invalid"),
    ],
)
def test_nested_or_invalid_child_details_remain_unverified(parent, child_group, detail):
    items = [
        {"groupSkuId": parent, "detail": [{"groupSkuId": child_group, "itemId": "A", "quantity": 1, "detail": detail}]}
    ]
    with pytest.raises(OrderMetricsUnavailable):
        order_product_metrics(items, require_complete=True)


@pytest.mark.parametrize("parent,child_group", [("G", "OTHER"), (None, "G"), ("G", True)])
def test_leaf_sku_count_ignores_group_metadata(parent, child_group):
    items = [
        {
            "groupSkuId": parent,
            "detail": [
                {"groupSkuId": child_group, "itemId": "A", "quantity": 2, "detail": []},
                {"groupSkuId": "OTHER", "itemId": "B", "quantity": 1},
                {"itemId": "A", "quantity": 1},
            ],
        }
    ]
    assert order_product_metrics(items, require_complete=True) == OrderProductMetrics(2, 4)
    assert QuantityFilter("35", 2).matches(order_product_metrics(items, require_complete=True))


@pytest.mark.parametrize(
    "items",
    [
        [],
        None,
        [{}],
        [{"sellerSku": "unconfirmed", "quantity": 1}],
        [{"itemId": "A", "platformQuantity": 3}],
        [product("A", True)],
        [product("A", -1)],
        [product("A", 1.5)],
        [product("A", "1.5")],
        [{"groupSkuId": "G", "detail": []}],
        [{"itemId": "A", "detail": "bad"}],
        [{"groupSkuId": "G", "detail": [{"itemId": "A", "quantity": 1, "detail": [product()]}]}],
    ],
)
def test_incomplete_details_do_not_become_business_metrics(items):
    with pytest.raises(OrderMetricsUnavailable):
        order_product_metrics(items, require_complete=True)


def test_integer_quantity_string_and_zero_are_counted_without_assuming_filter_membership():
    metrics = order_product_metrics([product("A", "2"), product("A", 0)], require_complete=True)
    assert metrics == OrderProductMetrics(1, 2)


def test_observed_correctness_does_not_prove_all_results():
    result = assess([page(1, ["A"], 1)], {"A": [product(quantity=3)]})
    assert result.observed_status == "PASS"
    assert result.status == "PARTIAL" and result.completeness == "UNCONFIRMED"
    assert result.missing_orders is None and "INDEPENDENT_UNIVERSE_UNAVAILABLE" in result.issues


def test_independent_comparable_universe_proves_complete_result():
    details = {"secret-order-A": [product(quantity=3)], "secret-order-B": [product(quantity=2)]}
    result = assess([page(1, ["secret-order-A"], 1)], details, **comparable(details))
    assert (result.status, result.completeness) == ("PASS", "VERIFIED")
    assert (result.missing_orders, result.extra_orders) == (0, 0)
    assert "secret-order" not in str(result.to_report())


def test_missing_matching_order_is_confirmed_only_when_both_sets_are_complete():
    details = {"A": [product(quantity=3)], "B": [product(quantity=3)]}
    result = assess([page(1, ["A"], 1)], details, **comparable(details))
    assert result.status == "FAIL" and result.missing_orders == 1
    assert result.completeness == "DISCREPANT"
    partial = assess([page(1, ["A"], 2)], details, **comparable(details))
    assert partial.status == "PARTIAL" and partial.missing_orders is None


def test_wrong_returned_order_and_incomplete_detail_preserve_failure():
    result = assess([page(1, ["A", "B"], 2)], {"A": [product(quantity=2)], "B": []}, read_issue="QUERY_ERROR")
    assert result.status == result.observed_status == "FAIL"
    assert result.mismatches == 1 and "ORDER_DETAILS_INCOMPLETE" in result.issues


def test_extra_order_against_independent_set_is_confirmed():
    details = {"A": [product(quantity=3)], "B": [product(quantity=2)]}
    result = assess([page(1, ["A", "B"], 2)], details, **comparable(details))
    assert result.status == "FAIL" and result.extra_orders == 1 and result.mismatches == 1


@pytest.mark.parametrize(
    "change",
    [
        "environment",
        "principal",
        "visibility",
        "snapshot",
        "same_source",
        "not_independent",
        "not_complete",
        "invalid_details",
    ],
)
def test_uncomparable_candidates_never_prove_omission(change):
    details = {"A": [product(quantity=3)], "B": [product(quantity=3)]}
    candidate = universe(details)
    options = comparable(details)
    if change in ("environment", "principal", "visibility", "snapshot"):
        value = "uat" if change == "environment" else "different"
        options["result_scope"] = replace(SCOPE, **{change: value})
    elif change == "same_source":
        options["result_source"] = candidate.source
    elif change == "not_independent":
        candidate = replace(candidate, independent=False)
    elif change == "not_complete":
        candidate = replace(candidate, complete=False)
    else:
        candidate = replace(candidate, details={"B": []})
    options["candidates"] = candidate
    result = assess([page(1, ["A"], 1)], details, **options)
    assert result.status == "PARTIAL" and result.missing_orders is None


@pytest.mark.parametrize(
    "pages,limit,issue",
    [
        ([page(1, ["A", "B"], 4), page(2, ["B", "C"], 4)], 4, "DUPLICATE_ORDER_NO"),
        ([page(1, ["A", "B"], 4), page(3, ["C", "D"], 4)], 4, "PAGE_GAP"),
        ([page(1, ["A", "B"], 4), page(2, [], 4)], 4, "EARLY_SHORT_PAGE"),
        ([page(1, ["A", "B"], 4), page(2, ["C", "D"], 5)], 4, "TOTAL_CHANGED"),
        ([page(1, ["A", None], 2)], 4, "MISSING_ORDER_NO"),
        ([page(1, ["A", "B"], 4)], 1, "BUDGET_EXHAUSTED"),
        ([page(1, ["A"], None)], 4, "TOTAL_UNCONFIRMED"),
        ([page(1, ["A"], 1), page(2, [], 1)], 4, "PAGE_AFTER_TOTAL"),
    ],
)
def test_pagination_gaps_prevent_set_completeness(pages, limit, issue):
    details = {key: [product(quantity=3)] for key in ("A", "B", "C", "D")}
    result = assess(pages, details, max_pages=limit, **comparable(details))
    assert result.status == "PARTIAL" and result.missing_orders is None
    assert issue in result.issues


def test_empty_result_and_empty_independent_universe_do_not_claim_business_coverage():
    result = assess([page(1, [], 0)], {}, **comparable({}))
    assert result.status == "DATA_NOT_READY" and result.completeness == "VERIFIED"
    missing = assess([page(1, [], 0)], {}, **comparable({"A": [product(quantity=3)]}))
    assert missing.status == "FAIL" and missing.missing_orders == 1


@pytest.mark.parametrize("issue", ["SOURCE_UNAVAILABLE", "PERMISSION_DENIED", "QUERY_ERROR", "BUDGET_EXHAUSTED"])
def test_source_and_permission_gaps_are_not_product_failures(issue):
    result = assess([page(1, ["A"], 1)], {"A": [product(quantity=3)]}, read_issue=issue)
    assert result.status == ("PARTIAL" if issue == "BUDGET_EXHAUSTED" else "BLOCKED")
    assert issue in result.issues


@pytest.mark.parametrize("issue", ["SOURCE_UNAVAILABLE", "PERMISSION_DENIED", "BUDGET_EXHAUSTED"])
def test_independent_source_gap_preserves_observed_checks(issue):
    details = {"A": [product(quantity=3)]}
    result = assess([page(1, ["A"], 1)], details, candidate_issue=issue, **comparable(details))
    assert result.status == "PARTIAL" and result.observed_status == "PASS"
    assert result.missing_orders is None and "INDEPENDENT_" + issue in result.issues


def test_missing_identity_cannot_pass_observed_checks():
    result = assess([page(1, ["A", None], 2)], {"A": [product(quantity=3)]})
    assert result.status == "PARTIAL" and result.observed_status == "PARTIAL"
    assert "MISSING_ORDER_NO" in result.issues


def test_response_adapter_rejects_unsuccessful_or_malformed_pages():
    from modules.auto_test.core.sales_order_delivery_status_regression import ResponseShapeError

    for payload in (
        {"code": 500, "data": {"rows": [], "total": 0}},
        {"code": 200, "data": {"rows": [], "total": 1.5}},
        {"code": [], "data": {"rows": [], "total": 0}},
    ):
        with pytest.raises(ResponseShapeError):
            OrderFilterPage.from_response(1, payload)


def test_phase2_factory_prepares_and_revalidates_synthetic_filter_sample():
    scope = DataScope("synthetic-role", "v1", ("W1",))
    request = DataRequest(
        "sales_order",
        "test",
        scope,
        (DataCondition("warehouse", "eq", "W1"),),
        ("orders",),
        "v1",
        required_fields=("order_no", "items"),
    )
    sample = DataSample(
        SampleRef("orders", "synthetic-A"),
        "sales_order",
        "test",
        scope,
        "v1",
        datetime.now(timezone.utc) + timedelta(hours=1),
        {"order_no": "A", "warehouse": "W1", "items": [product(quantity=3)]},
        visibility_verified=True,
        complete=True,
        warehouse="W1",
    )
    factory = EnhancedTestDataFactory()
    factory.register_sample_source(MemorySampleSource("orders", [sample]))
    found = factory.find(request)
    required = factory.require(request)
    assert found.status == required.status == "MATCH"
    validated = factory.validate(required.samples[0].ref, request)
    assert validated.status == "VALID"
    fields = validated.sample.fields
    details = {fields["order_no"]: fields["items"]}
    comparison_scope = OrderEvidenceScope("test", scope.principal, ",".join(scope.warehouses), "v1")
    independent = CandidateOrders("independent", comparison_scope, details, independent=True, complete=True)
    filtered_details = {"A": [product(quantity=3)]}
    result = assess(
        [page(1, ["A"], 1)],
        filtered_details,
        result_source="filtered",
        result_scope=comparison_scope,
        candidates=independent,
    )
    assert result.status == "PASS"


def test_ui_adapter_records_partial_evidence_and_fails_observed_mismatch():
    class Response:
        status = 200
        request_payload = {"pageNum": 1, "pageSize": 2}

        def __init__(self, payload):
            self.payload = payload

        def json(self):
            return self.payload

    orders = Response({"code": 200, "data": {"rows": [{"orderNo": "A"}], "total": 1}})
    properties = []
    items = Response({"data": {"A": [product(quantity=3)]}})
    result = ui._check_response_data(orders, items, CONDITION, lambda *args: properties.append(args))
    assert result.status == "PARTIAL" and result.observed_status == "PASS" and properties
    with pytest.raises(AssertionError):
        ui._check_response_data(orders, Response({"data": {"A": [product(quantity=2)]}}), CONDITION, lambda *args: None)
    items.status = 403
    assert ui._check_response_data(orders, items, CONDITION, lambda *args: None).status == "BLOCKED"


def test_multi_kind_ui_uses_label_and_threshold_without_assuming_request_type(monkeypatch):
    class Response:
        status = 200

        def __init__(self, payload, request_payload=None):
            self.payload = payload
            self.request_payload = request_payload

        def json(self):
            return self.payload

    class Fixed:
        def __init__(self):
            self.value = None
            self.calls = []

        def select_filter(self, label, option):
            self.calls.append((label, option))
            self.value = int(option.removesuffix("个以上"))

        def search_responses(self, select_type, flag):
            assert select_type == "28" and flag == str(self.value)
            conditions = [{"selectType": "28", "selectFlag": flag}]
            return (
                Response(
                    {"code": 200, "data": {"rows": [{"orderNo": "A"}], "total": 1}},
                    {
                        "pageNum": 1,
                        "pageSize": 2,
                        "fixedClassId": conditions,
                        "salesOrderQueryClassDto": quote(json.dumps(conditions), safe=""),
                    },
                ),
                Response({"data": {"A": [product(str(i)) for i in range(self.value)]}}),
            )

        def fixed_condition(self, response):
            return {"selectType": "28", "selectFlag": str(self.value)}

    fixed = Fixed()
    monkeypatch.setattr(ui, "_page", lambda *args: fixed)
    monkeypatch.setattr(ui, "MULTI_KIND_VALUES", [1, 2])
    properties = []
    checkpoints = Mock()
    ui.test_multi_product_kind_boundaries(None, None, lambda *args: properties.append(args), checkpoints)
    assert fixed.calls == [("多产品种类", "1个以上"), ("多产品种类", "2个以上")]
    assert len(properties) == 3
    assert checkpoints.record.call_count == 2
    assert all(call.args[1] == "PASS" for call in checkpoints.record.call_args_list)
    assert '"status": "UNCONFIRMED"' in dict(properties)["quantity_filter_result_completeness"]


@pytest.mark.parametrize(
    "rows,expected_ids",
    [
        ([{}], []),
        ([{"orderNo": "A"}, {}, {"orderNo": "A"}, {"orderNo": "B"}], ["A", "B"]),
    ],
)
def test_page_adapter_never_queries_details_for_missing_or_duplicate_ids(rows, expected_ids):
    browser = Mock()
    browser.status = 200
    browser.url = "https://offline.invalid/oms-admin/sales/order/batchListNew"
    conditions = [{"selectType": "52", "selectFlag": "3"}]
    request = browser.request
    request.url = browser.url
    request.method = "POST"
    request.response.return_value = browser
    request.post_data_json = {
        "fixedClassId": conditions,
        "salesOrderQueryClassDto": quote(json.dumps(conditions), safe=""),
    }
    browser.request.headers = {}
    page = Mock()
    page.expect_request.return_value = nullcontext(SimpleNamespace(value=request))
    replay = Mock(status=200)
    replay.json.return_value = {"code": 200, "data": {"rows": rows, "total": len(rows)}}
    page.context.request.post.side_effect = [replay, Mock(status=200)]
    adapter = SalesOrderFixedCategoryPage(page, "https://erptest.dayoneerp.com/oms-ui")
    adapter.search_button = lambda: Mock()
    _, item_response = adapter.search_responses("52", "3")
    assert page.context.request.post.call_count == (2 if expected_ids else 1)
    if expected_ids:
        assert page.context.request.post.call_args.kwargs["data"] == {"orderNoList": expected_ids}
    else:
        assert item_response is None


@pytest.mark.parametrize(
    "independent,complete,source,result_source",
    [
        pytest.param("false", True, "other", "filtered", id="F01"),
        pytest.param(True, "false", "other", "filtered", id="F02"),
        pytest.param(1, 1, "other", "filtered", id="F03"),
        pytest.param(True, True, "  ", "filtered", id="F04"),
        pytest.param(True, True, "filtered ", " filtered", id="F05"),
        pytest.param(True, True, 123, "filtered", id="F06"),
        pytest.param(False, True, "other", "filtered", id="F07"),
        pytest.param(True, True, " other ", "filtered", id="F08"),
    ],
)
def test_review_candidate_proof(independent, complete, source, result_source):
    details = {"A": [product(quantity=3)]}
    candidate_details = {"B": [product(quantity=3)]}
    candidate = CandidateOrders(source, SCOPE, candidate_details, independent, complete)
    result = assess([page(1, ["A"], 1)], details, result_source=result_source, result_scope=SCOPE, candidates=candidate)
    if source == " other ":
        assert (result.status, result.completeness, result.missing_orders, result.extra_orders) == (
            "FAIL",
            "DISCREPANT",
            1,
            1,
        )
    else:
        assert (result.status, result.completeness, result.missing_orders, result.extra_orders) == (
            "PARTIAL",
            "UNCONFIRMED",
            None,
            None,
        )
        assert "MATCHING_ORDERS_MISSING" not in result.issues and "UNEXPECTED_ORDERS" not in result.issues


@pytest.mark.parametrize(
    "items,valid",
    [
        pytest.param([{"detail": [{"groupSkuId": "inner", "detail": [], **product("outer", 3)}]}], True, id="F09"),
        pytest.param([{"detail": [{"groupSkuId": "inner", **product("outer", 3)}]}], True, id="F10"),
        pytest.param([{"detail": [{**product("outer", 3), "detail": ""}]}], False, id="F11"),
        pytest.param([{"detail": [{"detail": [product()], **product("outer", 3)}]}], False, id="F12"),
        pytest.param([{"groupSkuId": "G", "detail": [product("A", 2), product("B", 1)]}], True, id="F14"),
        pytest.param([product("A", 1), {"groupSkuId": "G", "detail": [product("A", 2)]}], True, id="F15"),
    ],
)
def test_review_complete_inventory_details(items, valid):
    if valid:
        assert order_product_metrics(items, require_complete=True).total_quantity == 3
        assert order_product_metrics(items, require_complete=True).sku_types == (2 if items[0].get("groupSkuId") else 1)
    else:
        with pytest.raises(OrderMetricsUnavailable):
            order_product_metrics(items, require_complete=True)
        result = assess([page(1, ["A"], 1)], {"A": items}, **comparable({"A": items}))
        assert result.status == "PARTIAL" and result.completeness == "UNCONFIRMED"


def test_review_invalid_candidate_group_and_confirmed_failure():
    invalid = [{"detail": [{"groupSkuId": "G", "detail": [product("B")], **product("A", 3)}]}]
    result = assess([page(1, ["A"], 1)], {"A": [product(quantity=3)]}, **comparable({"B": invalid}))
    assert result.completeness == "UNCONFIRMED" and result.missing_orders is None
    assert "CANDIDATE_DETAILS_INCOMPLETE" in result.issues  # F13
    result = assess([page(1, ["A", "B"], 2)], {"A": invalid, "B": [product(quantity=2)]})
    assert result.status == "FAIL" and result.mismatches == 1  # F16


class SyntheticResponse:
    status = 200

    def __init__(self, payload, request_payload=None):
        self.payload = payload
        self.request_payload = request_payload

    def json(self):
        return self.payload


class SyntheticFixed:
    def __init__(self, steps):
        self.steps = iter(steps)
        self.calls = 0

    def select_filter(self, *args):
        pass

    def search_responses(self, select_type, flag):
        self.calls += 1
        step = next(self.steps)
        if isinstance(step, BaseException):
            raise step
        actual_type, actual_flag, quantities = step
        conditions = [{"selectType": actual_type, "selectFlag": actual_flag}]
        request = {
            "pageNum": 1,
            "pageSize": 2,
            "fixedClassId": conditions,
            "salesOrderQueryClassDto": quote(json.dumps(conditions), safe=""),
        }
        rows = [{"orderNo": str(i)} for i in range(len(quantities))]
        details = {str(i): [product(str(j), 1) for j in range(q)] for i, q in enumerate(quantities)}
        return (
            SyntheticResponse({"code": 200, "data": {"rows": rows, "total": len(rows)}}, request),
            SyntheticResponse({"data": details}),
        )


def run_synthetic_filters(steps, cases):
    fixed = SyntheticFixed(steps)
    checkpoints, properties = {}, []
    recorder = Mock()
    recorder.record.side_effect = lambda key, status, **kwargs: checkpoints.update({key: status})
    return (
        fixed,
        checkpoints,
        properties,
        lambda: ui._run_quantity_filters(fixed, cases, lambda *args: properties.append(args), recorder),
    )


def filter_cases(kind, values, select_type=None):
    return [("synthetic", str(value), kind, value, select_type or kind, str(value)) for value in values]


@pytest.mark.parametrize(
    "error,expected",
    [
        pytest.param(PermissionError("denied"), "BLOCKED", id="F17"),
        pytest.param(OSError("unavailable"), "BLOCKED", id="F18"),
        pytest.param(ui.ResponseShapeError("invalid"), "PARTIAL", id="F19"),
    ],
)
def test_review_initial_read_event(error, expected):
    fixed, checkpoints, _, run = run_synthetic_filters([error], filter_cases("52", [1, 2]))
    run()
    assert fixed.calls == 1 and checkpoints["RETURNED_ORDERS"] == expected


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(PermissionError("denied"), id="F20"),
        pytest.param(TimeoutError("timeout"), id="F21"),
    ],
)
def test_review_business_failure_precedes_later_read_event(error):
    fixed, checkpoints, properties, run = run_synthetic_filters(
        [("52", "1", [2]), error], filter_cases("52", [1, 2, 3])
    )
    with pytest.raises(AssertionError, match="不符合条件"):
        run()
    assert fixed.calls == 2 and checkpoints["RETURNED_ORDERS"] == "FAIL"
    assert any("FAIL" in str(value) for _, value in properties)


def test_review_no_sample_then_business_failure():
    _, checkpoints, _, run = run_synthetic_filters([("52", "1", []), ("52", "2", [1])], filter_cases("52", [1, 2]))
    with pytest.raises(AssertionError):
        run()
    assert checkpoints["RETURNED_ORDERS"] == "FAIL"  # F22


def test_review_mixed_sample_coverage():
    _, checkpoints, _, run = run_synthetic_filters([("52", "1", [1]), ("52", "2", [])], filter_cases("52", [1, 2]))
    run()
    assert checkpoints["RETURNED_ORDERS"] == "PARTIAL"  # F23


def test_ui_partial_checkpoint_retains_only_safe_diagnostic_codes(monkeypatch):
    fixed = SyntheticFixed([("35", "6", [6])])
    evidence = SimpleNamespace(
        status="PARTIAL",
        observed_status="PARTIAL",
        completeness="UNCONFIRMED",
        issues=("INVALID_OR_NESTED_DETAIL", "ORDER_DETAILS_INCOMPLETE", "private value!"),
    )
    monkeypatch.setattr(ui, "_check_response_data", lambda *args: evidence)
    recorder = Mock()
    ui._run_quantity_filters(fixed, filter_cases("35", [6]), lambda *args: None, recorder)

    returned = next(call for call in recorder.record.call_args_list if call.args[0] == "RETURNED_ORDERS")
    assert returned.args[1] == "PARTIAL"
    assert "INVALID_OR_NESTED_DETAIL" in returned.kwargs["reason"]
    assert "private value" not in returned.kwargs["reason"]


def test_review_confirmed_request_types():
    for kind, value, quantity in [("50", 1, 1), ("51", 1, 2), ("52", 1, 1), ("multi_kind", 2, 2)]:
        code = "28" if kind == "multi_kind" else kind
        _, checkpoints, properties, run = run_synthetic_filters(
            [(code, str(value), [quantity])], filter_cases(kind, [value], code)
        )
        run()
        assert checkpoints["FILTER_REQUEST"] == checkpoints["RETURNED_ORDERS"] == "PASS"  # F24
        assert '"status": "UNCONFIRMED"' in dict(properties)["quantity_filter_result_completeness"]


def test_review_unexpected_program_error_propagates():
    _, _, _, run = run_synthetic_filters([TypeError("program error")], filter_cases("52", [1]))
    with pytest.raises(TypeError, match="program error"):
        run()  # F25


@pytest.mark.parametrize(
    "actual_type,flag,values,valid",
    [
        pytest.param("28", "2", [2], True, id="F27"),
        pytest.param("35", "2", [2], False, id="F28"),
        pytest.param("99", "2", [2], False, id="F29"),
        pytest.param("28", "3", [2], False, id="F30"),
    ],
)
def test_review_multi_kind_request_mapping(actual_type, flag, values, valid):
    _, checkpoints, _, run = run_synthetic_filters([(actual_type, flag, values)], filter_cases("multi_kind", [2], "28"))
    if valid:
        run()
        assert checkpoints["FILTER_REQUEST"] == "PASS"
    else:
        with pytest.raises(AssertionError, match="实际|actual"):
            run()
        assert checkpoints["FILTER_REQUEST"] == "FAIL"


def test_review_inconsistent_multi_kind_requests():
    _, checkpoints, _, run = run_synthetic_filters(
        [("28", "1", [1]), ("35", "2", [2])], filter_cases("multi_kind", [1, 2], "28")
    )
    with pytest.raises(AssertionError, match="35/2"):
        run()
    assert checkpoints["FILTER_REQUEST"] == "FAIL"  # F31


def test_review_correct_request_without_samples():
    _, checkpoints, _, run = run_synthetic_filters([("28", "2", [])], filter_cases("multi_kind", [2], "28"))
    run()
    assert checkpoints["FILTER_REQUEST"] == "PASS" and checkpoints["RETURNED_ORDERS"] == "DATA_NOT_READY"  # F32


@pytest.mark.parametrize("submitted", ["35", "99", None])
def test_review_page_captures_wrong_request_without_replaying(submitted):
    browser = Mock()
    browser.status = 200
    browser.url = "https://offline.invalid/oms-admin/sales/order/batchListNew"
    browser.request.method = "POST"
    browser.request.url = browser.url
    conditions = [{"selectType": submitted, "selectFlag": "2"}]
    browser.request.post_data_json = {
        "fixedClassId": conditions,
        "salesOrderQueryClassDto": quote(json.dumps(conditions), safe=""),
    }
    page_mock = Mock()

    def capture(predicate, **kwargs):
        assert predicate(browser.request)
        return nullcontext(SimpleNamespace(value=browser.request))

    page_mock.expect_request.side_effect = capture
    adapter = SalesOrderFixedCategoryPage(page_mock, "https://erptest.dayoneerp.com/oms-ui")
    with pytest.raises(ui.FilterRequestMismatch, match="actual="):
        adapter.search_responses("28", "2")
    page_mock.context.request.post.assert_not_called()


def test_page_ignores_response_for_request_started_before_search():
    conditions = [{"selectType": "35", "selectFlag": "6"}]
    payload = {"fixedClassId": conditions, "salesOrderQueryClassDto": quote(json.dumps(conditions), safe="")}
    request = Mock(url="https://offline.invalid/oms-admin/sales/order/batchListNew", method="POST")
    request.post_data_json = payload
    request.headers = {}
    response = Mock(status=200)
    request.response.return_value = response
    page_mock = Mock()
    page_mock.expect_request.return_value = nullcontext(SimpleNamespace(value=request))
    replay = Mock(status=200)
    replay.json.return_value = {"code": 200, "data": {"rows": [], "total": 0}}
    page_mock.context.request.post.return_value = replay
    adapter = SalesOrderFixedCategoryPage(page_mock, "https://erptest.dayoneerp.com/oms-ui")
    adapter.search_button = lambda: Mock()
    order_response, _ = adapter.search_responses("35", "6")
    assert order_response.request_payload == payload
    request.response.assert_called_once_with()
    page_mock.expect_response.assert_not_called()
    assert page_mock.context.request.post.call_args.kwargs["data"] == payload


def test_page_rejects_search_without_response():
    conditions = [{"selectType": "35", "selectFlag": "6"}]
    request = Mock()
    request.post_data_json = {
        "fixedClassId": conditions,
        "salesOrderQueryClassDto": quote(json.dumps(conditions), safe=""),
    }
    request.response.return_value = None
    page_mock = Mock()
    page_mock.expect_request.return_value = nullcontext(SimpleNamespace(value=request))
    adapter = SalesOrderFixedCategoryPage(page_mock, "https://erptest.dayoneerp.com/oms-ui")
    adapter.search_button = lambda: Mock()
    with pytest.raises(OSError, match="未获得响应"):
        adapter.search_responses("35", "6")
    page_mock.context.request.post.assert_not_called()


def test_review_unexpected_detail_error_propagates():
    bad = Mock(status=200)
    bad.json.side_effect = ValueError("unexpected program error")
    orders = SyntheticResponse(
        {"code": 200, "data": {"rows": [{"orderNo": "A"}], "total": 1}}, {"pageNum": 1, "pageSize": 2}
    )
    with pytest.raises(ValueError, match="unexpected program error"):
        ui._check_response_data(orders, bad, CONDITION, lambda *args: None)


@pytest.mark.parametrize("source,result_source", [("other", None), ("other", 17), ("other", "  ")])
def test_review_invalid_result_source_cannot_prove_set_difference(source, result_source):
    result = assess(
        [page(1, ["A"], 1)],
        {"A": [product(quantity=3)]},
        result_source=result_source,
        result_scope=SCOPE,
        candidates=CandidateOrders(source, SCOPE, {"B": [product(quantity=3)]}, independent=True, complete=True),
    )
    assert result.status == "PARTIAL" and result.missing_orders is result.extra_orders is None


def test_review_detail_denial_remains_in_failed_checkpoint():
    class DetailDeniedAfterFailure(SyntheticFixed):
        def search_responses(self, select_type, flag):
            orders, items = super().search_responses(select_type, flag)
            if flag == "2":
                items.status = 403
            return orders, items

    fixed = DetailDeniedAfterFailure([("52", "1", [2]), ("52", "2", [2])])
    recorder, properties = Mock(), []
    with pytest.raises(AssertionError):
        ui._run_quantity_filters(fixed, filter_cases("52", [1, 2]), lambda *args: properties.append(args), recorder)
    returned = next(call for call in recorder.record.call_args_list if call.args[0] == "RETURNED_ORDERS")
    assert returned.args[1] == "FAIL" and "PERMISSION_DENIED" in returned.kwargs["reason"]
    assert ("quantity_filter_read_event", "PERMISSION_DENIED") in properties


@pytest.mark.parametrize(
    "candidate_keys,expected_status,missing",
    [
        pytest.param(["A"], "PASS", 0, id="F42"),
        pytest.param(["A", "B"], "FAIL", 1, id="F43"),
    ],
)
def test_full_set_requires_independent_matching_universe(candidate_keys, expected_status, missing):
    observed = {"A": [product(quantity=3)]}
    universe_details = {key: [product(quantity=3)] for key in candidate_keys}
    result = assess([page(1, ["A"], 1)], observed, **comparable(universe_details))
    assert result.status == expected_status and result.missing_orders == missing
    assert result.completeness == ("VERIFIED" if missing == 0 else "DISCREPANT")
