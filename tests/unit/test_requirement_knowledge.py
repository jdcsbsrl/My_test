"""K01–K11 使用独立模拟档案，不访问 ERP 或正式知识库。"""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import timedelta
import hashlib
import json
from types import SimpleNamespace

import pytest

from tools import requirement_knowledge as knowledge
from tools import requirement_space as space
from tools.plan_to_html import dossier


@pytest.fixture
def root(tmp_path):
    root = tmp_path / "workspace"
    space.locate(root, "900001", "模拟需求", target=space.today())
    return root


@pytest.fixture
def candidate():
    return dict(
        candidate_id="K01",
        revision=1,
        kind="业务规则",
        claim="已审核时禁止修改示例字段",
        conditions=["已审核"],
        evidence=[dict(env="用户确认", scenario="S1", result="已确认", source="confirmation.md")],
        action="新增",
        risk="L2",
        status="待审核",
        comparison="已核对",
        reason="已核对相关条件，未发现覆盖",
        matches=[],
    )


def test_k01_resume_by_id(root, candidate):
    knowledge.record(root, "900001", candidate)
    resumed = dossier(root, "900001", personal=False)
    assert resumed["知识沉淀"]["候选"][0]["claim"] == candidate["claim"]
    assert resumed["知识沉淀"]["状态"] == "待审核"


def test_k02_interruption_retry_concurrency_and_revision(root, candidate):
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: knowledge.record(root, "900001", candidate), range(8)))
    assert sum(r["新增或更新"] for r in results) == 1
    revision = dict(candidate, revision=2, previous_revision=1, claim="审核后禁止修改示例字段")
    knowledge.record(root, "900001", revision)
    with pytest.raises(ValueError, match="版本"):
        knowledge.record(root, "900001", dict(candidate, claim="旧版本重试"))
    assert len(knowledge.read_events(root, "900001")) == 2
    with pytest.raises(ValueError):
        knowledge.record(root, "900001", [dict(candidate, candidate_id="K02"), dict(candidate, candidate_id="bad")])
    assert len(knowledge.read_events(root, "900001")) == 2


def test_k03_environment_and_affected_evidence_only(root, candidate, monkeypatch):
    archive = {
        "阶段记录": ["## test通过"],
        "测试档案": {
            "历史": [
                {
                    "时间": "2026-12-10",
                    "环境": "test",
                    "轮次": "1",
                    "构建版本": "a",
                    "明细": [{"场景": "S1", "结果": "通过"}],
                }
            ]
        },
    }
    monkeypatch.setattr(knowledge, "archive_for", lambda *a, **k: deepcopy(archive))
    knowledge.record(root, "900001", candidate)
    archive["测试档案"]["历史"].append(
        {"时间": "2026-12-11", "环境": "uat", "轮次": "1", "明细": [{"场景": "S2", "结果": "通过"}]}
    )
    state = knowledge.summarize(root, "900001", archive)
    assert state["状态"] == "待整理"
    assert state["候选"][0]["display_status"] == "待审核"
    archive["测试档案"]["历史"].append(
        {"时间": "2026-12-12", "环境": "uat", "轮次": "2", "明细": [{"场景": "S1", "结果": "通过"}]}
    )
    assert knowledge.summarize(root, "900001", archive)["状态"] == "待更新"
    archive["阶段记录"] += ["## 待复测", "## 已发布"]
    assert knowledge.summarize(root, "900001", archive)["状态"] == "待更新"
    assert len(knowledge.read_events(root, "900001")) == 1


def test_k04_legacy_duplicate_corruption_and_independent_scan(root, candidate):
    legacy = root / "20200101"
    legacy.mkdir()
    (legacy / "需求900002订单_测试计划.md").write_text("只有计划", encoding="utf8")
    space.locate(root, "900003", "损坏")
    path = knowledge.event_path(root, "900003")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{bad\n", encoding="utf8")
    space.locate(root, "900004", "重复")
    duplicate = root / "需求/2000/900004_重复"
    duplicate.mkdir(parents=True)
    result = knowledge.scan(root)
    rows = {r["需求"]: r for r in result["需求"]}
    assert rows["900002"]["状态"] == "未到整理阶段"
    assert rows["900003"]["状态"] == "待确认"
    assert any(e["需求"] == "900004" for e in result["异常"])
    assert path.read_text(encoding="utf8") == "{bad\n"
    assert rows["900001"]["迭代"] == str(space.period(space.today())[0])
    with pytest.raises(ValueError, match="固定"):
        knowledge.record(root, "900002", candidate)


def test_k05_comparison_preserves_conditions_sources_and_failure(root, candidate):
    class Retriever:
        def search_business_rules(self, word, **kwargs):
            return [dict(file_id="F1", file_title="示例", rule_id="R1", lifecycle_status="legacy")]

    match = knowledge.compare(candidate, Retriever(), ["审核"])
    assert match["匹配"][0]["lifecycle"] == "legacy"

    class Broken:
        def search_business_rules(self, *a, **k):
            raise OSError("offline")

    assert knowledge.compare(candidate, Broken(), ["审核"])["状态"] == "比对未完成"
    for rid in ("900001", "900002"):
        if rid != "900001":
            space.locate(root, rid, "另一需求")
        knowledge.record(root, rid, dict(candidate, matches=match["匹配"]))
    knowledge.record(root, "900001", dict(candidate, candidate_id="K02", conditions=["未审核"], matches=match["匹配"]))
    assert len(knowledge.review_list(root)["待审核"]) == 3
    assert len(knowledge.read_events(root, "900001")) == 2


def test_k06_no_new_and_applied_reopen(root, candidate, monkeypatch):
    archive = {"阶段记录": ["## test通过"], "测试档案": {}}
    monkeypatch.setattr(knowledge, "archive_for", lambda *a, **k: deepcopy(archive))
    stamp = knowledge.summarize(root, "900001", archive)["证据摘要"]
    assert knowledge.mark_no_new(root, "900001", "已核对全部规则", stamp)
    assert not knowledge.mark_no_new(root, "900001", "已核对全部规则", stamp)
    archive["阶段记录"].append("## 待复测")
    assert knowledge.summarize(root, "900001", archive)["状态"] == "待更新"
    knowledge.record(root, "900001", candidate)
    knowledge.review_candidate(root, "900001", "K01", 1, "通过")
    item = knowledge.summarize(root, "900001", archive)
    auth = knowledge.authorization_scope("900001", item, item["候选"][0])
    assert (
        knowledge.apply_authorized(
            root,
            "900001",
            "K01",
            1,
            auth,
            lambda *_: dict(rule_id="R1", version="1"),
            lambda *_: dict(verified=True, rule_id="R1", version="1", lifecycle=auth["lifecycle"]),
        )
        == "已沉淀"
    )
    archive["阶段记录"].append("## 已发布")
    assert knowledge.summarize(root, "900001", archive)["状态"] == "待更新"
    archive["阶段记录"].append("## 开发中")
    assert knowledge.summarize(root, "900001", archive)["状态"] == "待更新"
    assert any(e["event"] == "applied" for e in knowledge.read_events(root, "900001"))


@pytest.mark.parametrize(
    "value", ["<script>alert(1)</script>", "token=abc", "x@example.com", "SO123456", "123456789012"]
)
def test_k08_sensitive_text_rejected(root, candidate, value):
    with pytest.raises(ValueError):
        knowledge.record(root, "900001", dict(candidate, claim=value))
    assert not knowledge.event_path(root, "900001").exists()


@pytest.mark.parametrize(
    "source", ["../secret", "/etc/passwd", "C:/file", "data/private/a", "https://example.com", "logs/raw.log"]
)
def test_k08_unsafe_reference_rejected(root, candidate, source):
    candidate["evidence"][0]["source"] = source
    with pytest.raises(ValueError):
        knowledge.record(root, "900001", candidate)


def test_k08_tampered_record_is_not_displayed(root, candidate):
    knowledge.record(root, "900001", candidate)
    path = knowledge.event_path(root, "900001")
    event = json.loads(path.read_text(encoding="utf8"))
    event["claim"] = "<script>unsafe</script>"
    path.write_text(json.dumps(event, ensure_ascii=False) + "\n", encoding="utf8")
    state = knowledge.summarize(root, "900001")
    assert state["状态"] == "待确认" and not state["候选"]
    assert "第 1 行" in state["问题"]


def test_k09_preview_delivery_and_cursor(root):
    for rid in ("900002", "900003"):
        folder = space.locate(root, rid, "历史", target=space.today() - timedelta(days=14))
        space.append_event(space.records(folder) / "stages.jsonl", dict(时间="2026-12-01", 内容="## 已发布"))
    first = knowledge.scan(root, limit=1)
    second = knowledge.scan(root, limit=1, cursor=first["下一游标"])
    assert first["需求"][0]["需求"] != second["需求"][0]["需求"]
    rows = knowledge.scan(root)["需求"]
    preview = knowledge.reminder(root, rows)
    assert len(preview) == 2
    assert knowledge.acknowledge(root, preview, False) == 0
    assert len(knowledge.reminder(root, rows)) == 2
    assert knowledge.acknowledge(root, preview, True) == 2
    assert not knowledge.reminder(root, knowledge.scan(root)["需求"])
    with pytest.raises(ValueError, match="游标"):
        knowledge.scan(root, cursor="invalid")


def test_k10_authorization_and_no_repeat_after_failed_verification(root, candidate):
    knowledge.record(root, "900001", candidate)
    knowledge.review_candidate(root, "900001", "K01", 1, "通过")
    state = knowledge.summarize(root, "900001")
    scope = knowledge.authorization_scope("900001", state, state["候选"][0])
    calls = []

    def writer(*args):
        calls.append(args)
        return dict(rule_id="R1", version="1")

    with pytest.raises(ValueError, match="授权"):
        knowledge.apply_authorized(root, "900001", "K01", 1, dict(scope, revision=2), writer, lambda *_: {})
    assert knowledge.apply_authorized(root, "900001", "K01", 1, scope, writer, lambda *_: {}) == "待核验"
    assert (
        knowledge.apply_authorized(
            root,
            "900001",
            "K01",
            1,
            scope,
            writer,
            lambda *_: dict(verified=True, rule_id="R1", version="1", lifecycle=scope["lifecycle"]),
        )
        == "已沉淀"
    )
    assert len(calls) == 1


def test_k10_maintenance_adapter_uses_scoped_staging_and_fake_commands(root):
    runtime = root.parent / ".runtime/reports"
    runtime.mkdir(parents=True)
    source = runtime / "prepared.json"
    rule = dict(rule_id="R1", version="1", status="active", content="示例规则", keywords=["示例"])
    source.write_text(json.dumps({"business_rules": [rule]}, ensure_ascii=False), encoding="utf8")
    checksum = hashlib.sha256(source.read_bytes()).hexdigest()
    scope = dict(
        requirement_id="900001",
        candidate_id="K01",
        revision=1,
        action="新增",
        target="",
        evidence_digest="a" * 64,
        lifecycle=dict(from_=None, to="active", supersedes=[]),
    )
    scope["lifecycle"]["from"] = scope["lifecycle"].pop("from_")
    commands = []

    class Retriever:
        def list_available_files(self):
            return []

        def search_business_rules(self, *args, **kwargs):
            return [dict(rule, file_title="示例文件", lifecycle_status="active")]

    def run(command, **kwargs):
        commands.append(command)
        return SimpleNamespace(returncode=0)

    adapter = knowledge.MaintenanceAdapter(root, scope, source, checksum, "示例文件", Retriever, runner=run)
    with pytest.raises(ValueError, match="授权"):
        adapter(dict(scope, revision=2), {"claim": "示例规则"})
    assert not commands
    receipt = adapter(scope, {"claim": "示例规则", "action": "新增"})
    assert [c[2] for c in commands] == ["lint", "migrate"]
    assert adapter.verify(scope, receipt)["verified"]
    assert [c[2] for c in commands] == ["lint", "migrate", "scan", "validate"]
    source.write_text("changed", encoding="utf8")
    with pytest.raises(ValueError, match="变化"):
        adapter.verify(scope, receipt)


def test_k10_update_rejects_unrelated_rule_changes(root):
    runtime = root.parent / ".runtime/reports"
    runtime.mkdir(parents=True)
    original = {
        "business_rules": [
            dict(rule_id="R1", version="1", content="旧规则", keywords=["示例"], status="active"),
            dict(rule_id="R2", version="1", content="其他规则", keywords=["其他"], status="active"),
        ]
    }
    changed = deepcopy(original)
    changed["business_rules"][0].update(version="2", content="新规则")
    changed["business_rules"][1]["content"] = "未经授权的修改"
    source = runtime / "prepared.json"
    source.write_text(json.dumps(changed, ensure_ascii=False), encoding="utf8")
    scope = dict(action="更新", target="R1", lifecycle={"from": "active", "to": "active", "supersedes": []})

    class Retriever:
        def list_available_files(self):
            return ["示例文件"]

        def load_aggregated_data(self, title):
            return original

    adapter = knowledge.MaintenanceAdapter(
        root,
        scope,
        source,
        hashlib.sha256(source.read_bytes()).hexdigest(),
        "示例文件",
        Retriever,
        runner=lambda *a, **k: pytest.fail("不得执行"),
    )
    with pytest.raises(ValueError, match="范围外"):
        adapter(scope, dict(action="更新", claim="新规则", matches=[dict(rule_id="R1", file="示例文件", version="1")]))


def test_k11_knowledge_failure_does_not_change_archive(root, monkeypatch):
    monkeypatch.setattr(knowledge, "summarize", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("offline")))
    result = dossier(root, "900001", "test通过", "模拟确认", personal=False)
    assert result["阶段记录"][-1].startswith("## test通过")
    assert result["知识沉淀"]["状态"] == "待确认"
    assert dossier(root, "900001", personal=False)["阶段记录"][-1].startswith("## test通过")


def test_k03_k11_real_dossier_test_uat_and_archive_isolation(root, monkeypatch):
    from test_plan_to_html import SAMPLE_PLAN

    folder = space.locate(root, "900001")
    (folder / "测试计划.md").write_text(SAMPLE_PLAN, encoding="utf8")
    reports = root.parent / ".runtime/reports"
    reports.mkdir(parents=True)
    (reports / "requirement_900001_sample.json").write_text("{}", encoding="utf8")

    def batch(env, day):
        return dict(
            需求="900001",
            环境=env,
            时间=f"2026-12-{day} 09:00:00",
            轮次="模拟",
            构建版本="build-a",
            明细=[
                dict(场景="S1", 方式="自动化", 摘要="模拟通过", 结果="通过", 依据=["requirement_900001_sample.json"])
            ],
        )

    test = dossier(root, "900001", batch=batch("test", 10), personal=False)
    assert test["测试档案"]["累计"]["test"]["通过"] == 1
    assert test["测试档案"]["知识沉淀"]["状态"] == "待整理"
    assert test["知识沉淀"]["状态"] == "待整理"
    assert test["知识沉淀"]["草稿线索"][0]["环境"] == "test"
    knowledge.record(
        root,
        "900001",
        dict(
            candidate_id="K01",
            revision=1,
            kind="业务规则",
            claim="示例入口显示",
            conditions=[],
            evidence=[dict(env="test", scenario="S1", result="通过", source="execution.jsonl")],
            action="新增",
            risk="L2",
        ),
    )
    monkeypatch.setattr(knowledge, "summarize", lambda *a, **k: (_ for _ in ()).throw(RuntimeError()))
    uat = dossier(root, "900001", batch=batch("uat", 11), personal=False)
    assert uat["测试档案"]["累计"]["uat"]["通过"] == 1
    assert uat["测试档案"]["归档批次"] == 2
    assert uat["知识沉淀"]["状态"] == "待确认"
    assert uat["测试档案"]["发布建议"] == dossier(root, "900001", personal=False)["测试档案"]["发布建议"]


def test_review_requires_matching_archived_execution(root, candidate):
    candidate["evidence"] = [dict(env="test", scenario="S1", result="通过", source="execution.jsonl")]
    knowledge.record(root, "900001", candidate)
    with pytest.raises(ValueError, match="归档证据"):
        knowledge.review_candidate(root, "900001", "K01", 1, "通过")


def test_cli_exit_codes_and_input_scope(root, capsys):
    assert knowledge.main(["scan", "--all", "--json"], root=root) == 0
    assert json.loads(capsys.readouterr().out)["待处理"] == 0
    assert knowledge.main(["show", "--id", "../1", "--json"], root=root) == 2
    assert knowledge.main(["record", "--id", "900001", "--input", "../outside.json"], root=root) == 2
    path = knowledge.event_path(root, "900001")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{bad\n", encoding="utf8")
    assert knowledge.main(["show", "--id", "900001", "--json"], root=root) == 1
