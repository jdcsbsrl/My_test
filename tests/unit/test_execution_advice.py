"""Offline evidence-based advice must never change execution decisions."""

from copy import deepcopy
import json
import subprocess
import sys
from pathlib import Path


def advise(rows):
    from modules.auto_test.core.execution_advice import build_execution_advice

    return build_execution_advice(rows)


def test_advice_uses_structured_evidence_without_echoing_secrets():
    rows = [
        {
            "scenario_id": "1004106:S01",
            "attempt": 2,
            "status": "FAIL",
            "failure_reason": {"code": "ASSERTION", "message": "password=secret"},
            "checkpoint_results": [{"checkpoint_id": "CHECK_1", "status": "FAIL", "reason": "Bearer secret"}],
        }
    ]
    original = deepcopy(rows)
    result = advise(rows)
    assert rows == original
    assert result[0]["scenario_id"] == "1004106:S01"
    assert result[0]["checkpoint_ids"] == ["CHECK_1"]
    assert result[0]["failure_code"] == "ASSERTION"
    assert "secret" not in str(result)
    assert result == advise(rows)


def test_missing_or_unknown_evidence_is_not_a_confirmed_root_cause():
    result = advise(
        [
            {
                "scenario_id": "1004106:S02",
                "attempt": 1,
                "status": "ERROR",
                "failure_reason": {"code": "untrusted secret"},
            }
        ]
    )
    assert result[0]["failure_code"] == "UNKNOWN"
    assert result[0]["checkpoint_ids"] == []
    assert result[0]["root_cause_confirmed"] is False
    assert "secret" not in str(result)


def test_passes_and_invalid_scenario_ids_do_not_generate_advice():
    assert (
        advise([{"scenario_id": "1004106:S01", "status": "PASS"}, {"scenario_id": "password=secret", "status": "FAIL"}])
        == []
    )


def test_summary_cli_and_run_reference_are_read_only():
    script = Path(__file__).resolve().parents[2] / "tools" / "execution_advice.py"
    rows = [
        {
            "run_id": "private-run",
            "scenario_id": "1004106:S01",
            "attempt": 1,
            "status": "BLOCKED",
            "failure_reason": {"code": "ENVIRONMENT"},
        }
    ]
    result = subprocess.run(
        [sys.executable, str(script)],
        input=json.dumps({"current_scenario_results": rows}),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert result.returncode == 0
    output = json.loads(result.stdout)
    assert output == advise(rows)
    assert len(output[0]["run_ref"]) == 16
    assert "private-run" not in result.stdout
