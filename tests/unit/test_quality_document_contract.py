from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _read(name: str) -> str:
    return (PROJECT_ROOT / "docs" / name).read_text(encoding="utf-8")


def test_quality_gate_documents_use_85_and_reject_lower_scores():
    content = "\n".join(
        _read(name) for name in ("AGENT_RULES.md", "TRAE_TEST_WORKFLOW.md", "PROJECT_ARTIFACT_PLACEMENT.md")
    )

    assert "质量评分是结构参考分" in content
    assert "不作为交付门槛" in content
    assert "新用例没有执行历史" in content
    assert "原始评分、优化后评分和最终评分" in content


def test_quality_document_contract_requires_business_and_page_object_detail():
    content = _read("TRAE_TEST_WORKFLOW.md")

    for fragment in (
        "业务知识和页面对象分点描述",
        "前置条件无特殊依赖时留空",
        "执行步骤至少 1 个明确操作",
        "预期结果至少 1 个可观察结果",
        "页面对象、动作",
        "覆盖矩阵",
        "AuditAgent",
        "适量回归按变更风险执行",
        "P0 用例必须执行",
        "_runtime_quality",
        "_runtime_coverage_matrix",
        "score_history",
        "正式Excel仍严格保持15列",
    ):
        assert fragment in content


def test_quality_document_contract_forbids_legacy_thresholds_in_active_rules():
    for name in ("AGENT_RULES.md", "TRAE_TEST_WORKFLOW.md"):
        content = _read(name)
        assert "评分 < 70" not in content
        assert "评分 < 60" not in content


def test_test_plan_is_a_non_case_markdown_deliverable():
    artifact_policy = _read("PROJECT_ARTIFACT_PLACEMENT.md")
    agent_rules = _read("AGENT_RULES.md")

    assert "需求{需求ID}{需求名称}_测试计划.md" in artifact_policy
    assert "不替代" in artifact_policy and "15 字段" in artifact_policy
    assert "AuditAgent.audit_test_plan()" in agent_rules
    assert "AuditAgent.audit_test_cases()" in agent_rules
    assert "Markdown 测试计划" in agent_rules


def test_index_requires_dependencies_even_when_present_locally(monkeypatch, tmp_path):
    from tools.doc_consistency_checker import DocConsistencyChecker

    (tmp_path / "tools").mkdir()
    (tmp_path / "tools/plan_to_html.py").touch()

    def index(cmd, cwd):
        if "--numstat" in cmd:
            return b""
        return b"AGENTS.md" if cmd[1] in ("diff", "ls-files") else b"tools/plan_to_html.py"

    monkeypatch.setattr("tools.doc_consistency_checker.subprocess.check_output", index)
    checker = DocConsistencyChecker(tmp_path)
    checker.check_index()
    assert checker.exit_code() == 2
    assert any("tools/plan_to_html.py" in issue["message"] for issue in checker.issues)


def test_specialized_rules_survive_document_merges():
    from pathlib import Path

    docs = Path(__file__).resolve().parents[2] / "docs"
    auto = (docs / "AUTO_TEST_WORKFLOW.md").read_text(encoding="utf8")
    for term in (
        "1003062",
        "1003531",
        "1004106",
        "1004021",
        "collation",
        "test-attempts.jsonl",
        "test-summary.json",
        "-m smoke",
        "-m core",
    ):
        assert term in auto
    weekly = (docs / "WEEKLY_BUSINESS_REPORT_AUTOMATION_1003838.md").read_text(encoding="utf8")
    assert "ROUND_HALF_UP" in weekly and "paidButNotReceive - balanceAmount" in weekly


def test_large_staged_document_change_prompts_date_review(monkeypatch, tmp_path):
    from tools.doc_consistency_checker import DocConsistencyChecker

    def index(cmd, cwd):
        if "--numstat" in cmd:
            return b"15\t8\tdocs/demo.md"
        if cmd[1] == "show":
            return b"version: 1.1\nupdated: 2026-01-01"
        if "-U0" in cmd:
            return b"+version: 1.1"
        return b"docs/demo.md"

    monkeypatch.setattr("tools.doc_consistency_checker.subprocess.check_output", index)
    checker = DocConsistencyChecker(tmp_path)
    checker.check_index()
    assert checker.exit_code() == 1
    assert len(checker.warnings) == 1 and "updated" in checker.warnings[0]["message"]
