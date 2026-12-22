"""只读样本查找契约。来源由调用方显式注册，默认不连接任何业务系统。"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol


def _identifier(value: str) -> None:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,79}", value):
        raise ValueError("领域、来源及条件字段必须为安全标识")


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("样本时间必须包含时区")
    return value.astimezone(timezone.utc)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _present(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, dict, set, frozenset)):
        return bool(value)
    return True


@dataclass(frozen=True)
class DataScope:
    principal: str = field(repr=False)
    permission_version: str = field(repr=False)
    warehouses: tuple[str, ...] = field(default=(), repr=False)
    stores: tuple[str, ...] = field(default=(), repr=False)

    def __post_init__(self):
        if not isinstance(self.principal, str) or not self.principal.strip() or not self.permission_version:
            raise ValueError("需要账号或角色范围及权限版本")
        object.__setattr__(self, "warehouses", tuple(sorted(set(self.warehouses))))
        object.__setattr__(self, "stores", tuple(sorted(set(self.stores))))


@dataclass(frozen=True)
class DataCondition:
    field: str
    operator: str
    value: Any = field(repr=False)

    def __post_init__(self):
        _identifier(self.field)
        if self.operator not in {"eq", "in", "gte", "lte", "contains"}:
            raise ValueError("不支持的条件操作符")
        if isinstance(self.value, list):
            object.__setattr__(self, "value", tuple(self.value))
        if self.operator == "in" and not isinstance(self.value, tuple):
            raise ValueError("in 条件需要序列")
        try:
            json.dumps(self.value, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ValueError("条件值必须可序列化") from exc

    def matches(self, fields: dict) -> bool:
        if self.field not in fields or fields[self.field] is None:
            return False
        actual = fields[self.field]
        try:
            if self.operator == "eq":
                return type(actual) is type(self.value) and actual == self.value
            if self.operator == "in":
                return any(type(actual) is type(value) and actual == value for value in self.value)
            if self.operator == "gte":
                return not isinstance(actual, bool) and actual >= self.value
            if self.operator == "lte":
                return not isinstance(actual, bool) and actual <= self.value
            return isinstance(actual, (list, tuple, set, str)) and self.value in actual
        except (TypeError, ValueError):
            return False


@dataclass(frozen=True)
class DataRequest:
    domain: str
    environment: str
    scope: DataScope
    required: tuple[DataCondition, ...]
    sources: tuple[str, ...]
    data_version: str = field(repr=False)
    optional: tuple[DataCondition, ...] = ()
    required_fields: tuple[str, ...] = ()
    minimum: int = 1
    max_queries: int = 10
    max_candidates: int = 100
    timeout_seconds: float = 5
    cache_ttl_seconds: float = 30

    def __post_init__(self):
        _identifier(self.domain)
        if self.environment not in {"test", "uat"} or not self.data_version:
            raise ValueError("需要 test/uat 环境及明确的数据版本")
        if not isinstance(self.scope, DataScope) or not self.sources or not self.required:
            raise ValueError("需要范围、来源及必要条件")
        if len(set(self.sources)) != len(self.sources):
            raise ValueError("来源不可重复")
        if any(not isinstance(c, DataCondition) for c in (*self.required, *self.optional)):
            raise ValueError("条件必须使用 DataCondition")
        for source in self.sources:
            _identifier(source)
        for name in self.required_fields:
            _identifier(name)
        for name in ("minimum", "max_queries", "max_candidates"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError("数量和查询预算必须为正整数")
        if self.timeout_seconds <= 0 or self.cache_ttl_seconds < 0:
            raise ValueError("超时必须为正数，缓存有效期不能为负")

    def cache_key(self) -> str:
        payload = json.dumps(asdict(self), sort_keys=True, ensure_ascii=False, allow_nan=False)
        return hashlib.sha256(payload.encode()).hexdigest()


@dataclass(frozen=True)
class SampleRef:
    source: str
    reference: str = field(repr=False)

    def __post_init__(self):
        _identifier(self.source)
        if not isinstance(self.reference, str) or not self.reference.strip():
            raise ValueError("样本引用不能为空")


@dataclass(frozen=True)
class DataSample:
    ref: SampleRef
    domain: str
    environment: str
    scope: DataScope = field(repr=False)
    data_version: str = field(repr=False)
    valid_until: datetime
    fields: dict[str, Any] = field(repr=False)
    visibility_verified: bool = False
    complete: bool = False
    warehouse: str | None = field(default=None, repr=False)
    store: str | None = field(default=None, repr=False)
    valid_from: datetime | None = None
    verified_fields: frozenset[str] = frozenset()


@dataclass(frozen=True)
class SourcePage:
    samples: tuple[DataSample, ...]
    next_cursor: str | None = field(default=None, repr=False)
    complete: bool = False
    visibility_complete: bool = True


class SampleSource(Protocol):
    name: str
    simulation: bool

    def fetch_page(self, request: DataRequest, cursor: str | None, limit: int, deadline: float) -> SourcePage: ...

    def fetch_sample(self, request: DataRequest, reference: str, deadline: float) -> DataSample | None: ...


class MemorySampleSource:
    """隔离模拟来源，可更新样本以验证缓存失效。"""

    simulation = True

    def __init__(self, name: str, samples: list[DataSample]):
        _identifier(name)
        if any(sample.ref.source != name for sample in samples):
            raise ValueError("模拟样本来源不一致")
        self.name = name
        self.samples = list(samples)
        self.available = True
        self.visibility_complete = True

    def fetch_page(self, request: DataRequest, cursor: str | None, limit: int, deadline: float) -> SourcePage:
        if not self.available:
            raise OSError("simulation source unavailable")
        if time.monotonic() >= deadline:
            raise TimeoutError
        rows = [s for s in self.samples if s.domain == request.domain and s.environment == request.environment]
        start = int(cursor or 0)
        end = min(start + limit, len(rows))
        return SourcePage(
            tuple(rows[start:end]), str(end) if end < len(rows) else None, end == len(rows), self.visibility_complete
        )

    def fetch_sample(self, request: DataRequest, reference: str, deadline: float) -> DataSample | None:
        if not self.available:
            raise OSError("simulation source unavailable")
        if time.monotonic() >= deadline:
            raise TimeoutError
        return next(
            (
                s
                for s in self.samples
                if s.ref.reference == reference and s.domain == request.domain and s.environment == request.environment
            ),
            None,
        )


@dataclass(frozen=True)
class ValidationResult:
    status: str
    missing_fields: tuple[str, ...] = ()
    sample: DataSample | None = field(default=None, repr=False)


@dataclass
class FindResult:
    status: str
    samples: tuple[DataSample, ...] = field(repr=False)
    queries: int = 0
    examined: int = 0
    sources: tuple[str, ...] = ()
    rejections: dict[str, int] = field(default_factory=dict)
    missing_fields: tuple[str, ...] = ()
    missing_count: int = 0
    cache_hit: bool = False
    exhaustive: bool = False
    source_status: dict[str, str] = field(default_factory=dict)
    matched_field_sets: tuple[frozenset[str], ...] = field(default=(), repr=False)
    request_summary: dict = field(default_factory=dict)

    def to_report(self) -> dict:
        """报告只含计数、字段名和状态，不包含业务原值。"""
        return {
            "status": self.status,
            "matched": len(self.samples),
            "queries": self.queries,
            "examined": self.examined,
            "sources": list(self.sources),
            "rejections": dict(self.rejections),
            "missing_fields": list(self.missing_fields),
            "missing_count": self.missing_count,
            "cache_hit": self.cache_hit,
            "exhaustive": self.exhaustive,
            "source_status": dict(self.source_status),
            "request": dict(self.request_summary),
        }

    def record_readiness(self, recorder, checkpoint_id: str, *, evidence_ref: str | None = None) -> None:
        """仅记录样本就绪检查点，业务断言仍由调用方独立记录。"""
        if self.status == "MATCH":
            if not evidence_ref:
                raise ValueError("就绪通过需要脱敏证据引用")
            status, reason = "PASS", None
        elif self.status in {
            "TIMEOUT",
            "BUDGET_EXHAUSTED",
            "SOURCE_UNAVAILABLE",
            "SOURCE_INCOMPLETE",
            "ACCESS_INSUFFICIENT",
        }:
            status, reason = "BLOCKED", f"Sample lookup blocked: {self.status}"
        else:
            status = "PARTIAL" if self.samples else "DATA_NOT_READY"
            reason = f"Required sample conditions incomplete: {self.status}"
        recorder.record(
            checkpoint_id,
            status,
            evidence=evidence_ref if status == "PASS" else None,
            reason=reason,
            observation={
                "matched_count": len(self.samples),
                "query_count": self.queries,
                "missing_count": self.missing_count,
            },
        )


class DataRequirementNotMet(RuntimeError):
    def __init__(self, result: FindResult):
        self.result = result
        super().__init__(f"required sample conditions not met: {result.status}")


def _check_sample(sample: DataSample | None, request: DataRequest, now: datetime) -> ValidationResult:
    if sample is None:
        return ValidationResult("STALE")
    if sample.domain != request.domain or sample.environment != request.environment:
        return ValidationResult("SCOPE_MISMATCH")
    if not sample.visibility_verified or sample.scope != request.scope:
        return ValidationResult("ACCESS_INSUFFICIENT")
    if request.scope.warehouses and sample.warehouse not in request.scope.warehouses:
        return ValidationResult("ACCESS_INSUFFICIENT")
    if request.scope.stores and sample.store not in request.scope.stores:
        return ValidationResult("ACCESS_INSUFFICIENT")
    try:
        if (
            sample.data_version != request.data_version
            or _utc(sample.valid_until) <= _utc(now)
            or (sample.valid_from is not None and _utc(sample.valid_from) > _utc(now))
        ):
            return ValidationResult("STALE")
    except ValueError:
        return ValidationResult("STALE")
    missing = {c.field for c in request.required if not c.matches(sample.fields)}
    missing.update(name for name in request.required_fields if not _present(sample.fields.get(name)))
    if not sample.complete:
        missing.update(
            name
            for name in ({c.field for c in request.required} | set(request.required_fields))
            if name not in sample.verified_fields
        )
        return ValidationResult("INCOMPLETE", tuple(sorted(missing)))
    if missing:
        return ValidationResult("PARTIAL_MATCH", tuple(sorted(missing)))
    return ValidationResult("VALID", sample=sample)


def _verified_fields(sample: DataSample, request: DataRequest) -> frozenset[str]:
    names = {c.field for c in request.required} | set(request.required_fields)
    if not sample.complete:
        names &= set(sample.verified_fields)
    return frozenset(
        name
        for name in names
        if (name not in request.required_fields or _present(sample.fields.get(name)))
        and all(c.matches(sample.fields) for c in request.required if c.field == name)
    )


def _source_allowed(source: SampleSource, request: DataRequest, lifecycle) -> None:
    if not source.simulation:
        lifecycle.authorize_source_read(source.name, request.environment)


def _request_summary(request: DataRequest) -> dict:
    return {
        "domain": request.domain,
        "environment": request.environment,
        "scope": {
            "principal_present": True,
            "warehouse_count": len(request.scope.warehouses),
            "store_count": len(request.scope.stores),
            "permission_version_present": True,
        },
        "required": [{"field": c.field, "operator": c.operator} for c in request.required],
        "required_fields": list(request.required_fields),
        "optional": [{"field": c.field, "operator": c.operator} for c in request.optional],
        "minimum": request.minimum,
        "data_version_present": True,
        "budget": {
            "max_queries": request.max_queries,
            "max_candidates": request.max_candidates,
            "timeout_seconds": request.timeout_seconds,
        },
    }


def validate_sample(
    ref: SampleRef, request: DataRequest, sources: dict[str, SampleSource], *, lifecycle, now: datetime | None = None
) -> ValidationResult:
    if ref.source not in request.sources or ref.source not in sources:
        return ValidationResult("SOURCE_UNAVAILABLE")
    source = sources[ref.source]
    _source_allowed(source, request, lifecycle)
    deadline = time.monotonic() + request.timeout_seconds
    try:
        sample = source.fetch_sample(request, ref.reference, deadline)
        _source_allowed(source, request, lifecycle)
        if time.monotonic() > deadline:
            return ValidationResult("TIMEOUT")
        if sample is not None and sample.ref != ref:
            return ValidationResult("SCOPE_MISMATCH")
        return _check_sample(sample, request, now or datetime.now(timezone.utc))
    except TimeoutError:
        _source_allowed(source, request, lifecycle)
        return ValidationResult("TIMEOUT")
    except (OSError, ConnectionError):
        _source_allowed(source, request, lifecycle)
        return ValidationResult("SOURCE_UNAVAILABLE")


def find_samples(request: DataRequest, sources: dict[str, SampleSource], lifecycle) -> FindResult:
    deadline = time.monotonic() + request.timeout_seconds
    now = _now()
    queries = examined = 0
    matches: list[DataSample] = []
    rejected: Counter = Counter()
    missing: set[str] = set()
    source_status: dict[str, str] = {}
    seen: set[SampleRef] = set()
    evidence_samples: list[DataSample] = []
    cache_hit = False
    exhausted = timed_out = False

    def accept(sample: DataSample | None, source_name: str) -> None:
        if sample is not None and (sample.ref.source != source_name or sample.ref in seen):
            rejected["DUPLICATE_OR_INVALID_REF"] += 1
            return
        if sample is not None:
            seen.add(sample.ref)
        check = _check_sample(sample, request, _now())
        if sample is not None and check.status in {"VALID", "PARTIAL_MATCH", "INCOMPLETE"}:
            evidence_samples.append(sample)
        if check.status == "VALID":
            matches.append(sample)
        else:
            rejected[check.status] += 1
            missing.update(check.missing_fields)

    def final_check() -> tuple[frozenset[str], ...]:
        instant = _now()
        valid = []
        for sample in matches:
            check = _check_sample(sample, request, instant)
            if check.status == "VALID":
                valid.append(sample)
            else:
                rejected[check.status] += 1
        matches[:] = valid
        evidence_samples[:] = [
            s
            for s in evidence_samples
            if _check_sample(s, request, instant).status in {"VALID", "PARTIAL_MATCH", "INCOMPLETE"}
        ]
        return tuple(_verified_fields(s, request) for s in evidence_samples)

    cached = lifecycle.sample_pool_get(request.cache_key(), now)
    if cached:
        cache_hit = True
        for ref in cached:
            if queries >= request.max_queries or examined >= request.max_candidates or time.monotonic() >= deadline:
                exhausted = True
                break
            source = sources.get(ref.source) if ref.source in request.sources else None
            if source is None:
                rejected["SOURCE_UNAVAILABLE"] += 1
                continue
            _source_allowed(source, request, lifecycle)
            queries += 1
            source_status[ref.source] = "CACHE_REVALIDATED"
            try:
                sample = source.fetch_sample(request, ref.reference, deadline)
                _source_allowed(source, request, lifecycle)
                examined += int(sample is not None)
                if time.monotonic() > deadline:
                    timed_out = True
                    break
                if sample is not None and sample.ref != ref:
                    rejected["SCOPE_MISMATCH"] += 1
                    continue
                accept(sample, ref.source)
            except TimeoutError:
                _source_allowed(source, request, lifecycle)
                timed_out = True
                rejected["TIMEOUT"] += 1
                source_status[ref.source] = "TIMEOUT"
                break
            except (OSError, ConnectionError):
                _source_allowed(source, request, lifecycle)
                rejected["SOURCE_UNAVAILABLE"] += 1
                source_status[ref.source] = "SOURCE_UNAVAILABLE"
        matched_fields = final_check()
        if len(matches) >= request.minimum:
            return FindResult(
                "MATCH",
                tuple(matches),
                queries,
                examined,
                tuple(source_status),
                dict(rejected),
                (),
                0,
                True,
                False,
                source_status,
                tuple(matched_fields),
                _request_summary(request),
            )
        lifecycle.sample_pool_drop(request.cache_key())
        # 保留已验证引用，避免重新查询时重复计算同一候选。

    for name in request.sources:
        source = sources.get(name)
        if source is None:
            source_status[name] = "SOURCE_UNAVAILABLE"
            rejected["SOURCE_UNAVAILABLE"] += 1
            continue
        cursor = None
        cursors: set[str] = set()
        while True:
            if time.monotonic() >= deadline:
                timed_out = True
                break
            if queries >= request.max_queries or examined >= request.max_candidates:
                exhausted = True
                break
            _source_allowed(source, request, lifecycle)
            limit = min(request.max_candidates - examined, max(request.minimum, 20))
            queries += 1
            try:
                page = source.fetch_page(request, cursor, limit, deadline)
                _source_allowed(source, request, lifecycle)
            except TimeoutError:
                _source_allowed(source, request, lifecycle)
                timed_out = True
                source_status[name] = "TIMEOUT"
                rejected["TIMEOUT"] += 1
                break
            except (OSError, ConnectionError):
                _source_allowed(source, request, lifecycle)
                source_status[name] = "SOURCE_UNAVAILABLE"
                rejected["SOURCE_UNAVAILABLE"] += 1
                break
            if time.monotonic() > deadline:
                timed_out = True
                source_status[name] = "TIMEOUT"
                break
            if not isinstance(page, SourcePage) or len(page.samples) > limit:
                source_status[name] = "SOURCE_INCOMPLETE"
                rejected["SOURCE_INCOMPLETE"] += 1
                break
            if not page.visibility_complete or source_status.get(name) == "ACCESS_INSUFFICIENT":
                source_status[name] = "ACCESS_INSUFFICIENT"
            else:
                source_status[name] = "COMPLETE" if page.complete else "PARTIAL"
            examined += len(page.samples)
            for sample in page.samples:
                if sample.ref in seen:
                    continue
                accept(sample, name)
            final_check()
            if len(matches) >= request.minimum or page.complete:
                break
            if not page.next_cursor or page.next_cursor in cursors:
                source_status[name] = "SOURCE_INCOMPLETE"
                rejected["SOURCE_INCOMPLETE"] += 1
                break
            cursors.add(page.next_cursor)
            cursor = page.next_cursor
        if len(matches) >= request.minimum or exhausted or (timed_out and time.monotonic() >= deadline):
            break

    matched_fields = final_check()
    matches.sort(key=lambda sample: sum(c.matches(sample.fields) for c in request.optional), reverse=True)
    gap = max(0, request.minimum - len(matches))
    exhaustive = (
        not exhausted
        and not timed_out
        and len(source_status) == len(request.sources)
        and all(value == "COMPLETE" for value in source_status.values())
    )
    if not gap:
        status = "MATCH"
    elif timed_out:
        status = "TIMEOUT"
    elif exhausted:
        status = "BUDGET_EXHAUSTED"
    elif "ACCESS_INSUFFICIENT" in source_status.values() or rejected["ACCESS_INSUFFICIENT"]:
        status = "ACCESS_INSUFFICIENT"
    elif "SOURCE_UNAVAILABLE" in source_status.values() or "SOURCE_INCOMPLETE" in source_status.values():
        status = "SOURCE_UNAVAILABLE"
    elif matches and exhaustive:
        status = "INSUFFICIENT_COUNT"
    elif rejected["STALE"]:
        status = "STALE"
    elif any(fields & {condition.field for condition in request.required} for fields in matched_fields):
        status = "PARTIAL_MATCH"
    else:
        status = "NO_MATCH" if exhaustive else "SOURCE_INCOMPLETE"
    matches = matches[: request.minimum]
    if not gap and request.cache_ttl_seconds:
        expiry = min([now + timedelta(seconds=request.cache_ttl_seconds)] + [s.valid_until for s in matches])
        lifecycle.sample_pool_put(request.cache_key(), tuple(s.ref for s in matches), expiry)
    all_fields = {c.field for c in request.required} | set(request.required_fields)
    missing = (
        {name for name in all_fields if sum(name in fields for fields in matched_fields) < request.minimum}
        if gap and status != "INSUFFICIENT_COUNT"
        else set()
    )
    return FindResult(
        status,
        tuple(matches),
        queries,
        examined,
        tuple(source_status),
        dict(rejected),
        tuple(sorted(missing)),
        gap,
        cache_hit,
        exhaustive,
        source_status,
        tuple(matched_fields),
        _request_summary(request),
    )


def analyze_gap(result: FindResult, request: DataRequest, checkpoints: dict[str, tuple[str, ...]]) -> dict:
    """按同一候选的已核实字段判断哪些检查点可继续核实。"""
    for checkpoint, names in checkpoints.items():
        _identifier(checkpoint)
        for name in names:
            _identifier(name)
    known = {c.field for c in request.required} | set(request.required_fields)
    available, unavailable = [], []
    for checkpoint, names in checkpoints.items():
        if not names or not set(names) <= known:
            unavailable.append(checkpoint)
        elif sum(set(names) <= fields for fields in result.matched_field_sets) >= request.minimum:
            available.append(checkpoint)
        else:
            unavailable.append(checkpoint)
    steps = [f"补充或核实必要条件 {name}" for name in result.missing_fields] if result.missing_count else []
    if result.status == "INSUFFICIENT_COUNT" and result.missing_count:
        steps.append(f"补充至少 {result.missing_count} 个满足全部必要条件的样本")
    return {
        **result.to_report(),
        "verified_fields": sorted(set().union(*result.matched_field_sets) if result.matched_field_sets else set()),
        "continue_checkpoints": available,
        "unverifiable_checkpoints": unavailable,
        "preparation_steps": steps,
    }
