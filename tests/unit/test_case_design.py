from unittest.mock import Mock

import pytest
from openpyxl import load_workbook

from modules.trae_test.orchestrator.audit_gateway import AuditGateway
from modules.trae_test.orchestrator.auditors.test_case_auditor import TestCaseAuditor as Auditor
from modules.trae_test.orchestrator.audit_rules import RuleManager
from modules.trae_test.utils import dir_validator
from modules.trae_test.utils.case_design import design_scenarios, trace_design
from modules.trae_test.utils.case_generation_service import CaseGenerationService
from modules.trae_test.utils.excel_generator import ExcelGenerator
from modules.trae_test.utils.template_builder import ALL_FIELDS
from modules.trae_test.utils.test_case_strategy import TestCaseScoreEngine as ScoreEngine

pytestmark = pytest.mark.unit


def test_range_probes_preserve_numbering_and_decimals():
    pool = design_scenarios("库存：\n1. 库存区间查询，限非负整数\n3. 金额大于0.5时审核")
    assert len(pool) == 2 and pool[1]["source"].startswith("3.")
    assert {"等价类", "边界值", "数据对账"} <= pool[0]["methods"].keys()
    assert {"零", "负数", "上下限相等", "仅上限"} <= set(pool[0]["probes"])
    assert "状态迁移" in pool[1]["methods"]
    assert trace_design(pool, [{"_runtime_scenario_ids": ["R9"]}])["gaps"]


def test_no_score_for_padding():
    engine = ScoreEngine()
    case = {"用例步骤": "点击重置按钮", "预期结果": "条件清空", "知识库关联": "重置规则"}
    padded = {k: (v + "\n") * 4 for k, v in case.items()}
    assert engine._score_completeness(case) == engine._score_completeness(padded)
    assert engine._score_coverage(case) == engine._score_coverage(padded)
    assert engine.score(case) == engine.score(dict(case, 前置条件="已登录"))


def test_design_evidence_and_redundancy():
    pool = design_scenarios("库存区间查询")
    case = {"用例步骤": "1. 点击“查询”按钮", "预期结果": "返回库存为10的商品"}
    assert not trace_design(pool, [case])["method_evidence"]
    case["_runtime_method_evidence"] = {"边界值": "库存为10"}
    assert trace_design(pool, [case])["method_evidence"][0]["method"] == "边界值"
    case["_runtime_method_evidence"] = {"边界值": "库存为11"}
    assert trace_design(pool, [case])["warnings"]
    assert not trace_design(pool, [case])["method_evidence"]
    assert Auditor._flow_signature(case) == Auditor._flow_signature(dict(case, 用例步骤="单击查询按钮。"))
    assert Auditor._flow_signature(case) != Auditor._flow_signature(dict(case, 预期结果="不返回库存为10的商品"))


def test_missing_rule_blocks_export_and_short_cases_export_15_columns(monkeypatch, tmp_path):
    monkeypatch.setattr(dir_validator, "_load_module_hierarchy", lambda: {"销售": {"订单": ["查询"]}})
    requirement = "1. 重置清空查询条件\n3. 查询显示订单列表"
    retriever = Mock()
    retriever.retrieve.return_value = [{"id": "demo", "content": {"rule_description": requirement}}]
    service = CaseGenerationService(
        retriever=retriever, gateway=AuditGateway(), rules=RuleManager.default_field_value_rules()
    )
    reset = dict.fromkeys(ALL_FIELDS, "")
    reset.update(
        用例名称="销售订单查询重置条件",
        用例目录="销售 - 订单 - 查询",
        用例步骤="点击“重置”按钮",
        预期结果="查询条件清空",
        知识库关联=requirement,
        用例类型="功能测试",
        用例等级="高",
        优先级="P1",
        是否可自动化="是",
        回归测试标识="是",
        用例状态="正常",
        _runtime_scenario_ids=["R1"],
    )
    partial = service.generate(requirement, "123", candidate=reset)
    assert partial["status"] == "generation_failed"
    assert "R2" in partial["design"]["gaps"][0]
    assert not partial["release_decision"]["can_deliver"]
    query = dict(
        reset,
        用例名称="销售订单查询显示列表",
        用例步骤="点击查询按钮",
        预期结果="显示订单列表",
        _runtime_scenario_ids=["R2"],
    )
    result = service.generate(requirement, "123", candidate=[reset, query])
    assert result["status"] == "ready", result["generation_errors"]
    assert result["release_decision"]["can_deliver"]
    legacy = [dict(row) for row in (reset, query)]
    for row in legacy:
        row.pop("_runtime_scenario_ids")
    repaired = service.generate(requirement, "123", candidate=legacy)
    assert repaired["status"] == "ready_with_warnings"
    assert repaired["design"]["case_indices"] == {"R1": [1], "R2": [2]}
    assert repaired["release_decision"]["can_deliver"]
    assert service.generate(requirement, "123", candidate=legacy[:1])["status"] == "generation_failed"
    calls = []

    class Provider:
        def generate_cases(self, text):
            return [reset]

        def supplement_cases(self, text, missing):
            calls.append(missing)
            return [query]

    service.provider_factory = lambda **kwargs: Provider()
    supplemented = service.generate(requirement, "123", provider="self-hosted-llm")
    assert calls == [["R2"]]
    assert supplemented["status"] == "ready" and len(supplemented["cases"]) == 2
    path = ExcelGenerator.generate(result["cases"], str(tmp_path / "design.xlsx"))
    workbook = load_workbook(path)
    assert [cell.value for cell in workbook.active[1]] == list(ALL_FIELDS)
    assert workbook.active.max_row == 3
    workbook.close()
    from modules.trae_test.utils.workspace_manager import workspace_manager

    monkeypatch.setattr(workspace_manager, "workspace_dir", tmp_path / "workspace")
    from pathlib import Path

    fixed = Path(ExcelGenerator.generate_excel(result["cases"], "销售查询", requirement_id="123"))
    assert fixed.name == "测试用例.xlsx" and fixed.parent.name == "123_销售查询"
    assert workspace_manager.validate_file_path(str(fixed))[0]
    from modules.trae_test.utils import knowledge_retriever as kr
    from modules.trae_test.utils.case_registry import CaseRegistry
    from tools import test_portfolio as tp
    import os

    audit = service.gateway.audit(str(fixed), "all", {"block_on_fail": False})
    assert audit.passed, audit.to_dict()
    registry = CaseRegistry(tmp_path / "data/private/case_registry.sqlite3")
    for case in result["cases"]:
        registry.save(case, "123")
    assert len(registry.list_cases("123")) == 2
    tp.publish_portfolio(tmp_path / "workspace")
    monkeypatch.setattr(kr, "find_project_root", lambda _: str(tmp_path))
    retriever = kr.KnowledgeRetriever.__new__(kr.KnowledgeRetriever)
    os.utime(fixed, (1000000000, 1000000000))
    hits = retriever.search_historical_cases("销售订单", requirement_id="123")
    assert len(hits) == 2 and hits[0]["source"].endswith("123_销售查询/测试用例.xlsx")
    assert not retriever.search_historical_cases("销售订单", requirement_id="12")
    assert retriever._search_workspace_excel("销售订单", 3) == hits


def test_normalized_evidence_keeps_numeric_boundaries():
    pool = design_scenarios("库存查询")
    row = dict(
        用例步骤="点击“查询”按钮",
        预期结果="库存为-10.5",
        _runtime_scenario_ids=[" r1 "],
        _runtime_method_evidence={"等价类": "点击查询按钮", "边界值": "10"},
    )
    design = trace_design(pool, [row])
    assert not design["gaps"] and design["warnings"]
    assert [x["method"] for x in design["method_evidence"]] == ["等价类"]
    row.update(预期结果="库存为1、2", _runtime_method_evidence={"边界值": "库存为12"})
    assert not trace_design(pool, [row])["method_evidence"]


def test_trace_preserves_declarations_and_distinguishes_separators():
    row = dict(
        用例步骤="点击“查询”按钮，查询、重置",
        预期结果="显示列表",
        _runtime_method_evidence={"场景法": "点击查询按钮", "其他": "查询重置"},
    )
    design = trace_design(design_scenarios("查询显示列表"), [row])
    assert "单规则" in design["warnings"][0]
    assert len(design["method_evidence"]) == 1
    evidence = design["method_evidence"][0]
    assert evidence["quote"] == "点击查询按钮" and evidence["normalized"] and "“查询”" in evidence["matched"]
    pool = design_scenarios("查询显示列表。重置清空条件")
    for step in ("（1）点击查询按钮", "1、点击查询按钮"):
        assert trace_design(pool, [dict(row, 用例步骤=step)])["case_indices"]["R1"] == [1]
    assert "R2 重置清空条件" in trace_design(pool, [row])["warnings"][0]


def test_impact_followup():
    from modules.trae_test.utils.case_design import investigate

    class Fake:
        def search_business_rules(self, q):
            return (
                [dict(rule_id="old", title="POD 按钮使用平台备注", lifecycle_status="active")]
                if q == "销售店铺"
                else []
            )

    result = investigate("销售店铺新增设置", Fake())
    assert {"日志", "导出", "按钮", "平台备注", "分配"} <= result["检索线索"].keys()
    assert any("多SKU" in x for x in result["调查方向"])


def test_late_rule_expansion_and_status():
    from modules.trae_test.utils.case_design import investigate
    from modules.trae_test.utils.knowledge_retriever import KnowledgeRetriever

    for rule, status in [
        ({}, "legacy"),
        ({"status": "published"}, "unknown"),
        ({"status": "active"}, "active"),
        ({"status": "deprecated"}, "deprecated"),
    ]:
        label, source = KnowledgeRetriever._get_lifecycle_metadata(rule)
        assert label == status

        class Fake:
            def search_business_rules(self, q):
                if q != "销售店铺":
                    return []
                return [dict(rule="普通说明", lifecycle_status="legacy") for _ in range(10)] + [
                    dict(
                        rule_id="late",
                        file_title="示例",
                        rule="文" * 1400 + "POD 按钮 平台备注",
                        lifecycle_status=label,
                        status_source=source,
                    )
                ]

        result = investigate("销售店铺新增设置", Fake())
        assert ("平台备注" in result["检索线索"]) == (status != "deprecated")
        if status != "deprecated":
            clue = next(x for x in result["检索线索"]["销售店铺"] if x.get("rule_id") == "late")
            assert "POD" in clue["规则摘要"] and clue["file_title"] == "示例" and clue["status_source"] == source
        if status != "active":
            assert result["首轮状态"] == "未发现现行规则"


def test_split_report_names():
    from modules.trae_test.utils.case_design import investigate

    class Fake:
        def search_business_rules(self, query):
            return []

    result = investigate("1003869 销售与商品销量报表按条件导出", Fake())
    assert {"1003869", "销售报表", "商品销量报表"} <= result["统计"].keys()
