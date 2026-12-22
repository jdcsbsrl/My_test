"""第二轮 R1–R8 回归，全部使用隔离模拟档案。"""

import json
from copy import deepcopy
from datetime import date

import pytest

from tools import requirement_knowledge as k
from tools import requirement_space as space
from tools import test_portfolio as portfolio


@pytest.fixture
def root(tmp_path):
    root = tmp_path / "workspace"
    space.locate(root, "900001", "模拟需求", target=date(2026, 12, 17))
    return root


@pytest.fixture
def candidate():
    return dict(
        candidate_id="K01",
        revision=1,
        kind="业务规则",
        claim="审核后禁止修改示例字段",
        conditions=["已审核"],
        evidence=[dict(env="用户确认", scenario="S1", result="已确认", source="confirmation.md")],
        action="新增",
        risk="L2",
        status="待审核",
        comparison="已核对",
        reason="已核对条件",
        matches=[],
    )


def scope_for(root):
    state = k.summarize(root, "900001")
    return k.authorization_scope("900001", state, state["候选"][0])


def approved(root, candidate):
    k.record(root, "900001", candidate)
    k.review_candidate(root, "900001", "K01", 1, "通过")
    return scope_for(root)


def test_r1_tampered_review_cannot_write(root, candidate):
    scope = approved(root, candidate)
    path = k.event_path(root, "900001")
    events = [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]
    events[-1]["claim"] = "未经审核的规则"
    path.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in events) + "\n", encoding="utf8")
    calls = []
    with pytest.raises(ValueError):
        k.apply_authorized(root, "900001", "K01", 1, scope, lambda *args: calls.append(args), lambda *_: {})
    assert not calls


def test_r1_resealed_content_still_requires_matching_authorization(root, candidate):
    scope = approved(root, candidate)
    path = k.event_path(root, "900001")
    events = [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]
    event = events[-1]
    event["claim"] = "未经审核的规则"
    event["content_digest"] = k.content_digest(event)
    event["review_digest"] = k.review_digest("900001", event)
    events[-1] = k.seal(event)
    path.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in events) + "\n", encoding="utf8")
    calls = []
    with pytest.raises(ValueError, match="授权"):
        k.apply_authorized(root, "900001", "K01", 1, scope, lambda *a: calls.append(a), lambda *_: {})
    assert not calls


def test_r2_preflight_failure_never_becomes_applied(root, candidate):
    scope = approved(root, candidate)
    calls, checks = [], []

    class Writer:
        def prepare(self, *args):
            raise ValueError("前置版本检查失败")

        def __call__(self, *args):
            calls.append(args)
            raise ValueError("不得进入写入")

    def verify(*args):
        checks.append(args)
        return dict(verified=True, rule_id="R1", version="1", scope=scope)

    assert k.apply_authorized(root, "900001", "K01", 1, scope, Writer(), verify) != "已沉淀"
    assert k.apply_authorized(root, "900001", "K01", 1, scope, Writer(), verify) != "已沉淀"
    assert not calls and not checks


def test_r2_unknown_write_is_never_repeated_or_verified(root, candidate):
    scope = approved(root, candidate)
    calls, checks = [], []

    def writer(*args):
        calls.append(args)
        raise RuntimeError("维护结果未知")

    def verify(*args):
        checks.append(args)
        return dict(verified=True, rule_id="R1", version="1")

    assert k.apply_authorized(root, "900001", "K01", 1, scope, writer, verify) == "结果未知"
    assert k.apply_authorized(root, "900001", "K01", 1, scope, writer, verify) == "结果未知"
    assert len(calls) == 1 and not checks


def test_r2_unknown_write_cannot_be_bypassed_by_revision(root, candidate):
    scope = approved(root, candidate)

    def writer(*args):
        raise RuntimeError("维护结果未知")

    assert k.apply_authorized(root, "900001", "K01", 1, scope, writer, lambda *_: {}) == "结果未知"
    with pytest.raises(ValueError):
        k.record(root, "900001", dict(candidate, revision=2, previous_revision=1))


def test_r2_unexpected_preflight_error_is_recorded_without_writing(root, candidate):
    scope = approved(root, candidate)

    class Writer:
        def prepare(self, *args):
            raise KeyError("模拟版本缺失")

        def __call__(self, *args):
            pytest.fail("前置检查失败不得写入")

    assert k.apply_authorized(root, "900001", "K01", 1, scope, Writer(), lambda *_: {}) == "写入前失败"
    assert k.summarize(root, "900001")["候选"][0]["display_status"] == "写入前失败"


def test_r2_interrupted_write_has_distinct_started_state(root, candidate):
    scope = approved(root, candidate)
    calls = []

    def writer(*args):
        calls.append(args)
        raise KeyboardInterrupt()

    with pytest.raises(KeyboardInterrupt):
        k.apply_authorized(root, "900001", "K01", 1, scope, writer, lambda *_: {})
    assert k.summarize(root, "900001")["候选"][0]["display_status"] == "已发起写入"
    assert k.apply_authorized(root, "900001", "K01", 1, scope, writer, lambda *_: {}) == "结果未知"
    assert len(calls) == 1


def test_r2_existing_coverage_is_distinct_from_a_write(root, candidate):
    covered = dict(
        candidate, action="已覆盖", matches=[dict(file="示例文件", rule_id="R1", version="1", lifecycle="active")]
    )
    k.record(root, "900001", covered)
    k.review_candidate(root, "900001", "K01", 1, "已覆盖", target="R1")
    state = k.summarize(root, "900001")
    assert state["候选"][0]["display_status"] == "已有知识覆盖"
    assert not any(e["event"] == "write_started" for e in k.read_events(root, "900001"))


def test_r3_new_scene_remains_pending_without_invalidating_old_candidate(root, candidate, monkeypatch):
    archive = {
        "阶段记录": [],
        "测试档案": {
            "历史": [{"环境": "test", "轮次": "1", "时间": "2026-12-10", "明细": [{"场景": "S1", "结果": "通过"}]}]
        },
    }
    monkeypatch.setattr(k, "archive_for", lambda *a, **kw: deepcopy(archive))
    scope = approved(root, candidate)
    assert (
        k.apply_authorized(
            root,
            "900001",
            "K01",
            1,
            scope,
            lambda *_: dict(rule_id="R1", version="1"),
            lambda *_: dict(verified=True, rule_id="R1", version="1", lifecycle=scope["lifecycle"]),
        )
        == "已沉淀"
    )
    state = k.summarize(root, "900001", archive)
    k.mark_no_new(root, "900001", "已核对全部证据", state["证据摘要"])
    archive["测试档案"]["历史"].append(
        {"环境": "uat", "轮次": "2", "时间": "2026-12-12", "明细": [{"场景": "S2", "结果": "通过"}]}
    )
    state = k.summarize(root, "900001", archive)
    assert state["候选"][0]["display_status"] == "已沉淀"
    assert state["状态"] == "待整理"
    assert k.scan(root)["待处理"] == 1


def test_r3_new_scene_is_actionable_while_another_candidate_waits(root, candidate, monkeypatch):
    archive = {
        "阶段记录": [],
        "测试档案": {
            "历史": [{"环境": "test", "轮次": "1", "时间": "2026-12-10", "明细": [{"场景": "S1", "结果": "通过"}]}]
        },
    }
    monkeypatch.setattr(k, "archive_for", lambda *a, **kw: deepcopy(archive))
    k.record(root, "900001", candidate)
    archive["测试档案"]["历史"][0]["明细"].append({"场景": "S2", "结果": "通过"})
    state = k.summarize(root, "900001", archive)
    assert state["候选"][0]["display_status"] == "待审核"
    assert {"审核候选", "整理证据"} <= set(state["待办动作"])


def test_r3_new_planned_scene_needs_review_before_execution(root, candidate, monkeypatch):
    from tools import plan_to_html

    plan = root / "plan.md"
    plan.write_text("模拟计划", encoding="utf8")
    scenes = [{"id": "S1", "signature": "a"}]
    monkeypatch.setattr(plan_to_html, "parse_plan", lambda _: {"scenes": scenes})
    archive = {"最新计划": str(plan), "阶段记录": [], "测试档案": {}}
    monkeypatch.setattr(k, "archive_for", lambda *a, **kw: deepcopy(archive))
    k.record(root, "900001", candidate)
    scenes.append({"id": "S2", "signature": "b"})
    state = k.summarize(root, "900001", archive)
    assert state["候选"][0]["display_status"] == "待审核"
    assert "整理证据" in state["待办动作"]


@pytest.mark.parametrize(
    "secret",
    [
        "Cookie: sid=fictional123",
        "Set-Cookie: sid=fictional123",
        "密码：模拟口令",
        "登录密码=模拟口令",
        "Authorization: Bearer fictional123",
        "Bearer fictional123",
        "会话令牌：fictional123",
    ],
)
def test_r4_sensitive_values_never_persist(root, candidate, secret):
    with pytest.raises(ValueError):
        k.record(root, "900001", dict(candidate, claim=secret))
    assert not k.event_path(root, "900001").exists()


def test_r5_approved_state_consistent(root, candidate):
    approved(root, candidate)
    assert k.summarize(root, "900001")["状态"] == "已审核待入库"
    assert k.review_list(root)["待审核"] == []
    assert not k.review_candidate(root, "900001", "K01", 1, "通过")


def test_r6_reminders_track_actions_and_problem_types(root, candidate):
    k.record(root, "900001", candidate)
    before = k.scan(root)["需求"][0]
    k.acknowledge(root, [before], True)
    k.review_candidate(root, "900001", "K01", 1, "通过")
    after = k.scan(root)["需求"][0]
    assert before["指纹"] != after["指纹"]
    assert after["待办动作"] == ["授权入库"]
    assert k.reminder(root, [after]) == [after]


def test_r7_compare_can_be_saved_and_resumed(root, candidate, monkeypatch, capsys):
    from modules.trae_test.utils import knowledge_retriever

    class Retriever:
        def __init__(self, **kwargs):
            pass

        def search_business_rules(self, *args, **kwargs):
            return [dict(file_id="F1", file_title="示例", rule_id="R1", lifecycle_status="active")]

    monkeypatch.setattr(knowledge_retriever, "KnowledgeRetriever", Retriever)
    k.record(root, "900001", candidate)
    assert k.main(["compare", "--id", "900001", "--candidate", "K01", "--keyword", "审核", "--save"], root=root) == 0
    capsys.readouterr()
    state = k.summarize(root, "900001")
    assert state["比对记录"][0]["匹配"][0]["rule_id"] == "R1"


def test_r7_saved_comparison_becomes_stale_when_evidence_changes(root, candidate, monkeypatch):
    archive = {
        "阶段记录": [],
        "测试档案": {"历史": [{"环境": "test", "轮次": "1", "明细": [{"场景": "S1", "结果": "通过"}]}]},
    }
    monkeypatch.setattr(k, "archive_for", lambda *a, **kw: deepcopy(archive))
    k.record(root, "900001", candidate)
    item = k.summarize(root, "900001")["候选"][0]
    k.save_comparison(root, "900001", item, {"状态": "待人工核对", "匹配": [], "建议": "核实覆盖"}, ["示例"])
    archive["测试档案"]["历史"].append({"环境": "uat", "轮次": "2", "明细": [{"场景": "S1", "结果": "失败"}]})
    assert k.summarize(root, "900001")["比对记录"][0]["stale"]


def test_r8_report_filters_by_iteration(tmp_path, monkeypatch, capsys):
    key = str(space.iteration("2026-12-17"))

    def row(rid, origin, target):
        return dict(
            id=rid,
            title="模拟",
            stage="已发布",
            target=target,
            origin=origin,
            carry=False,
            iteration=key,
            unassigned=not origin,
            warning="",
            periods=[origin],
            review=False,
            firstRelease="",
            releases=[],
            knowledge={"状态": "待整理"},
        )

    rows = [
        row("1", key, key),
        row("2", "2026-12-02", "2026-12-02"),
        row("3", "2026-12-30", "2026-12-30"),
        row("4", "", ""),
    ]
    monkeypatch.setattr(portfolio, "portfolio", lambda *a, **kw: rows)
    monkeypatch.setattr(portfolio, "ROOT", tmp_path)
    monkeypatch.setattr("sys.argv", ["test_portfolio.py", "--report", "2026-12-17"])
    portfolio.main()
    result = json.loads(capsys.readouterr().out)
    assert [r["编号"] for r in result["知识待办"]] == ["1"]
    assert [r["编号"] for r in result["往期知识积压"]] == ["2"]
    assert [r["编号"] for r in result["未来知识排期"]] == ["3"]
    assert [r["编号"] for r in result["知识归属待核实"]] == ["4"]
