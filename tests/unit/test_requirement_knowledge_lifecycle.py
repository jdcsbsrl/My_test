"""CR-KB-01–03 的离线边界回归。"""

import hashlib
import json

import pytest

from tools import requirement_knowledge as k, requirement_space as space


@pytest.fixture
def root(tmp_path):
    root = tmp_path / "workspace"
    space.locate(root, "900001", "模拟需求")
    return root


@pytest.fixture
def candidate():
    return dict(
        candidate_id="K01",
        revision=1,
        kind="业务规则",
        claim="审核后禁止修改示例字段",
        conditions=["已审核"],
        evidence=[dict(env="用户确认", result="已确认", source="confirmation.md")],
        action="更新",
        risk="L3",
        status="待审核",
        comparison="已核对",
        reason="核对条件",
        matches=[dict(file="示例文件", rule_id="R1", version="1", lifecycle="active")],
    )


@pytest.mark.parametrize(
    "value", ["密码为DEMO_ONLY", "手机号13800000000已确认", "客户订单SO123456已确认", "用户令牌为DEMO_ONLY"]
)
def test_cr_kb_02_rejects_sensitive_text_before_persisting(root, candidate, value):
    with pytest.raises(ValueError):
        k.record(root, "900001", dict(candidate, claim=value))
    assert not k.event_path(root, "900001").exists()


@pytest.mark.parametrize(
    "value",
    [
        "密码错误时提示重新输入",
        "手机号字段必填",
        "客户订单支持批量查询",
        "用户令牌过期时要求重新登录",
        "订单状态为已审核时禁止修改",
    ],
)
def test_cr_kb_02_allows_business_descriptions(value):
    assert k.safe_text(value) == value


def test_cr_kb_03_pending_list_contains_review_context(root, candidate, capsys):
    k.record(root, "900001", dict(candidate, effective="下一版本生效"))
    row = k.review_list(root)["待审核"][0]
    assert row["正文"] == candidate["claim"]
    assert row["类型"] == candidate["kind"]
    assert row["适用条件"] == candidate["conditions"]
    assert row["审核理由"] == candidate["reason"]
    assert row["生效范围"] == "下一版本生效"
    assert row["修订"] == 1
    assert k.main(["review", "--pending", "--json"], root=root) == 0
    displayed = json.loads(capsys.readouterr().out)["待审核"][0]
    assert displayed["正文"] == candidate["claim"]
    assert displayed["生命周期"] == {"from": "active", "to": "active", "supersedes": []}


@pytest.mark.parametrize(
    ("action", "transition"),
    [
        ("新增", {"from": "active", "to": "active", "supersedes": []}),
        ("新增", {"from": None, "to": "deprecated", "supersedes": []}),
        ("新增", {"from": None, "to": "draft", "supersedes": []}),
        ("更新", {"from": "active", "to": "deprecated", "supersedes": []}),
        ("更新", {"from": "deprecated", "to": "active", "supersedes": []}),
        ("更新", {"from": "active", "to": "superseded", "supersedes": ["R2"]}),
        ("停用", {"from": "active", "to": "active", "supersedes": []}),
        ("停用", {"from": "active", "to": "superseded", "supersedes": []}),
        ("停用", {"from": "active", "to": "superseded", "supersedes": ["R2"]}),
    ],
)
def test_cr_kb_01_rejects_unauthorized_transitions(root, candidate, action, transition):
    with pytest.raises(ValueError):
        k.record(root, "900001", dict(candidate, action=action, lifecycle=transition))
    assert not k.event_path(root, "900001").exists()


@pytest.mark.parametrize(
    ("action", "transition"),
    [
        ("新增", {"from": None, "to": "active", "supersedes": []}),
        ("更新", {"from": "active", "to": "active", "supersedes": []}),
        ("更新", {"from": "deprecated", "to": "deprecated", "supersedes": []}),
        ("停用", {"from": "active", "to": "deprecated", "supersedes": []}),
    ],
)
def test_cr_kb_01_lifecycle_is_bound_to_review_and_authorization(root, candidate, action, transition):
    item = dict(candidate, action=action, lifecycle=transition)
    if action != "新增":
        item["matches"] = [dict(candidate["matches"][0], lifecycle=transition["from"])]
    k.record(root, "900001", item)
    k.review_candidate(root, "900001", "K01", 1, "通过", target="" if action == "新增" else "R1")
    state = k.summarize(root, "900001")
    scope = k.authorization_scope("900001", state, state["候选"][0])
    assert scope["lifecycle"] == transition
    with pytest.raises(ValueError, match="授权"):
        k.apply_authorized(
            root,
            "900001",
            "K01",
            1,
            dict(scope, lifecycle={"from": None, "to": "deprecated", "supersedes": []}),
            lambda *_: pytest.fail("不得写入"),
            lambda *_: {},
        )


@pytest.mark.parametrize("field", ["claim", "conditions", "reason", "effective", "evidence", "matches"])
def test_cr_kb_02_rejects_sensitive_values_in_all_candidate_fields(root, candidate, field):
    secret = "客户订单SO123456已确认"
    item = dict(candidate)
    if field == "conditions":
        item[field] = [secret]
    elif field == "evidence":
        item[field] = [dict(env="用户确认", result="已确认", source="confirmation.md", scenario=secret)]
    elif field == "matches":
        item[field] = [dict(file="示例文件", rule_id="R1", version="1", basis=secret)]
    else:
        item[field] = secret
    with pytest.raises(ValueError):
        k.record(root, "900001", item)
    assert not k.event_path(root, "900001").exists()


def test_cr_kb_02_rejects_sensitive_legacy_record_on_read(root, candidate, capsys):
    k.record(root, "900001", candidate)
    path = k.event_path(root, "900001")
    event = json.loads(path.read_text(encoding="utf-8"))
    event["claim"] = "密码为DEMO_ONLY"
    event["content_digest"] = k.content_digest(event)
    path.write_text(json.dumps(k.seal(event), ensure_ascii=False) + "\n", encoding="utf-8")
    state = k.summarize(root, "900001")
    assert state["状态"] == "待确认" and not state["候选"]
    assert "DEMO_ONLY" not in json.dumps(state, ensure_ascii=False)
    k.main(["review", "--pending", "--json"], root=root)
    assert "DEMO_ONLY" not in capsys.readouterr().out


def test_cr_kb_01_verification_requires_authorized_lifecycle(root, candidate):
    k.record(root, "900001", candidate)
    k.review_candidate(root, "900001", "K01", 1, "通过", target="R1")
    state = k.summarize(root, "900001")
    scope = k.authorization_scope("900001", state, state["候选"][0])
    writes = []

    def write(*args):
        writes.append(args)
        return dict(rule_id="R1", version="2")

    def verify(*_):
        return dict(
            verified=True, rule_id="R1", version="2", lifecycle={"from": "active", "to": "deprecated", "supersedes": []}
        )

    assert k.apply_authorized(root, "900001", "K01", 1, scope, write, verify) == "待核验"
    assert (
        k.apply_authorized(
            root,
            "900001",
            "K01",
            1,
            scope,
            write,
            lambda *_: dict(verified=True, rule_id="R1", version="2", lifecycle=scope["lifecycle"]),
        )
        == "已沉淀"
    )
    assert len(writes) == 1


@pytest.mark.parametrize(
    ("action", "staged_status", "links"),
    [
        ("新增", "deprecated", []),
        ("更新", "deprecated", []),
        ("更新", "active", ["R2"]),
        ("停用", "active", []),
        ("停用", "superseded", ["R2"]),
    ],
)
def test_cr_kb_01_staged_lifecycle_must_match_before_any_command(root, candidate, action, staged_status, links):
    item = dict(candidate, action=action)
    if action == "停用":
        item["lifecycle"] = {"from": "active", "to": "deprecated", "supersedes": []}
    lifecycle = k.lifecycle_scope(item)
    scope = dict(action=action, target="" if action == "新增" else "R1", lifecycle=lifecycle)
    original = {
        "title": "示例文件",
        "business_rules": [
            {
                "rule_id": "R1",
                "version": "1",
                "status": "active",
                "content": "旧规则",
                "conditions": ["已审核"],
                "keywords": ["示例"],
            }
        ],
    }
    staged = json.loads(json.dumps(original))
    staged["business_rules"][0].update(
        version="1" if action == "新增" else "2", content=item["claim"], status=staged_status, supersedes=links
    )
    source = root.parent / ".runtime/reports/staged.json"
    source.parent.mkdir(parents=True)
    source.write_text(json.dumps(staged, ensure_ascii=False), encoding="utf-8")
    calls = []

    class Retriever:
        def list_available_files(self):
            return [] if action == "新增" else ["示例文件"]

        def load_aggregated_data(self, title):
            return original

    adapter = k.MaintenanceAdapter(
        root,
        scope,
        source,
        hashlib.sha256(source.read_bytes()).hexdigest(),
        "示例文件",
        Retriever,
        runner=lambda *a, **kw: calls.append(a),
    )
    with pytest.raises(ValueError, match="生命周期"):
        adapter.prepare(scope, item)
    assert not calls
