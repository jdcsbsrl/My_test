import json
import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

PROJECT_ROOT = Path(__file__).resolve().parents[2]
AGENTS_MD = PROJECT_ROOT / "AGENTS.md"
DOCUMENTED_LOCAL_STORAGE_PREFIXES = ("assets/knowledge_base/",)


def _read_agents_md() -> str:
    return AGENTS_MD.read_text(encoding="utf-8")


def test_requirement_knowledge_lifecycle_is_required():
    agents = _read_agents_md()
    skill = (PROJECT_ROOT / ".agents/skills/erp-requirement-test-plan/SKILL.md").read_text(encoding="utf8")
    for term in ("TEST", "脱敏摘要", "知识异常", "无变化不写"):
        assert term in agents or term == "知识异常" and "知识失败" in agents
    for text in (agents, skill):
        assert "tools/requirement_knowledge.py" in text
        assert "待确认" in text


def test_automation_delivery_rules_are_required():
    agents = _read_agents_md()
    workflow = (PROJECT_ROOT / "docs/AUTO_TEST_WORKFLOW.md").read_text(encoding="utf-8")
    for term in (
        "主动探索",
        "继续排查",
        "复现步骤",
        "补充步骤",
        "--check-delivery",
        "快速验证",
        "标准验证",
        "深度验证",
        "专项排查",
        "软时间预算",
        "按需交付",
        "仅交付完整结构化验收明细时",
    ):
        assert term in agents
        assert term in workflow
    assert "长期授权本项目本地单元测试" in agents
    assert "离线浏览器交互验证" in agents
    assert "默认无需 JSON" in workflow
    assert "--resume" in agents
    assert "tools/test_portfolio.py" in agents
    for term in ("test 完整测试", "精简复测"):
        assert term in agents and term in workflow
    assert "穷尽可用的只读路径" not in workflow


def test_delivery_rejects_missing_scenarios_and_unsafe_advice():
    from tools.report_generator import audit_delivery

    report = dict.fromkeys("环境 角色 范围 周期与样本 风险 用户待办 数据变更与清理".split(), "示例")
    report.update(计划={"1/A": "关键"}, 结果={}, 验收建议="建议通过")
    assert not audit_delivery(report).passed
    row = dict.fromkeys("观察 证据 预期结果 预期依据".split(), "示例")
    report["结果"]["1/A"] = row
    row["状态"] = "通过"
    assert audit_delivery(report).passed
    report["验收建议"] = "有条件通过"
    row["状态"] = "阻断"
    row.update(dict.fromkeys("问题类型 已查路径 原因 影响 下一步 所需支持".split(), "示例"))
    assert not audit_delivery(report).passed
    report["验收建议"] = "暂无法判定"
    assert audit_delivery(report).passed


@pytest.mark.parametrize("status,field", [("缺陷", "复现步骤"), ("数据不足", "补充步骤"), ("阻断", "已查路径")])
def test_delivery_requires_actionable_details(status, field):
    from tools.report_generator import audit_delivery

    result = audit_delivery({"计划": {"3/B": "普通"}, "结果": {"3/B": {"状态": status}}})
    assert any(issue.location == "3/B" and field in issue.message for issue in result.issues)


def test_delivery_cli_is_read_only(tmp_path, monkeypatch, capsys):
    from tools import report_generator

    path = tmp_path / "delivery.json"
    args = ["report_generator.py", "--check-delivery", str(path)]
    monkeypatch.setattr("sys.argv", args)
    monkeypatch.setattr(report_generator, "run_regression_tests", lambda: pytest.fail("不能启动回归"))
    path.write_text("{}", encoding="utf-8")
    assert report_generator.main() == 2
    assert not json.loads(capsys.readouterr().out)["passed"]
    path.write_text('{"计划":{"1/A":"关键","1/A":"普通"}}', encoding="utf-8")
    with pytest.raises(SystemExit) as duplicate:
        report_generator.main()
    assert duplicate.value.code == 2
    args.append("--run-regression")
    with pytest.raises(SystemExit) as conflict:
        report_generator.main()
    assert conflict.value.code == 2


def _slugify_heading(text: str) -> str:
    text = re.sub(r"^#+\s*", "", text).strip()
    text = re.sub(r"\s+", "-", text)
    return text.lower()


def test_agents_md_exists_and_uses_utf8():
    content = _read_agents_md()

    assert content.startswith("# Test ERP Agent Workspace Index")
    assert "HarnessEngineer" in content


def test_agents_md_relative_links_exist_and_heading_anchors_resolve():
    content = _read_agents_md()
    headings = {_slugify_heading(line) for line in content.splitlines() if line.startswith("#")}
    links = re.findall(r"\[[^\]]+\]\(([^)]+)\)", content)

    assert links, "AGENTS.md should contain index links"

    missing_paths = []
    missing_anchors = []
    for link in links:
        if link.startswith("#"):
            anchor = link[1:].lower()
            if anchor not in headings:
                missing_anchors.append(link)
            continue
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", link):
            continue
        if link.startswith(DOCUMENTED_LOCAL_STORAGE_PREFIXES):
            continue
        if not (PROJECT_ROOT / link).exists():
            missing_paths.append(link)

    assert missing_paths == []
    assert missing_anchors == []


def test_agents_md_markdown_blocks_and_tables_are_structurally_valid():
    lines = _read_agents_md().splitlines()

    code_fence_count = sum(1 for line in lines if line.startswith("```"))
    assert code_fence_count % 2 == 0

    invalid_table_rows = [
        (index, line) for index, line in enumerate(lines, start=1) if line.startswith("|") and line.count("|") < 3
    ]
    assert invalid_table_rows == []
    for i, line in enumerate(lines):
        if line.startswith("|") and (not i or not lines[i - 1].startswith("|")):
            assert i + 1 < len(lines)
            separator = lines[i + 1]
            assert re.fullmatch(r"\|(?:\s*:?-{3,}:?\s*\|)+", separator), line
            assert separator.count("|") == line.count("|")


def test_agents_md_rejects_known_stale_or_private_knowledge_base_indexes():
    content = _read_agents_md()

    forbidden_fragments = [
        "modules/trae_test/utils/index_builder.py",
        "34个原始JSON+MD",
        "82个分块文件",
        "通过 _load_registry() 读取",
        "**版本**: 3.2.0",
        "**更新时间**:",
    ]

    for fragment in forbidden_fragments:
        assert fragment not in content


def test_agents_md_keeps_required_harness_engineer_contract_entries():
    content = _read_agents_md()

    required_fragments = [
        "KnowledgeRetriever",
        "AuditAgent",
        "需求分析与测试计划",
        ".agents/skills/erp-requirement-test-plan/SKILL.md",
        "AuditAgent.audit_test_plan()",
        "modules/trae_test/utils/index_builder_v3.py",
        "docs/AUTO_TEST_WORKFLOW.md",
        "tools/run_regression.py",
        "modules/auto_test/__main__.py",
        "TestReportGenerator",
        "知识库 API 版本",
        "必须通过 `KnowledgeRetriever` API",
        "禁止直接按文件路径读取原始JSON",
        "自动化测试仅允许在 UAT/内网测试环境执行",
        "只有用户在当前任务中明确要求时，才可按其指定范围处理",
        "需用户明确批准",
        "`--execute` 只是命令执行开关，不替代用户授权",
    ]

    for fragment in required_fragments:
        assert fragment in content


def test_agents_md_keeps_knowledge_base_counts_dynamic():
    content = _read_agents_md()

    assert "数量以 registry/API 为准" in content
    assert "关键词数量以索引元数据为准" in content
    assert "r.get_index()" in content
    assert "r.list_available_files()" in content


def test_ui_automation_browser_and_login_contract_is_documented():
    agents = _read_agents_md()
    workflow = (PROJECT_ROOT / "docs/AUTO_TEST_WORKFLOW.md").read_text(encoding="utf-8")
    for fragment in (
        "UI 自动化优先复用项目框架",
        "浏览器选择遵循用户明确要求",
        "执行与登录排查按 [AUTO_TEST_WORKFLOW.md](docs/AUTO_TEST_WORKFLOW.md)",
    ):
        assert fragment in agents
    for fragment in (
        "目标账号角色",
        "使用用户现有浏览器时",
        "未经用户同意不切换浏览器",
        "其他角色登录失败不能证明目标角色登录失败",
        "不能假定独立 `auto_login`",
    ):
        assert fragment in workflow


def test_cumulative_lookup_is_required():
    rules = AGENTS_MD.read_text(encoding="utf8")
    assert "--resume 需求ID --summary" in rules and "默认累计" in rules
    assert "主动归档" in rules


def test_requirement_folders_and_iterations():
    text = AGENTS_MD.read_text(encoding="utf8")
    for term in (
        "workspace/需求/迭代起始年/YYYYMMDD-YYYYMMDD/",
        "主动业务推导",
        "仅在用户明确要求生成时",
        "2026-12-02",
        "每 14 天",
    ):
        assert term in text
