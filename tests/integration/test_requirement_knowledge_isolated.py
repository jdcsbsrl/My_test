"""R9 使用真实维护命令，所有知识路径强制指向临时目录。"""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from tools import requirement_knowledge as k
from tools import requirement_space as space

PROJECT = Path(__file__).resolve().parents[2]
BOOTSTRAP = r"""
import os, sys, runpy
from pathlib import Path
project = Path(sys.argv[1]).resolve()
sandbox = Path(sys.argv[2]).resolve()
official = os.path.normcase(os.path.abspath(project / "assets" / "knowledge_base"))
assert sandbox != project and not sandbox.is_relative_to(project / "assets")
def guard(event, args):
    if event == "socket.connect":
        raise RuntimeError("network disabled")
    if event in ("open", "os.listdir", "os.scandir", "os.mkdir", "os.remove", "os.rename"):
        for value in args[:2] if event == "os.rename" else args[:1]:
            if isinstance(value, (str, bytes, os.PathLike)):
                p = os.path.normcase(os.path.abspath(os.fsdecode(value)))
                if p == official or p.startswith(official + os.sep):
                    raise RuntimeError("official knowledge access blocked")
sys.addaudithook(guard)
sys.path.insert(0, str(project))
from modules.trae_test.utils.path_utils import PathManager
PathManager._kb_base_dir = str(sandbox / "assets" / "knowledge_base")
from modules.trae_test.utils import kb_monitor
kb_monitor.find_project_root = lambda _: str(sandbox)
if sys.argv[3] == "seed":
    PathManager.ensure_kb_directories()
    from modules.trae_test.utils.metadata_manager import MetadataManager
    result = MetadataManager().scan_and_register_all()
    assert result.get("success"), result
elif sys.argv[3] == "query":
    import json
    from modules.trae_test.utils.knowledge_retriever import KnowledgeRetriever
    hits = KnowledgeRetriever(read_only=True).search_business_rules("示例")
    print("RESULT=" + json.dumps(hits, ensure_ascii=True))
else:
    sys.argv = [str(project / "tools/kb_manager.py"), *sys.argv[3:]]
    runpy.run_path(sys.argv[0], run_name="__main__")
"""


def test_r9_real_isolated_maintenance_recovery(tmp_path):
    sandbox = tmp_path / "isolated"
    sandbox.mkdir()
    env = {
        key: value
        for key, value in os.environ.items()
        if key.upper() not in ("DATABASE_URL", "REDIS_URL") and not key.upper().startswith("KB_AUDIT_")
    }
    env["PYTHONIOENCODING"] = "utf-8"

    def invoke(*args):
        return subprocess.run(
            [sys.executable, "-c", BOOTSTRAP, str(PROJECT), str(sandbox), *args],
            cwd=PROJECT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf8",
        )

    seed = invoke("seed")
    assert seed.returncode == 0, seed.stderr
    root = sandbox / "workspace"
    space.locate(root, "900001", "模拟需求")
    candidate = dict(
        candidate_id="K01",
        revision=1,
        kind="业务规则",
        claim="示例字段审核后不可修改",
        conditions=["已审核"],
        evidence=[dict(env="用户确认", result="已确认", source="confirmation.md")],
        action="新增",
        risk="L2",
        status="待审核",
        comparison="已核对",
        reason="已核对条件",
        matches=[],
    )
    k.record(root, "900001", candidate)
    k.review_candidate(root, "900001", "K01", 1, "通过")
    state = k.summarize(root, "900001")
    item = state["候选"][0]
    scope = (
        k.authorization_scope("900001", state, item)
        if hasattr(k, "authorization_scope")
        else dict(
            requirement_id="900001",
            candidate_id="K01",
            revision=1,
            action="新增",
            target="",
            evidence_digest=state["证据摘要"],
        )
    )
    source = sandbox / ".runtime/reports/prepared.json"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        json.dumps(
            dict(
                title="示例文件",
                business_rules=[
                    dict(
                        rule_id="R1",
                        version="1",
                        status="active",
                        content=candidate["claim"],
                        conditions=candidate["conditions"],
                        keywords=["示例"],
                    )
                ],
            ),
            ensure_ascii=False,
        ),
        encoding="utf8",
    )
    commands = []

    def runner(command, **kwargs):
        args = command[2:]
        commands.append(args[0])
        if args[0] == "scan" and commands.count("scan") == 1:

            class Failed:
                returncode = 1

            return Failed()
        return invoke(*args)

    def retriever():
        raise AssertionError("本进程禁止访问正式知识库")

    class IsolatedRetriever:
        def list_available_files(self):
            return []

        def search_business_rules(self, *args, **kwargs):
            result = invoke("query")
            assert result.returncode == 0, result.stderr
            return json.loads(next(s[7:] for s in result.stdout.splitlines() if s.startswith("RESULT=")))

    adapter = k.MaintenanceAdapter(
        root,
        scope,
        source,
        hashlib.sha256(source.read_bytes()).hexdigest(),
        "示例文件",
        IsolatedRetriever,
        runner=runner,
    )
    assert k.apply_authorized(root, "900001", "K01", 1, scope, adapter, adapter.verify) != "已沉淀"
    assert k.apply_authorized(root, "900001", "K01", 1, scope, adapter, adapter.verify) == "已沉淀"
    assert commands.count("migrate") == 1
    assert commands.count("scan") >= 2 and "validate" in commands
    hits = IsolatedRetriever().search_business_rules()
    assert any(h.get("rule_id") == "R1" and h.get("content") == candidate["claim"] for h in hits)


def test_reviewed_conditions_bound_in_isolated_maintenance(tmp_path):
    sandbox = tmp_path / "isolated"
    sandbox.mkdir()
    root = sandbox / "workspace"
    space.locate(root, "900001", "模拟需求")
    env = {
        key: value
        for key, value in os.environ.items()
        if key.upper() not in ("DATABASE_URL", "REDIS_URL") and not key.upper().startswith("KB_AUDIT_")
    }
    env["PYTHONIOENCODING"] = "utf-8"
    bootstrap = BOOTSTRAP.replace(
        'if sys.argv[3] == "seed":',
        """if sys.argv[3] == "inspect":
    import json
    from modules.trae_test.utils.knowledge_retriever import KnowledgeRetriever
    r = KnowledgeRetriever(read_only=True)
    print("RESULT=" + json.dumps({"titles": r.list_available_files(), "data": r.load_aggregated_data("示例文件")}))
elif sys.argv[3] == "seed":""",
    )

    def invoke(*args):
        return subprocess.run(
            [sys.executable, "-c", bootstrap, str(PROJECT), str(sandbox), *map(str, args)],
            cwd=PROJECT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )

    def inspect():
        result = invoke("inspect")
        assert result.returncode == 0, result.stderr
        return json.loads(next(s[7:] for s in result.stdout.splitlines() if s.startswith("RESULT=")))

    seed = invoke("seed")
    assert seed.returncode == 0, seed.stderr
    source = sandbox / ".runtime/reports/prepared.json"
    source.parent.mkdir(parents=True)
    initial = {
        "title": "示例文件",
        "business_rules": [
            {
                "rule_id": "R1",
                "version": "1",
                "status": "active",
                "content": "旧示例规则",
                "conditions": ["已审核"],
                "keywords": ["示例"],
            },
            {"rule_id": "R2", "version": "1", "status": "active", "content": "其他示例规则", "keywords": ["其他"]},
        ],
    }
    source.write_text(json.dumps(initial, ensure_ascii=False), encoding="utf8")
    migrated = invoke("migrate", "--source", source, "--title", "示例文件")
    assert migrated.returncode == 0, migrated.stderr
    candidate = dict(
        candidate_id="K01",
        revision=1,
        kind="业务规则",
        claim="禁止修改示例字段",
        conditions=["已审核"],
        evidence=[dict(env="用户确认", result="已确认", source="confirmation.md")],
        action="更新",
        risk="L3",
        status="待审核",
        comparison="已核对",
        reason="核对条件",
        matches=[dict(file="示例文件", rule_id="R1", version="1", lifecycle="active")],
    )
    k.record(root, "900001", candidate)
    k.review_candidate(root, "900001", "K01", 1, "通过", target="R1")
    state = k.summarize(root, "900001")
    scope = k.authorization_scope("900001", state, state["候选"][0])

    class Retriever:
        def list_available_files(self):
            return inspect()["titles"]

        def load_aggregated_data(self, title):
            return inspect()["data"]

        def search_business_rules(self, *args, **kwargs):
            result = invoke("query")
            assert result.returncode == 0, result.stderr
            return json.loads(next(s[7:] for s in result.stdout.splitlines() if s.startswith("RESULT=")))

    commands = []

    def runner(command, **kwargs):
        commands.append(command[2])
        return invoke(*command[2:])

    def adapter_for(conditions):
        staged = json.loads(json.dumps(initial))
        staged["business_rules"][0].update(version="2", content=candidate["claim"], conditions=conditions)
        source.write_text(json.dumps(staged, ensure_ascii=False), encoding="utf8")
        return k.MaintenanceAdapter(
            root, scope, source, hashlib.sha256(source.read_bytes()).hexdigest(), "示例文件", Retriever, runner=runner
        )

    wrong = adapter_for(["未审核"])
    assert k.apply_authorized(root, "900001", "K01", 1, scope, wrong, wrong.verify) == "写入前失败"
    assert not commands
    assert inspect()["data"]["business_rules"][0]["version"] == "1"
    correct = adapter_for(["已审核"])
    assert k.apply_authorized(root, "900001", "K01", 1, scope, correct, correct.verify) == "已沉淀"
    assert commands == ["lint", "migrate", "scan", "validate"]
    rules = inspect()["data"]["business_rules"]
    assert rules[0]["conditions"] == ["已审核"] and rules[0]["version"] == "2"
    assert rules[1] == initial["business_rules"][1]


def test_cr_kb_01_update_cannot_deprecate_in_isolated_store(tmp_path):
    sandbox = tmp_path / "isolated"
    sandbox.mkdir()
    root = sandbox / "workspace"
    space.locate(root, "900001", "模拟需求")
    env = {
        key: value
        for key, value in os.environ.items()
        if key.upper() not in ("DATABASE_URL", "REDIS_URL") and not key.upper().startswith("KB_AUDIT_")
    }
    env["PYTHONIOENCODING"] = "utf-8"
    bootstrap = BOOTSTRAP.replace(
        'if sys.argv[3] == "seed":',
        """if sys.argv[3] == "inspect":
    import json
    from modules.trae_test.utils.knowledge_retriever import KnowledgeRetriever
    print("RESULT=" + json.dumps(KnowledgeRetriever(read_only=True).load_aggregated_data("示例文件")))
elif sys.argv[3] == "seed":""",
    )

    def invoke(*args):
        return subprocess.run(
            [sys.executable, "-c", bootstrap, str(PROJECT), str(sandbox), *map(str, args)],
            cwd=PROJECT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )

    seed = invoke("seed")
    assert seed.returncode == 0, seed.stderr
    source = sandbox / ".runtime/reports/prepared.json"
    source.parent.mkdir(parents=True)
    initial = {
        "title": "示例文件",
        "business_rules": [
            dict(
                rule_id="R1",
                version="1",
                status="active",
                content="旧示例规则",
                conditions=["已审核"],
                keywords=["示例"],
            )
        ],
    }
    source.write_text(json.dumps(initial, ensure_ascii=False), encoding="utf-8")
    migrated = invoke("migrate", "--source", source, "--title", "示例文件")
    assert migrated.returncode == 0, migrated.stderr
    candidate = dict(
        candidate_id="K01",
        revision=1,
        kind="业务规则",
        claim="新示例规则",
        conditions=["已审核"],
        evidence=[dict(env="用户确认", result="已确认", source="confirmation.md")],
        action="更新",
        risk="L3",
        status="待审核",
        comparison="已核对",
        reason="核对条件",
        matches=[dict(file="示例文件", rule_id="R1", version="1", lifecycle="active")],
    )
    k.record(root, "900001", candidate)
    k.review_candidate(root, "900001", "K01", 1, "通过", target="R1")
    state = k.summarize(root, "900001")
    scope = k.authorization_scope("900001", state, state["候选"][0])
    staged = json.loads(json.dumps(initial))
    staged["business_rules"][0].update(version="2", content="新示例规则", status="deprecated")
    source.write_text(json.dumps(staged, ensure_ascii=False), encoding="utf-8")
    commands = []

    def runner(command, **kwargs):
        commands.append(command[2])
        return invoke(*command[2:])

    class Retriever:
        def list_available_files(self):
            result = invoke("inspect")
            assert result.returncode == 0, result.stderr
            return ["示例文件"]

        def load_aggregated_data(self, title):
            result = invoke("inspect")
            assert result.returncode == 0, result.stderr
            return json.loads(next(line[7:] for line in result.stdout.splitlines() if line.startswith("RESULT=")))

        def search_business_rules(self, *args, **kwargs):
            result = invoke("query")
            assert result.returncode == 0, result.stderr
            return json.loads(next(line[7:] for line in result.stdout.splitlines() if line.startswith("RESULT=")))

    adapter = k.MaintenanceAdapter(
        root, scope, source, hashlib.sha256(source.read_bytes()).hexdigest(), "示例文件", Retriever, runner=runner
    )
    outcome = k.apply_authorized(root, "900001", "K01", 1, scope, adapter, adapter.verify)
    original = Retriever().load_aggregated_data("示例文件")["business_rules"][0]
    assert original["status"] == "active" and original["version"] == "1", (original["status"], commands)
    assert outcome == "写入前失败"
    assert not commands

    # 只有单独审核为停用的候选才能执行相同的状态变更。
    stop = dict(
        candidate, candidate_id="K02", action="停用", lifecycle={"from": "active", "to": "deprecated", "supersedes": []}
    )
    k.record(root, "900001", stop)
    k.review_candidate(root, "900001", "K02", 1, "通过", target="R1")
    state = k.summarize(root, "900001")
    stop_scope = k.authorization_scope("900001", state, state["候选"][1])
    stop_adapter = k.MaintenanceAdapter(
        root, stop_scope, source, hashlib.sha256(source.read_bytes()).hexdigest(), "示例文件", Retriever, runner=runner
    )
    assert k.apply_authorized(root, "900001", "K02", 1, stop_scope, stop_adapter, stop_adapter.verify) == "已沉淀"
    assert commands == ["lint", "migrate", "scan", "validate"]
    stopped = Retriever().load_aggregated_data("示例文件")["business_rules"][0]
    assert stopped["status"] == "deprecated" and stopped["version"] == "2"
