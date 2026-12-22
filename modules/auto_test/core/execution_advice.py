"""Deterministic, read-only suggestions from structured execution evidence."""

import hashlib
import re
from collections.abc import Mapping, Sequence

from modules.auto_test.core.execution_models import FailureCode, ScenarioStatus, is_scenario_id

_CHECKS = {
    FailureCode.ASSERTION: "核对失败检查点的实际值、预期依据和对应版本。",
    FailureCode.DATA_NOT_READY: "核对样本条件、数量、环境和角色可见范围。",
    FailureCode.SOURCE_INCOMPLETE: "核对来源完整性、分页和缺失检查点。",
    FailureCode.AUTHENTICATION: "核对会话身份、角色授权及认证有效期。",
    FailureCode.ENVIRONMENT: "核对环境健康、配置与已授权访问范围。",
    FailureCode.TIMEOUT: "核对超时阶段、依赖响应及首次尝试记录。",
    FailureCode.AUTOMATION_ERROR: "核对脚本版本、失败阶段与脱敏异常栈。",
    FailureCode.EVIDENCE: "核对执行记录、检查点与证据关联。",
    FailureCode.SKIPPED: "核对跳过条件及场景适用性。",
    FailureCode.XFAIL: "核对已登记缺陷和预期失败条件。",
    FailureCode.XPASS: "复核预期失败已通过的证据及缺陷状态。",
    FailureCode.NOT_APPLICABLE: "核对场景适用范围及排除依据。",
    FailureCode.UNKNOWN: "先核对失败阶段和原始脱敏证据，再判断原因。",
}


def build_execution_advice(rows: Sequence[Mapping]) -> list[dict]:
    """Compatibility entry point returning advice only."""
    return build_execution_advice_report(rows)["advice"]


def build_execution_advice_report(rows: Sequence[Mapping]) -> dict:
    """Return advice and counts of unrecognized input without copying raw values."""
    advice = []
    counts = {"invalid_record": 0, "invalid_scenario_id": 0, "invalid_status": 0, "unknown_failure_code": 0}
    for row in rows:
        if not isinstance(row, Mapping):
            counts["invalid_record"] += 1
            continue
        scenario = row.get("scenario_id")
        if not is_scenario_id(scenario):
            counts["invalid_scenario_id"] += 1
            continue
        status = row.get("status")
        if (
            not isinstance(status, str)
            or status not in {s.value for s in ScenarioStatus}
            or status == ScenarioStatus.PASS.value
        ):
            if status != ScenarioStatus.PASS.value:
                counts["invalid_status"] += 1
            continue
        reason = row.get("failure_reason")
        try:
            code = FailureCode(reason.get("code")) if isinstance(reason, Mapping) else FailureCode.UNKNOWN
        except (ValueError, TypeError):
            code = FailureCode.UNKNOWN
        if code == FailureCode.UNKNOWN:
            counts["unknown_failure_code"] += 1
        checkpoints = row.get("checkpoint_results")
        ids = set()
        if isinstance(checkpoints, (list, tuple)):
            for checkpoint in checkpoints:
                if not isinstance(checkpoint, Mapping) or checkpoint.get("status") in ("PASS", "NOT_APPLICABLE"):
                    continue
                identity = checkpoint.get("checkpoint_id")
                if isinstance(identity, str) and re.fullmatch(r"[A-Z][A-Z0-9_-]{0,63}", identity):
                    ids.add(identity)
        attempt = row.get("attempt")
        run_id = row.get("run_id")
        run_ref = hashlib.sha256(run_id.encode()).hexdigest()[:16] if isinstance(run_id, str) and run_id else None
        safe_scenario = bool(re.fullmatch(r"[0-9]+:[A-Za-z0-9_.-]{1,128}", scenario))
        advice.append(
            {
                "run_ref": run_ref,
                "scenario_id": scenario if safe_scenario else None,
                "scenario_ref": None if safe_scenario else hashlib.sha256(scenario.encode()).hexdigest()[:16],
                "attempt": attempt if type(attempt) is int and attempt > 0 else None,
                "status": status,
                "failure_code": code.value,
                "checkpoint_ids": sorted(ids),
                "root_cause_confirmed": False,
                "next_check": _CHECKS[code],
            }
        )
    return {"advice": advice, "input_counts": counts}
