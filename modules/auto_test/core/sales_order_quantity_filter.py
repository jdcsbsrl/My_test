"""Business assertions for sales-order quantity filters (requirement 1003845)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from modules.auto_test.core.sales_order_delivery_status_regression import (
    SUCCESS_CODES,
    ResponseShapeError,
    extract_page,
    order_identity,
)


@dataclass(frozen=True)
class OrderProductMetrics:
    sku_types: int
    total_quantity: int


class OrderMetricsUnavailable(ValueError):
    """The detail does not establish final inventory SKU counts and ERP quantities."""


def _verified_quantity(product: Mapping[str, Any]) -> int:
    value = product.get("quantity")
    if isinstance(value, bool):
        raise OrderMetricsUnavailable("INVALID_ERP_QUANTITY")
    if isinstance(value, int) and value >= 0:
        return value
    if isinstance(value, str) and value.strip().isascii() and value.strip().isdecimal():
        try:
            return int(value.strip())
        except ValueError:
            pass
    raise OrderMetricsUnavailable("MISSING_OR_INVALID_ERP_QUANTITY")


def _has_group_identity(product: Mapping[str, Any]) -> bool:
    value = product.get("groupSkuId")
    return value is not None and value != ""


def _same_group_identity(parent: Mapping[str, Any], child: Mapping[str, Any]) -> bool:
    """A child may reference its enclosing group without being a nested group."""
    first, second = parent.get("groupSkuId"), child.get("groupSkuId")
    return (
        isinstance(first, (str, int))
        and not isinstance(first, bool)
        and bool(str(first).strip())
        and isinstance(second, (str, int))
        and not isinstance(second, bool)
        and str(first).strip() == str(second).strip()
    )


def _source_identity(value: Any) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def order_product_metrics(items: list[dict[str, Any]], *, require_complete: bool = False) -> OrderProductMetrics:
    """Count top-level order products and their quantities."""

    if require_complete and (not isinstance(items, list) or not items):
        raise OrderMetricsUnavailable("EMPTY_OR_INVALID_DETAILS")
    product_keys: set[str] = set()
    total_quantity = 0
    for index, item in enumerate(items):
        if require_complete and not isinstance(item, dict):
            raise OrderMetricsUnavailable("INVALID_DETAIL")
        details = item.get("detail")
        if require_complete and (
            (details is not None and not isinstance(details, list)) or (_has_group_identity(item) and not details)
        ):
            raise OrderMetricsUnavailable("INCOMPLETE_GROUP_DETAIL")
        products = details if isinstance(details, list) and details else [item]
        for detail_index, product in enumerate(products):
            if require_complete:
                if not isinstance(product, dict):
                    raise OrderMetricsUnavailable("INVALID_OR_NESTED_DETAIL")
                child_detail = product.get("detail")
                group_conflict = _has_group_identity(product) and not (
                    bool(details) and _same_group_identity(item, product)
                )
                if group_conflict or (child_detail is not None and not isinstance(child_detail, list)) or child_detail:
                    raise OrderMetricsUnavailable("INVALID_OR_NESTED_DETAIL")
                item_id = product.get("itemId")
                if isinstance(item_id, bool) or not isinstance(item_id, (str, int)) or not str(item_id).strip():
                    raise OrderMetricsUnavailable("MISSING_INVENTORY_SKU_ID")
                product_keys.add(str(item_id).strip())
                total_quantity += _verified_quantity(product)
                continue
            key = product.get("itemId") or product.get("sellerSku") or f"item:{index}:{detail_index}"
            quantity = product.get("quantity")
            if quantity is None:
                quantity = product.get("platformQuantity")
            product_keys.add(str(key))
            total_quantity += int(quantity or 0)
    return OrderProductMetrics(sku_types=len(product_keys), total_quantity=total_quantity)


def metrics_by_order(item_payload: dict[str, Any], *, require_complete: bool = False) -> dict[str, OrderProductMetrics]:
    data = item_payload.get("data")
    if not isinstance(data, dict):
        raise AssertionError("订单明细接口未返回按订单号分组的data对象")
    if require_complete and any(not isinstance(items, list) for items in data.values()):
        raise OrderMetricsUnavailable("INVALID_ORDER_DETAILS")
    return {
        str(order_no): order_product_metrics(items, require_complete=require_complete)
        for order_no, items in data.items()
        if isinstance(items, list)
    }


@dataclass(frozen=True)
class QuantityFilter:
    """1003845 quantity rules, including the distinct-SKU filters 28 and 35."""

    kind: str
    value: int

    def __post_init__(self):
        if isinstance(self.value, bool) or not isinstance(self.value, int):
            raise ValueError("filter value must be an integer")
        if self.kind == "50":
            valid = self.value in (0, 1)
        elif self.kind in ("51", "multi_kind"):
            valid = self.value in (1, 2, 3, 4, 5, 6, 10, 15, 20, 30)
        elif self.kind == "35":
            valid = self.value in (2, 3, 4, 5, 6)
        elif self.kind == "52":
            valid = 1 <= self.value <= 10
        else:
            valid = False
        if not valid:
            raise ValueError("unsupported quantity filter")

    def matches(self, metrics: OrderProductMetrics) -> bool:
        if self.kind == "50":
            if self.value == 1:
                return metrics.sku_types == 1 and metrics.total_quantity == 1
            return metrics.sku_types > 1 or metrics.total_quantity > 1
        if self.kind == "51":
            return metrics.total_quantity > self.value
        if self.kind == "52":
            return metrics.total_quantity == self.value
        if self.kind == "35":
            return metrics.sku_types == self.value
        return metrics.sku_types >= self.value


@dataclass(frozen=True)
class OrderFilterPage:
    number: int
    rows: Sequence[Mapping[str, Any]] = field(repr=False)
    total: int | None

    @classmethod
    def from_response(cls, number: int, payload: Mapping[str, Any]) -> "OrderFilterPage":
        code = payload.get("code")
        if isinstance(code, bool) or not isinstance(code, (int, str)) or code not in SUCCESS_CODES:
            raise ResponseShapeError("order search response code is not successful")
        rows, total = extract_page(payload)
        return cls(number, rows, total)


@dataclass(frozen=True)
class OrderEvidenceScope:
    environment: str
    principal: str = field(repr=False)
    visibility: str = field(repr=False)
    snapshot: str = field(repr=False)

    def comparable(self) -> bool:
        return self.environment in ("test", "uat") and all(
            isinstance(value, str) and value.strip() for value in (self.principal, self.visibility, self.snapshot)
        )


@dataclass(frozen=True)
class CandidateOrders:
    """Caller attests independent provenance, completeness and scope of the candidate set."""

    source: str
    scope: OrderEvidenceScope
    details: Mapping[str, list[dict[str, Any]]] = field(repr=False)
    independent: bool = False
    complete: bool = False


@dataclass(frozen=True)
class QuantityFilterEvidence:
    status: str
    observed_status: str
    completeness: str
    rows: int
    unique_orders: int
    checked_orders: int
    mismatches: int
    missing_orders: int | None
    extra_orders: int | None
    issues: tuple[str, ...]

    def to_report(self) -> dict[str, Any]:
        from dataclasses import asdict

        return asdict(self)


def assess_quantity_filter(
    condition: QuantityFilter,
    pages: Sequence[OrderFilterPage],
    item_payload: Mapping[str, Any],
    *,
    page_size: int | None,
    max_pages: int,
    result_source: str = "",
    result_scope: OrderEvidenceScope | None = None,
    candidates: CandidateOrders | None = None,
    read_issue: str | None = None,
    candidate_issue: str | None = None,
) -> QuantityFilterEvidence:
    """Assess already captured pages. This function performs no queries or writes."""
    if max_pages < 1 or (page_size is not None and page_size < 1):
        raise ValueError("page limits must be positive")
    if read_issue not in (None, "SOURCE_UNAVAILABLE", "PERMISSION_DENIED", "QUERY_ERROR", "BUDGET_EXHAUSTED"):
        raise ValueError("unknown read issue")
    if candidate_issue not in (None, "SOURCE_UNAVAILABLE", "PERMISSION_DENIED", "BUDGET_EXHAUSTED"):
        raise ValueError("unknown candidate issue")
    issues: list[str] = []

    def issue(code: str) -> None:
        if code not in issues:
            issues.append(code)

    seen: set[str] = set()
    row_count = 0
    totals: list[int | None] = []
    paging_ok = bool(pages)
    observed_before_page = 0
    if not pages:
        issue("NO_PAGE_EVIDENCE")
    for index, page in enumerate(pages[:max_pages], 1):
        if totals and totals[0] is not None and isinstance(totals[0], int) and observed_before_page >= totals[0]:
            issue("PAGE_AFTER_TOTAL")
            paging_ok = False
        if page.number != index:
            issue("PAGE_GAP")
            paging_ok = False
        if page.total is not None and (
            isinstance(page.total, bool) or not isinstance(page.total, int) or page.total < 0
        ):
            issue("INVALID_TOTAL")
            paging_ok = False
        totals.append(page.total)
        if page_size is not None and len(page.rows) > page_size:
            issue("PAGE_SIZE_EXCEEDED")
            paging_ok = False
        row_count += len(page.rows)
        observed_before_page += len(page.rows)
        for row in page.rows:
            key = order_identity(row)
            if key is None:
                issue("MISSING_ORDER_NO")
                paging_ok = False
            elif key in seen:
                issue("DUPLICATE_ORDER_NO")
                paging_ok = False
            else:
                seen.add(key)
    if len(pages) > max_pages or read_issue == "BUDGET_EXHAUSTED":
        issue("BUDGET_EXHAUSTED")
        paging_ok = False
    elif totals and len(totals) == max_pages and isinstance(totals[0], int) and row_count < totals[0]:
        issue("BUDGET_EXHAUSTED")
        paging_ok = False
    if totals and any(t != totals[0] for t in totals):
        issue("TOTAL_CHANGED")
        paging_ok = False
    if totals and totals[0] is not None and isinstance(totals[0], int):
        if row_count != totals[0]:
            issue("COUNT_DIFFERS_FROM_TOTAL")
            paging_ok = False
        if page_size is not None:
            running_count = 0
            for page in pages[: len(totals)]:
                running_count += len(page.rows)
                if len(page.rows) < page_size and running_count < totals[0]:
                    issue("EARLY_SHORT_PAGE")
                    paging_ok = False
    else:
        issue("TOTAL_UNCONFIRMED")
        paging_ok = False

    blocked = read_issue in ("SOURCE_UNAVAILABLE", "PERMISSION_DENIED", "QUERY_ERROR")
    if read_issue:
        issue(read_issue)
    details = item_payload.get("data") if isinstance(item_payload, Mapping) else None
    code = item_payload.get("code", 200) if isinstance(item_payload, Mapping) else None
    if not isinstance(details, Mapping) or isinstance(code, bool) or code not in (0, "0", 200, "200"):
        details = {}
        blocked = True
        issue("DETAIL_SOURCE_UNAVAILABLE")
    checked = mismatches = 0
    for key in sorted(seen):
        try:
            metrics = order_product_metrics(details.get(key), require_complete=True)
        except OrderMetricsUnavailable as exc:
            issue(str(exc))
            continue
        checked += 1
        if not condition.matches(metrics):
            mismatches += 1
    if checked < len(seen):
        issue("ORDER_DETAILS_INCOMPLETE")
    observed_status = (
        "FAIL"
        if mismatches
        else "PARTIAL" if checked < len(seen) or "MISSING_ORDER_NO" in issues else "PASS" if seen else "DATA_NOT_READY"
    )

    expected: set[str] | None = None
    if candidate_issue:
        issue("INDEPENDENT_" + candidate_issue)
    elif candidates is None:
        issue("INDEPENDENT_UNIVERSE_UNAVAILABLE")
    elif (
        candidates.independent is not True
        or candidates.complete is not True
        or _source_identity(result_source) is None
        or _source_identity(candidates.source) is None
        or _source_identity(candidates.source) == _source_identity(result_source)
    ):
        issue("INDEPENDENT_UNIVERSE_UNVERIFIED")
    elif result_scope is None or not result_scope.comparable():
        issue("SCOPE_OR_SNAPSHOT_MISMATCH")
    elif candidates.scope.principal != result_scope.principal or candidates.scope.visibility != result_scope.visibility:
        issue("VISIBILITY_SCOPE_MISMATCH")
    elif candidates.scope != result_scope:
        issue("SCOPE_OR_SNAPSHOT_MISMATCH")
    else:
        try:
            normalized = {}
            for raw_key, items in candidates.details.items():
                key = order_identity({"orderNo": raw_key})
                if key is None or key in normalized:
                    raise OrderMetricsUnavailable("INVALID_CANDIDATE_IDENTITY")
                normalized[key] = items
            candidate_metrics = metrics_by_order({"data": normalized}, require_complete=True)
            expected = {key for key, metrics in candidate_metrics.items() if condition.matches(metrics)}
        except (OrderMetricsUnavailable, AssertionError):
            issue("CANDIDATE_DETAILS_INCOMPLETE")
    missing = len(expected - seen) if expected is not None and paging_ok and not read_issue else None
    extra = len(seen - expected) if expected is not None else None
    if missing:
        issue("MATCHING_ORDERS_MISSING")
    if extra:
        issue("UNEXPECTED_ORDERS")
    complete = expected is not None and paging_ok and not blocked and not read_issue and checked == len(seen)
    completeness = "DISCREPANT" if missing or extra else "VERIFIED" if complete else "UNCONFIRMED"
    if mismatches or missing or extra:
        status = "FAIL"
    elif blocked:
        status = "BLOCKED"
    elif not seen:
        status = "DATA_NOT_READY"
    elif not complete:
        status = "PARTIAL"
    else:
        status = "PASS"
    return QuantityFilterEvidence(
        status, observed_status, completeness, row_count, len(seen), checked, mismatches, missing, extra, tuple(issues)
    )
