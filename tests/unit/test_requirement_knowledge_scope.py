"""审核条件必须与维护暂存及检索结果一致。"""

import hashlib
import json
from types import SimpleNamespace

import pytest

from tools.requirement_knowledge import MaintenanceAdapter


@pytest.fixture
def maintenance(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    runtime = tmp_path / ".runtime/reports"
    runtime.mkdir(parents=True)
    source = runtime / "prepared.json"
    original = {
        "title": "示例文件",
        "business_rules": [
            {
                "rule_id": "R1",
                "version": "1",
                "status": "active",
                "content": "禁止修改示例字段",
                "conditions": ["已审核"],
                "keywords": ["示例"],
            },
            {"rule_id": "R2", "version": "1", "status": "active", "content": "其他示例规则", "keywords": ["其他"]},
        ],
    }

    def build(action, conditions, returned_conditions=None):
        document = json.loads(json.dumps(original))
        if action == "新增":
            document["business_rules"] = [document["business_rules"][0]]
        rule = document["business_rules"][0]
        rule["version"] = "2" if action == "更新" else "1"
        if conditions is None:
            rule.pop("conditions")
        else:
            rule["conditions"] = conditions
        source.write_text(json.dumps(document, ensure_ascii=False), encoding="utf8")
        scope = {
            "action": action,
            "target": "R1" if action == "更新" else "",
            "lifecycle": {"from": "active" if action == "更新" else None, "to": "active", "supersedes": []},
        }
        candidate = {
            "action": action,
            "claim": "禁止修改示例字段",
            "conditions": ["已审核"],
            "matches": [{"file": "示例文件", "rule_id": "R1", "version": "1", "lifecycle": "active"}],
        }
        calls = []

        class Retriever:
            def list_available_files(self):
                return ["示例文件"] if action == "更新" else []

            def load_aggregated_data(self, title):
                return original

            def search_business_rules(self, *args, **kwargs):
                hit = dict(rule, file_title="示例文件", lifecycle_status="active")
                if returned_conditions is None:
                    hit.pop("conditions", None)
                else:
                    hit["conditions"] = returned_conditions
                return [hit]

        def runner(command, **kwargs):
            calls.append(command[2])
            return SimpleNamespace(returncode=0)

        adapter = MaintenanceAdapter(
            root, scope, source, hashlib.sha256(source.read_bytes()).hexdigest(), "示例文件", Retriever, runner=runner
        )
        return adapter, scope, candidate, calls

    return build


@pytest.mark.parametrize("action", ["新增", "更新"])
@pytest.mark.parametrize("conditions", [None, [], ["未审核"], "已审核"])
def test_staged_rule_must_match_reviewed_conditions(maintenance, action, conditions):
    adapter, scope, candidate, calls = maintenance(action, conditions)
    with pytest.raises(ValueError, match="条件"):
        adapter.prepare(scope, candidate)
    assert calls == []


@pytest.mark.parametrize("action", ["新增", "更新"])
def test_matching_conditions_allow_preparation_and_verification(maintenance, action):
    adapter, scope, candidate, calls = maintenance(action, ["已审核"], ["已审核"])
    prepared = adapter.prepare(scope, candidate)
    receipt = adapter.write_prepared(prepared)
    assert adapter.verify(scope, receipt)["verified"] is True
    assert calls == ["lint", "migrate", "scan", "validate"]


@pytest.mark.parametrize("returned_conditions", [None, [], ["未审核"]])
def test_retrieval_with_different_conditions_remains_unverified(maintenance, returned_conditions):
    adapter, scope, candidate, _ = maintenance("新增", ["已审核"], returned_conditions)
    prepared = adapter.prepare(scope, candidate)
    receipt = adapter.write_prepared(prepared)
    assert not adapter.verify(scope, receipt).get("verified")
