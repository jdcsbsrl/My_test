"""Local sales export content and independent-set evidence contracts."""

import hashlib
from dataclasses import replace

import pytest
from openpyxl import Workbook, load_workbook

from modules.auto_test.core.sales_order_export_reconciliation import (
    ComparisonField,
    ComparisonScope,
    SalesExportComparison,
    reconcile_sales_export,
)


@pytest.fixture
def comparison(tmp_path):
    path = tmp_path / "synthetic.xlsx"
    book = Workbook()
    book.active.append(["Order", "Amount"])
    book.active.append(["local-1", "12.30"])
    book.active.append(["local-2", "0.10"])
    book.save(path)
    scope = ComparisonScope("test", "local-role", "filter-1", "snapshot-1", "order")
    evidence = SalesExportComparison(
        scope,
        scope,
        "independent-list",
        "export-service",
        True,
        True,
        True,
        (ComparisonField("Order", "id"),),
        (ComparisonField("Amount", "amount", "decimal"),),
        [{"id": "local-1", "amount": "12.3"}, {"id": "local-2", "amount": "0.1"}],
        hashlib.sha256(path.read_bytes()).hexdigest(),
        "task-local",
    )
    return path, evidence


def test_complete_independent_comparison(comparison):
    path, evidence = comparison
    result = reconcile_sales_export(path, evidence)
    assert result["status"] == "PASS"
    assert result["export_rows"] == result["source_rows"] == 2
    assert result["field_mismatches"] == {}
    assert "local-1" not in str(result)


@pytest.mark.parametrize(
    "change",
    [
        "role",
        "filter",
        "snapshot",
        "environment",
        "grain",
        "same-source",
        "not-independent",
        "truthy-independent",
        "digest",
        "no-keys",
        "no-fields",
    ],
)
def test_incomparable_evidence_never_passes_or_fails_business(comparison, change):
    path, e = comparison
    if change in {"role", "filter", "snapshot", "environment", "grain"}:
        field = {
            "role": "role_scope",
            "filter": "filter_digest",
            "snapshot": "snapshot",
            "environment": "environment",
            "grain": "grain",
        }[change]
        e = replace(e, source_scope=replace(e.source_scope, **{field: "uat" if field == "environment" else "other"}))
    elif change == "same-source":
        e = replace(e, source_identity=e.export_source_identity + " ")
    elif change == "not-independent":
        e = replace(e, independent=False)
    elif change == "truthy-independent":
        e = replace(e, independent="false")
    elif change == "digest":
        e = replace(e, artifact_sha256="wrong")
    elif change == "no-keys":
        e = replace(e, key_fields=())
    else:
        e = replace(e, fields=())
    assert reconcile_sales_export(path, e)["status"] == "PARTIAL"


@pytest.mark.parametrize(
    "change,status,missing,extra,mismatches",
    [
        ("missing", "FAIL", 1, 0, {}),
        ("extra", "FAIL", 0, 1, {}),
        ("amount", "FAIL", 0, 0, {"Amount": 1}),
        ("partial-source", "PARTIAL", 0, 0, {}),
        ("partial-export", "PARTIAL", 0, 0, {}),
        ("invalid-decimal", "PARTIAL", 0, 0, {}),
        ("duplicate-source", "PARTIAL", 0, 0, {}),
        ("invalid-source-key", "PARTIAL", 0, 0, {}),
    ],
)
def test_reconciliation_differences_and_gaps(comparison, change, status, missing, extra, mismatches):
    path, e = comparison
    rows = list(e.source_rows)
    if change == "missing":
        rows.append({"id": "local-3", "amount": "1"})
    elif change == "extra":
        rows.pop()
    elif change == "amount":
        rows[0] = {"id": "local-1", "amount": "12.31"}
    elif change == "partial-source":
        rows.pop()
        e = replace(e, source_complete=False)
    elif change == "partial-export":
        e = replace(e, export_complete=False)
    elif change == "invalid-decimal":
        rows[0] = {"id": "local-1", "amount": "NaN"}
    elif change == "duplicate-source":
        rows.append(rows[0])
    else:
        rows.append({"id": None, "amount": "1"})
    result = reconcile_sales_export(path, replace(e, source_rows=rows))
    assert (result["status"], result["missing_rows"], result["extra_rows"], result["field_mismatches"]) == (
        status,
        missing,
        extra,
        mismatches,
    )


def test_duplicate_export_is_confirmed_only_with_unique_grain(comparison):
    path, e = comparison
    from openpyxl import load_workbook

    book = load_workbook(path)
    book.active.append(["local-1", "12.30"])
    book.save(path)
    e = replace(e, artifact_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    result = reconcile_sales_export(path, e)
    assert result["status"] == "FAIL" and result["duplicate_rows"] == 1


def test_no_evidence_never_claims_full_comparison(comparison):
    path, _ = comparison
    assert reconcile_sales_export(path, None)["status"] == "PARTIAL"


@pytest.mark.parametrize("second_sheet", ["empty", "data", "unconfirmed"])
def test_unconfirmed_worksheet_scope(comparison, second_sheet):
    path, evidence = comparison
    book = load_workbook(path)
    if second_sheet == "data":
        sheet = book.create_sheet("Other")
        sheet.append(["Order", "Amount"])
        sheet.append(["local-3", "3"])
    elif second_sheet == "unconfirmed":
        book.create_sheet("Notes").append(["Unconfirmed sheet"])
    else:
        book.create_sheet("Empty")
    book.save(path)
    evidence = replace(evidence, artifact_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    result = reconcile_sales_export(path, evidence)
    if second_sheet != "empty":  # E09, E10
        assert (result["status"], result["reason"]) == ("PARTIAL", "multiple_data_sheets_unconfirmed")
    else:  # E08
        assert result["status"] == "PASS" and result["export_rows"] == 2


@pytest.mark.parametrize("difference", ["missing", "extra"])
def test_invalid_amount_does_not_hide_identity_difference(comparison, difference):
    path, evidence = comparison
    book = load_workbook(path)
    book.active["B2"] = "bad"
    if difference == "missing":
        book.active.delete_rows(3)
    book.save(path)
    source = list(evidence.source_rows)
    if difference == "extra":
        source.pop()
    evidence = replace(evidence, source_rows=source, artifact_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    result = reconcile_sales_export(path, evidence)
    assert result["status"] == "FAIL" and result["unverifiable_rows"] == 1
    assert (result["missing_rows"], result["extra_rows"]) == ((1, 0) if difference == "missing" else (0, 1))


def test_unknown_export_identity_does_not_prove_missing(comparison):
    path, evidence = comparison
    book = load_workbook(path)
    book.active["A3"] = None
    book.save(path)
    evidence = replace(evidence, artifact_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    result = reconcile_sales_export(path, evidence)
    assert result["status"] == "PARTIAL" and result["missing_rows"] == 0
    assert result["unverifiable_rows"] == 1  # E13


def test_unverifiable_fields_count_each_row_once(comparison):
    path, evidence = comparison
    book = load_workbook(path)
    book.active["B2"] = "bad"
    book.active["C1"] = "Other"
    book.active["C2"] = "bad"
    book.active["C3"] = "1"
    book.save(path)
    evidence = replace(
        evidence,
        fields=evidence.fields + (ComparisonField("Other", "other", "decimal"),),
        source_rows=[dict(r, other="1") for r in evidence.source_rows],
        artifact_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
    )
    result = reconcile_sales_export(path, evidence)
    assert result["status"] == "PARTIAL" and result["unverifiable_rows"] == 1  # E14


@pytest.mark.parametrize("blank", ["   ", "\t", "\n"])
def test_blank_identity_is_not_valid(comparison, blank):
    path, evidence = comparison
    book = load_workbook(path)
    book.active["A2"] = blank
    book.save(path)
    source = [dict(evidence.source_rows[0], id=blank), evidence.source_rows[1]]
    evidence = replace(evidence, source_rows=source, artifact_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    result = reconcile_sales_export(path, evidence)
    assert result["status"] == "PARTIAL" and result["missing_rows"] == 0  # E15


def test_composite_identity_requires_all_components(comparison):
    path, evidence = comparison
    book = load_workbook(path)
    book.active["C1"] = "Line"
    book.active["C2"] = " "
    book.active["C3"] = "01"
    book.save(path)
    evidence = replace(
        evidence,
        key_fields=evidence.key_fields + (ComparisonField("Line", "line"),),
        source_rows=[dict(evidence.source_rows[0], line=" "), dict(evidence.source_rows[1], line="01")],
        artifact_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
    )
    result = reconcile_sales_export(path, evidence)
    assert result["status"] == "PARTIAL" and result["missing_rows"] == 0  # E16


def test_valid_identity_preserves_leading_zero_and_spaces(comparison):
    path, evidence = comparison
    book = load_workbook(path)
    book.active["A2"] = " 001 "
    book.active["A3"] = "001"
    book.save(path)
    source = [dict(evidence.source_rows[0], id=" 001 "), dict(evidence.source_rows[1], id="001")]
    evidence = replace(evidence, source_rows=source, artifact_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    assert reconcile_sales_export(path, evidence)["status"] == "PASS"  # E17


@pytest.mark.parametrize("extra_sheet", ["formula", "empty", "absent"])
def test_sheet_scope_detects_uncached_formulas(comparison, extra_sheet):
    path, evidence = comparison
    book = load_workbook(path)
    if extra_sheet == "formula":
        sheet = book.create_sheet("Formula")
        sheet.append(['="Order"', '="Amount"'])
        sheet.append(['="local-3"', "=1"])
    elif extra_sheet == "empty":
        book.create_sheet("Empty")
    book.save(path)
    if extra_sheet == "formula":
        cached = load_workbook(path, read_only=True, data_only=True)
        try:
            assert all(value is None for row in cached.worksheets[1].values for value in row)
        finally:
            cached.close()
    evidence = replace(evidence, artifact_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    result = reconcile_sales_export(path, evidence)
    if extra_sheet == "formula":  # E24
        assert (result["status"], result["reason"]) == ("PARTIAL", "multiple_data_sheets_unconfirmed")
    else:  # E25, E26
        assert result["status"] == "PASS" and result["export_rows"] == 2
