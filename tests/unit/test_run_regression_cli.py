"""回归命令入口的预览/执行门槛契约。

正式回归入口默认只输出计划，必须显式传 `--execute` 才触发真实查询。
"""

import sys

import pytest

from tools import run_regression as cli

pytestmark = pytest.mark.unit


class _FakeReport:
    def __init__(self, status: str = "PASS", can_deliver: bool = True):
        self.release_decision = {"status": status, "can_deliver": can_deliver}


def _run(monkeypatch, argv):
    monkeypatch.setattr(sys, "argv", ["run_regression.py", *argv])
    return cli.main()


def test_scope_without_execute_only_previews(monkeypatch, capsys):
    executed = []
    monkeypatch.setattr(cli, "run_regression_tests", lambda **kwargs: executed.append(kwargs))

    exit_code = _run(monkeypatch, ["--env", "test", "--scope", "smoke"])

    assert exit_code == 0
    assert executed == []
    output = capsys.readouterr().out
    assert "回归计划" in output
    assert "smoke" in output
    assert "--execute" in output


def test_scope_with_execute_runs_regression(monkeypatch):
    executed = []
    monkeypatch.setattr(cli, "run_regression_tests", lambda **kwargs: executed.append(kwargs) or _FakeReport())

    exit_code = _run(monkeypatch, ["--env", "uat", "--scope", "module", "--execute"])

    assert exit_code == 0
    assert executed == [{"env_name": "uat", "scope": "module"}]


def test_blocked_regression_reports_blocked_exit_code(monkeypatch):
    monkeypatch.setattr(cli, "run_regression_tests", lambda **kwargs: _FakeReport(status="BLOCKED", can_deliver=False))

    assert _run(monkeypatch, ["--scope", "release", "--execute"]) == 1


def test_undeliverable_regression_reports_warning_exit_code(monkeypatch):
    monkeypatch.setattr(cli, "run_regression_tests", lambda **kwargs: _FakeReport(status="PASS", can_deliver=False))

    assert _run(monkeypatch, ["--scope", "module", "--execute"]) == 2


def test_production_environment_is_rejected(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["run_regression.py", "--env", "prod", "--execute"])

    with pytest.raises(SystemExit) as excinfo:
        cli.main()

    assert excinfo.value.code == 2


def test_requirement_plan_mode_is_read_only_and_reports_missing_formal_plan(monkeypatch, capsys):
    monkeypatch.setattr(
        cli,
        "_build_requirement_view",
        lambda requirement_id, *, coverage, environment="test", simulation_root=None, build_version=None: {
            "schema_version": 1,
            "mode": "coverage" if coverage else "plan",
            "requirement_id": requirement_id,
            "status": "PLAN_UNAVAILABLE",
            "business_acceptance": False,
            "scenarios": [],
            "gaps": ["formal_requirement_plan_unavailable"],
        },
    )

    exit_code = _run(monkeypatch, ["--requirement-id", "1004106", "--plan"])

    assert exit_code == 2
    output = capsys.readouterr().out
    assert '"status": "PLAN_UNAVAILABLE"' in output
    assert '"business_acceptance": false' in output
    assert "formal_requirement_plan_unavailable" in output


def test_requirement_coverage_displays_registered_script_and_explicit_gaps(tmp_path, monkeypatch, capsys):
    from tools import plan_to_html, test_portfolio

    project = tmp_path
    script = project / "modules/auto_test/tests/test_sample.py"
    script.parent.mkdir(parents=True)
    script.write_text("def test_sample(): pass\n", encoding="utf-8")
    plan_file = project / "workspace/20261215/需求123_样例_测试计划.md"
    plan_file.parent.mkdir(parents=True)
    plan_file.write_text("synthetic local plan", encoding="utf-8")
    monkeypatch.setattr(cli, "PROJECT_ROOT", project)
    monkeypatch.setattr(
        plan_to_html,
        "dossier",
        lambda root, number, *, personal: {"最新计划": str(plan_file)},
    )
    monkeypatch.setattr(
        plan_to_html,
        "parse_plan",
        lambda text: {
            "revision": "修订2",
            "stage": "test",
            "scope": {"test": "列表分页"},
            "pending": {"rows": []},
            "scenes": [
                {
                    "id": "S01",
                    "title": "验证样例分页",
                    "wave": "A",
                    "status": "covered",
                    "priority": "P1",
                    "fields": {
                        "关联用例": "TC-1",
                        "步骤": ["打开列表", "切换分页"],
                        "通过标准": "返回行数与总数一致",
                        "前置": "test 环境，只读角色",
                        "数据": "至少 21 条模拟记录",
                    },
                }
            ],
        },
    )
    monkeypatch.setattr(
        test_portfolio,
        "registry_index",
        lambda path: {"123": {"TC-1": {"version": 3, "script": "modules/auto_test/tests/test_sample.py::test_sample"}}},
    )
    monkeypatch.setattr(
        cli,
        "_verify_registered_node",
        lambda mapping, scenario_id, checkpoint_ids, project_root, environment="test", simulation_root=None: {
            "collection_verified": False,
            "node_collectable": True,
            "stable_identity_match": True,
            "checkpoint_mapping_complete": False,
            "collection_status": "COLLECTION_FAILED",
        },
    )

    exit_code = _run(monkeypatch, ["--requirement-id", "123", "--coverage"])

    assert exit_code == 0
    output = capsys.readouterr().out
    assert '"scenario_id": "S01"' in output
    assert '"checkpoint_mapping_complete": false' in output
    assert '"mapping_status": "REGISTERED_NODE_REFERENCE"' in output
    assert '"collection_verified": false' in output
    assert '"script_registration_rate"' in output
    assert '"script_executability_rate"' in output
    assert '"automation_coverage_rate"' in output
    assert '"actual_verification_completion_rate"' in output
    assert "stable_checkpoint_ids_not_defined" in output


def test_requirement_id_alone_builds_requirement_scoped_plan(monkeypatch, capsys):
    from tools import plan_to_html

    executed = []
    monkeypatch.setattr(cli, "run_regression_tests", lambda **kwargs: executed.append(kwargs))
    monkeypatch.setattr(
        cli,
        "_build_requirement_view",
        lambda requirement_id, **kwargs: {
            "schema_version": 1,
            "mode": "coverage",
            "requirement_id": requirement_id,
            "status": "PLAN_AVAILABLE",
            "business_acceptance": False,
            "plan": {"revision": "r1", "plan_signature": "abc"},
            "scenarios": [],
            "gaps": [],
        },
    )
    monkeypatch.setattr(plan_to_html, "dossier", lambda root, number, *, personal=False: {"测试档案": {}})

    assert _run(monkeypatch, ["--requirement-id", "123"]) == 0
    output = capsys.readouterr().out
    assert '"mode": "requirement_execution_plan"' in output
    assert '"business_acceptance": false' in output
    assert executed == []


def test_archive_classification_keeps_failure_and_defect_closure_separate():
    from tools.run_regression import _archive_scenario_state, _requirement_execution_exit_code

    checkpoints = {"C01": {"status": "FAIL"}}
    assert _archive_scenario_state("FAIL", ["C01"], checkpoints, True, False, None)[0] == "失败"
    assert "关联" in _archive_scenario_state("FAIL", ["C01"], checkpoints, True, False, None)[1]
    checkpoints["C01"]["status"] = "PASS"
    status, next_step = _archive_scenario_state("PASS", ["C01"], checkpoints, True, False, "SIM-BUG-001")
    assert status == "通过" and "关闭确认" in next_step
    assert _archive_scenario_state("PASS", ["C01"], checkpoints, True, True, None)[0] == "部分验证"
    assert _requirement_execution_exit_code(0, {"can_deliver": True}, {}, None, []) == 0
    assert _requirement_execution_exit_code(1, {"status": "BLOCKED"}, {"S01": {"status": "FAIL"}}, None, []) == 1
    assert _requirement_execution_exit_code(0, {"can_deliver": True}, {}, "archive error", []) == 2
    assert _requirement_execution_exit_code(0, {"can_deliver": False}, {}, None, []) == 2
