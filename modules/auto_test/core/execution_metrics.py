"""Summarize CI stability from complete, structured attempt sequences."""

import math
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence

from modules.auto_test.core.execution_models import FailureCode, ScenarioStatus, is_scenario_id


def summarize_execution_metrics(rows: Sequence[Mapping]) -> dict:
    """Use first attempts for failure rate and nearest-rank P95 for attempt duration.

    Only contiguous sequences starting at attempt one with a binary first result
    enter the rates. Incomplete scenarios and invalid durations are counted separately.
    """
    groups = defaultdict(dict)
    for row in rows:
        if not isinstance(row, Mapping):
            raise ValueError("Invalid attempt record")
        run, scenario, attempt = row.get("run_id"), row.get("scenario_id"), row.get("attempt")
        if (
            not isinstance(run, str)
            or not run
            or not isinstance(scenario, str)
            or not is_scenario_id(scenario)
            or type(attempt) is not int
            or attempt < 1
        ):
            raise ValueError("Invalid attempt identity")
        if attempt in groups[(run, scenario)]:
            raise ValueError("duplicate attempt identity")
        groups[(run, scenario)][attempt] = row

    eligible = incomplete = failures = retried = invalid_durations = 0
    durations, codes = [], Counter()
    statuses = {status.value for status in ScenarioStatus}
    for attempts in groups.values():
        numbers = sorted(attempts)
        first = attempts.get(1, {})
        if (
            numbers != list(range(1, len(numbers) + 1))
            or first.get("status") not in ("PASS", "FAIL", "ERROR")
            or any(not isinstance(row.get("status"), str) or row["status"] not in statuses for row in attempts.values())
        ):
            incomplete += 1
            continue
        eligible += 1
        retried += int(len(attempts) > 1)
        if first["status"] in ("FAIL", "ERROR"):
            failures += 1
            reason = first.get("failure_reason")
            try:
                code = FailureCode(reason.get("code")) if isinstance(reason, Mapping) else FailureCode.UNKNOWN
            except (ValueError, TypeError):
                code = FailureCode.UNKNOWN
            codes[code.value] += 1
        for row in attempts.values():
            value = row.get("duration_seconds")
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                invalid_durations += 1
            else:
                durations.append(value)
    durations.sort()
    p95 = durations[math.ceil(0.95 * len(durations)) - 1] if durations else None
    return {
        "eligible_scenarios": eligible,
        "incomplete_scenarios": incomplete,
        "first_failure_rate": failures / eligible if eligible else None,
        "retry_rate": retried / eligible if eligible else None,
        "attempt_duration_p95_seconds": p95,
        "duration_samples": len(durations),
        "invalid_durations": invalid_durations,
        "first_failure_codes": dict(sorted(codes.items())),
    }
