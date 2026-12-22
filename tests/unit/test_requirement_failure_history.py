"""CR5-01 的累计失败身份、环境隔离及门禁状态迁移。"""

from datetime import datetime, timedelta
import json

import pytest

from tools.requirement_history import restore
from tools.run_regression import _archive_scenario_state, _cumulative_requirement_gate, _select_requirement_scenarios


@pytest.fixture
def history(tmp_path):
    root = tmp_path / "workspace"
    (root / "需求/2026/12_模拟").mkdir(parents=True)
    reports = tmp_path / ".runtime/reports"
    reports.mkdir(parents=True)
    name = "requirement_12_sample.json"
    (reports / name).write_text("{}", encoding="utf-8")
    scenes = [{"id": sid, "signature": sid, "priority": "P0", "fields": {}} for sid in ("S1", "S2")]
    batches = []

    def record(
        state, *, sid="S1", env="test", bug="", associate=False, target="", close=False, repeat=False, replay_index=None
    ):
        row = {"场景": sid, "结果": state, "方式": "自动化", "摘要": "模拟", "依据": [name]}
        if state != "通过":
            row["下一步"] = "核实后继续验证"
        if bug:
            row["缺陷"] = bug
        if associate:
            row["关联历史失败"] = "是"
        if target:
            row["关联失败时间"] = target
        if close:
            row.update(方式="用户确认", 来源="模拟确认", 日期="2026-12-16", 范围=sid, 缺陷关闭="是")
        if repeat or replay_index is not None:
            batch = batches[-1 if replay_index is None else replay_index]
        else:
            at = datetime(2026, 12, 16, 9) + timedelta(seconds=len(batches))
            batch = {
                "需求": "12",
                "环境": env,
                "时间": at.strftime("%Y-%m-%d %H:%M:%S"),
                "轮次": str(len(batches)),
                "明细": [row],
            }
            batches.append(batch)
        return restore(root, "12", [], scenes, batch)

    return record, root


def selection(ledger, root, mode, *, env="test", verified=None):
    view = {
        "scenarios": [
            {"scenario_id": sid, "historically_verified_status": (verified or {}).get(sid)} for sid in ("S1", "S2")
        ]
    }
    return _select_requirement_scenarios(view, {"测试档案": ledger}, env, mode, project_root=root)


def gate_for(ledger, root, monkeypatch, env="test"):
    monkeypatch.setattr(
        "tools.run_regression._verification_coverage_metrics",
        lambda **kwargs: ({"status": "MEASURED"}, {"rate": 1}, {"S1", "S2"}, {"S1", "S2"}, set()),
    )
    view = {"requirement_id": "12", "scenarios": [{"scenario_id": sid, "priority": "P0"} for sid in ("S1", "S2")]}
    return _cumulative_requirement_gate(view, {"测试档案": ledger}, env, root, "app-1")[0]


@pytest.mark.parametrize(
    ("case", "states"),
    [
        ("R01", ["数据不足"]),
        ("R02", ["阻断"]),
        ("R03", ["跳过"]),
        ("R04", ["待确认"]),
        ("R05", ["部分验证"]),
        ("R06", ["通过"]),
        ("R07", ["数据不足", "通过"]),
        ("R08", ["数据不足", "阻断", "跳过", "待确认", "部分验证"]),
    ],
)
def test_unlinked_failure_survives_later_results(history, monkeypatch, case, states):
    record, root = history
    ledger = record("失败")
    origin = ledger["未解决失败"][0]["原始失败"]
    for state in states:
        ledger = record(state)
        issue = ledger["未解决失败"][0]
        assert issue["原始失败"] == origin, case
        assert issue["最近执行结果"] == state
        assert ledger["累计"]["test"]["场景"]["S1"]["结果"] == state
        assert [s["scenario_id"] for s in selection(ledger, root, "failed")] == ["S1"]
        assert "S1" in ledger["累计"]["test"]["待核"]
        assert gate_for(ledger, root, monkeypatch)["can_deliver"] is False
    if states[-1] == "通过":
        assert [s["scenario_id"] for s in selection(ledger, root, "incomplete", verified={"S1": "通过"})] == ["S2"]


def test_R09_association_and_R11_formal_closure(history, monkeypatch):
    record, root = history
    ledger = record("失败")
    origin = ledger["未解决失败"][0]["原始失败"]
    ledger = record("通过", bug="SIM-1", associate=True)
    issue = ledger["未解决失败"][0]
    assert issue["缺陷"] == "SIM-1" and issue["原始失败"] == origin
    assert issue["最近执行结果"] == "通过" and issue["状态"] == "未关闭"
    assert not gate_for(ledger, root, monkeypatch)["can_deliver"]
    ledger = record("通过", bug="SIM-1", close=True)
    assert not ledger["未解决失败"]
    ledger = record("通过", sid="S2")
    ledger = record("通过")
    assert gate_for(ledger, root, monkeypatch)["can_deliver"]


def test_R10_linked_failure_survives_incomplete_and_pass(history, monkeypatch):
    record, root = history
    record("失败", bug="SIM-1")
    ledger = record("数据不足")
    assert selection(ledger, root, "failed")[0]["defect_id"] == "SIM-1"
    ledger = record("通过", bug="SIM-1")
    assert ledger["未解决失败"][0]["状态"] == "未关闭"
    assert not gate_for(ledger, root, monkeypatch)["can_deliver"]


def test_R12_new_failure_after_closure(history):
    record, _ = history
    record("失败", bug="SIM-1")
    record("通过", bug="SIM-1")
    record("通过", bug="SIM-1", close=True)
    with pytest.raises(ValueError, match="已关闭"):
        record("失败", bug="SIM-1")
    ledger = record("失败", bug="SIM-2")
    assert ledger["未关闭"] == 1
    assert ledger["未解决失败"][0]["原始失败"]["缺陷"] == "SIM-2"


def test_R13_uat_pass_does_not_resolve_test(history, monkeypatch):
    record, root = history
    record("失败")
    ledger = record("通过", env="uat")
    assert ledger["累计"]["uat"]["场景"]["S1"]["实际执行结果"] == "通过"
    assert ledger["未解决失败"][0]["环境"] == "test"
    assert not gate_for(ledger, root, monkeypatch, "uat")["can_deliver"]
    assert selection(ledger, root, "failed", env="uat") == []


def test_R14_closing_one_issue_does_not_close_another(history, monkeypatch):
    record, root = history
    record("失败", bug="SIM-1")
    record("失败", sid="S2", bug="SIM-2")
    record("通过", bug="SIM-1")
    ledger = record("通过", bug="SIM-1", close=True)
    assert [issue["缺陷"] for issue in ledger["未解决失败"]] == ["SIM-2"]
    assert not gate_for(ledger, root, monkeypatch)["can_deliver"]


def test_multiple_unlinked_failures_require_explicit_association(history):
    record, _ = history
    first = record("失败")
    target = first["未解决失败"][0]["原始失败"]["时间"]
    second = record("失败")
    assert len(second["未解决失败"]) == 2
    linked = record("通过", bug="SIM-1", associate=True, target=target)
    assert len(linked["未解决失败"]) == 2
    closed = record("通过", bug="SIM-1", close=True)
    assert len(closed["未解决失败"]) == 1
    assert closed["未解决失败"][0]["状态"] == "待关联"
    assert closed["未解决失败"][0]["原始失败"]["时间"] != target


def test_legacy_partial_with_failure_evidence_remains_pending(history, monkeypatch):
    record, root = history
    report = root.parent / ".runtime/reports/requirement_12_sample.json"
    report.write_text(json.dumps({"results": {"S1": {"status": "FAIL"}}}), encoding="utf-8")
    record("部分验证")
    ledger = record("通过")
    assert ledger["未解决失败"][0]["原始失败"]["结果"] == "部分验证"
    assert not gate_for(ledger, root, monkeypatch)["can_deliver"]


def test_R15_duplicate_batch_is_idempotent(history):
    record, _ = history
    first = record("失败")
    duplicate = record("失败", repeat=True)
    assert duplicate["归档批次"] == first["归档批次"] == 1
    assert duplicate["未解决失败"] == first["未解决失败"]


@pytest.mark.parametrize(
    ("execution", "archived"),
    [
        ("DATA_NOT_READY", "数据不足"),
        ("BLOCKED", "阻断"),
        ("SKIP", "跳过"),
        ("ERROR", "部分验证"),
        ("PARTIAL", "部分验证"),
    ],
)
def test_incomplete_execution_classification_keeps_failure(history, execution, archived):
    record, _ = history
    record("失败")
    state, next_step = _archive_scenario_state(execution, ["C1"], {}, False, False, None)
    assert state == archived and next_step
    ledger = record(state)
    assert ledger["未解决失败"][0]["原始失败"]["结果"] == "失败"


@pytest.mark.parametrize("state", ["失败", "通过"], ids=["R21", "R20"])
def test_closed_id_cannot_be_associated_with_a_new_failure(history, monkeypatch, state):
    record, root = history
    record("失败", bug="B1")
    record("通过", bug="B1", close=True)
    pending = record("失败")
    original = pending["未解决失败"][0]["原始失败"]
    with pytest.raises(ValueError, match="已关闭.*重新打开"):
        record(state, bug="B1", associate=True)
    ledger = record("通过", sid="S2")
    assert ledger["未关闭"] == 1
    assert ledger["未解决失败"][0]["原始失败"] == original
    assert ledger["缺陷"][0]["状态"] == "已关闭"
    assert selection(ledger, root, "failed")[0]["defect_registration_status"] == "UNLINKED"
    assert not gate_for(ledger, root, monkeypatch)["can_deliver"]


def test_R19_closed_id_rejected_for_new_failure_without_association(history):
    record, _ = history
    record("失败", bug="B1")
    record("通过", bug="B1", close=True)
    record("失败")
    with pytest.raises(ValueError, match="已关闭"):
        record("失败", bug="B1")
    ledger = record("通过", sid="S2")
    assert ledger["未关闭"] == 1 and ledger["未解决失败"][0]["状态"] == "待关联"


def test_R22_replaying_old_closure_cannot_close_new_failure(history, monkeypatch):
    record, root = history
    record("失败", bug="B1")
    record("通过", bug="B1", close=True)
    pending = record("失败")
    replay = record("通过", bug="B1", close=True, replay_index=1)
    assert replay["归档批次"] == pending["归档批次"]
    assert replay["未解决失败"] == pending["未解决失败"]
    assert not gate_for(replay, root, monkeypatch)["can_deliver"]


def test_R23_select_one_of_multiple_unlinked_failures(history, monkeypatch):
    record, root = history
    first = record("失败")
    target = first["未解决失败"][0]["原始失败"]["时间"]
    record("失败")
    linked = record("失败", bug="B1", associate=True, target=target)
    assert linked["未关闭"] == 2
    issue = next(x for x in linked["未解决失败"] if x.get("缺陷") == "B1")
    assert issue["原始失败"]["时间"] == target
    assert len(issue["失败记录"]) == 2
    record("通过", bug="B1")
    closed = record("通过", bug="B1", close=True)
    assert closed["未关闭"] == 1 and closed["未解决失败"][0]["状态"] == "待关联"
    assert not gate_for(closed, root, monkeypatch)["can_deliver"]


def test_association_cannot_cross_environment(history):
    record, _ = history
    record("失败")
    with pytest.raises(ValueError, match="同环境"):
        record("失败", env="uat", bug="B1", associate=True)
    ledger = record("通过", sid="S2")
    assert ledger["未关闭"] == 1 and ledger["未解决失败"][0]["环境"] == "test"
