"""Offline CI stability metrics from structured attempt records."""

import json
import subprocess
import sys
from pathlib import Path

import pytest


def metrics(rows):
    from modules.auto_test.core.execution_metrics import summarize_execution_metrics

    return summarize_execution_metrics(rows)


def attempt(scenario, number, status, duration, code=None):
    return {
        "run_id": "synthetic",
        "scenario_id": f"1004106:{scenario}",
        "attempt": number,
        "status": status,
        "duration_seconds": duration,
        "failure_reason": {"code": code},
    }


def test_metrics_distinguish_first_failure_and_retries():
    rows = [
        attempt("S01", 1, "FAIL", 1, "ASSERTION"),
        attempt("S01", 2, "PASS", 2),
        attempt("S02", 1, "PASS", 3),
        attempt("S03", 1, "ERROR", 4, "TIMEOUT"),
    ]
    result = metrics(rows)
    assert result["eligible_scenarios"] == 3
    assert result["first_failure_rate"] == 2 / 3
    assert result["retry_rate"] == 1 / 3
    assert result["attempt_duration_p95_seconds"] == 4
    assert result["first_failure_codes"] == {"ASSERTION": 1, "TIMEOUT": 1}


def test_missing_first_attempt_is_excluded_and_duplicates_are_rejected():
    row = attempt("S01", 2, "PASS", 2)
    result = metrics([row])
    assert result["eligible_scenarios"] == 0
    assert result["incomplete_scenarios"] == 1
    assert result["first_failure_rate"] is None
    with pytest.raises(ValueError, match="duplicate"):
        metrics([row, row])


def test_invalid_duration_and_unknown_codes_are_not_invented():
    result = metrics([attempt("S01", 1, "FAIL", float("nan"), "private secret")])
    assert result["attempt_duration_p95_seconds"] is None
    assert result["first_failure_codes"] == {"UNKNOWN": 1}
    assert "secret" not in str(result)


def test_gaps_and_nonbinary_results_do_not_improve_rates():
    result = metrics(
        [attempt("S01", 1, "PASS", 1), attempt("S01", 3, "PASS", 1), attempt("S02", 1, "DATA_NOT_READY", 1)]
    )
    assert result["eligible_scenarios"] == 0
    assert result["incomplete_scenarios"] == 2
    assert result["retry_rate"] is None


def test_metrics_cli_accepts_jsonl_attempts():
    script = Path(__file__).resolve().parents[2] / "tools" / "execution_metrics.py"
    rows = [attempt("S01", 1, "FAIL", 1, "ASSERTION"), attempt("S01", 2, "PASS", 2)]
    result = subprocess.run(
        [sys.executable, str(script)],
        input="\n".join(map(json.dumps, rows)),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert result.returncode == 0
    assert json.loads(result.stdout) == metrics(rows)
