"""Reconcile sales export rows only against explicitly scoped, independent evidence."""

from __future__ import annotations

import hashlib
import zipfile
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException


@dataclass(frozen=True)
class ComparisonScope:
    environment: str
    role_scope: str
    filter_digest: str
    snapshot: str
    grain: str

    def valid(self) -> bool:
        return self.environment in {"test", "uat"} and all(
            isinstance(v, str) and v.strip() for v in (self.role_scope, self.filter_digest, self.snapshot, self.grain)
        )


@dataclass(frozen=True)
class ComparisonField:
    column: str
    source_field: str
    kind: str = "text"

    def __post_init__(self):
        if not self.column or not self.source_field or self.kind not in {"text", "decimal"}:
            raise ValueError("Invalid confirmed comparison field")


@dataclass(frozen=True)
class SalesExportComparison:
    export_scope: ComparisonScope
    source_scope: ComparisonScope
    source_identity: str
    export_source_identity: str
    independent: bool
    source_complete: bool
    export_complete: bool
    key_fields: tuple[ComparisonField, ...]
    fields: tuple[ComparisonField, ...]
    source_rows: Sequence[Mapping[str, Any]] = field(repr=False)
    artifact_sha256: str
    task_id: str


def _value(value: Any, kind: str) -> Any:
    if kind == "text":
        if not isinstance(value, str) or not value:
            raise ValueError("Missing or non-text value")
        return value
    if isinstance(value, bool) or value is None:
        raise ValueError("Missing decimal value")
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("Invalid decimal value") from None
    if not number.is_finite():
        raise ValueError("Invalid decimal value")
    return number


def reconcile_sales_export(path: Path, evidence: SalesExportComparison | None) -> dict[str, Any]:
    """Return bounded counts and field names, without business values or identifiers."""
    result = {
        "status": "PARTIAL",
        "reason": "independent_evidence_missing",
        "export_rows": 0,
        "source_rows": 0,
        "missing_rows": 0,
        "extra_rows": 0,
        "duplicate_rows": 0,
        "field_mismatches": {},
        "unverifiable_rows": 0,
    }
    if evidence is None:
        return result
    try:
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
    except OSError:
        result["reason"] = "artifact_unavailable"
        return result
    if not evidence.task_id or digest != evidence.artifact_sha256:
        result["reason"] = "artifact_evidence_mismatch"
        return result
    if (
        evidence.independent is not True
        or not isinstance(evidence.source_identity, str)
        or not isinstance(evidence.export_source_identity, str)
        or not evidence.source_identity.strip()
        or not evidence.export_source_identity.strip()
        or evidence.source_identity.strip() == evidence.export_source_identity.strip()
        or not evidence.export_scope.valid()
        or evidence.export_scope != evidence.source_scope
    ):
        result["reason"] = "incomparable_source_scope"
        return result
    if not evidence.key_fields:
        result["reason"] = "confirmed_row_identity_missing"
        return result
    if not evidence.fields:
        result["reason"] = "confirmed_comparison_fields_missing"
        return result
    rules = evidence.key_fields + evidence.fields
    if len({r.column for r in rules}) != len(rules) or len({r.source_field for r in rules}) != len(rules):
        result["reason"] = "ambiguous_field_mapping"
        return result

    try:
        book = load_workbook(path, read_only=True, data_only=True)
    except (OSError, ValueError, KeyError, zipfile.BadZipFile, InvalidFileException):
        result["reason"] = "invalid_workbook"
        return result
    try:
        try:
            # Inspect formula text as well as literal values for sheet scope.
            # The comparison itself continues to use cached values.
            structure = load_workbook(path, read_only=True, data_only=False)
            try:
                data_sheets = [
                    index
                    for index, sheet in enumerate(structure.worksheets)
                    if any(
                        any(value is not None and value != "" for value in row)
                        for row in sheet.iter_rows(values_only=True)
                    )
                ]
            finally:
                structure.close()
        except (OSError, ValueError, KeyError, SyntaxError, zipfile.BadZipFile, InvalidFileException):
            result["reason"] = "invalid_workbook"
            return result
        if len(data_sheets) != 1:
            result["reason"] = "multiple_data_sheets_unconfirmed" if data_sheets else "empty_workbook"
            return result
        rows = book.worksheets[data_sheets[0]].iter_rows(values_only=True)
        headers = next(rows, ())
        if any(not isinstance(h, str) or not h for h in headers) or len(set(headers)) != len(headers):
            result["reason"] = "ambiguous_headers"
            return result
        if any(rule.column not in headers for rule in rules):
            result["status"], result["reason"] = "FAIL", "required_column_missing"
            return result
        try:
            exported = [dict(zip(headers, row, strict=True)) for row in rows]
        except (OSError, ValueError, KeyError, SyntaxError, zipfile.BadZipFile):
            result["reason"] = "invalid_workbook"
            return result
    finally:
        book.close()
    result["export_rows"], result["source_rows"] = len(exported), len(evidence.source_rows)

    def key(row, source):
        identity = tuple(_value(row.get(r.source_field if source else r.column), r.kind) for r in evidence.key_fields)
        if any(isinstance(value, str) and not value.strip() for value in identity):
            raise ValueError("Blank identity component")
        return identity

    source = {}
    ambiguous = set()
    source_identity_incomplete = False
    for row in evidence.source_rows:
        if not isinstance(row, Mapping):
            result["unverifiable_rows"] += 1
            source_identity_incomplete = True
            continue
        try:
            identity = key(row, True)
        except ValueError:
            result["unverifiable_rows"] += 1
            source_identity_incomplete = True
            continue
        if identity in source:
            ambiguous.add(identity)
        source[identity] = row
    source_keys_complete = not source_identity_incomplete and not ambiguous
    export_identity_incomplete = False
    seen = set()
    mismatches = Counter()
    for row in exported:
        try:
            identity = key(row, False)
        except ValueError:
            result["unverifiable_rows"] += 1
            export_identity_incomplete = True
            continue
        if identity in seen:
            result["duplicate_rows"] += 1
        seen.add(identity)
        if identity in ambiguous:
            result["unverifiable_rows"] += 1
            continue
        if identity not in source:
            if evidence.source_complete is True and source_keys_complete:
                result["extra_rows"] += 1
            else:
                result["unverifiable_rows"] += 1
            continue
        row_unverifiable = False
        for rule in evidence.fields:
            try:
                actual = _value(row.get(rule.column), rule.kind)
                expected = _value(source[identity].get(rule.source_field), rule.kind)
            except ValueError:
                row_unverifiable = True
                continue
            if actual != expected:
                mismatches[rule.column] += 1
        if row_unverifiable:
            result["unverifiable_rows"] += 1
    if evidence.export_complete is True and source_keys_complete and not export_identity_incomplete:
        result["missing_rows"] = len(set(source) - seen)
    result["field_mismatches"] = dict(mismatches)
    if result["duplicate_rows"] or result["extra_rows"] or result["missing_rows"] or mismatches:
        result["status"], result["reason"] = "FAIL", "confirmed_difference"
    elif (
        evidence.source_complete is True
        and evidence.export_complete is True
        and not result["unverifiable_rows"]
        and not ambiguous
        and exported
        and source
    ):
        result["status"], result["reason"] = "PASS", "complete_comparison"
    else:
        result["reason"] = "comparison_incomplete"
    return result
