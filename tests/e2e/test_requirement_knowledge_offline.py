"""K07 离线浏览器与手工修改保护。"""

import hashlib
import os
from datetime import timedelta

import pytest
from playwright.sync_api import sync_playwright

from tools import requirement_knowledge as knowledge
from tools import requirement_space as space
from tools import test_portfolio as portfolio


def launch_offline_browser(playwright):
    executable = os.environ.get("TEST_PLAYWRIGHT_EXECUTABLE")
    options = {"executable_path": executable} if executable else {}
    return playwright.chromium.launch(args=["--disable-background-networking"], **options)


def test_k07_backlog_filter_and_manual_page_protection(tmp_path):
    root = tmp_path / "workspace"
    folder = space.locate(root, "900001", "往期需求", target=space.today() - timedelta(days=28))
    space.append_event(space.records(folder) / "stages.jsonl", dict(时间="2026-11-20", 内容="## 已发布"))
    page = portfolio.publish_portfolio(root)
    with sync_playwright() as pw:
        browser = launch_offline_browser(pw)
        tab = browser.new_page(offline=True)
        tab.goto(page.as_uri())
        tab.locator("#scope").select_option("知识待办（全部迭代）")
        assert tab.locator('[data-row="900001"]').count() == 1
        assert "历史待补漏" in tab.locator("#detail").inner_text()
        assert "往期知识待办 1" in tab.locator("#rollover").inner_text()
        browser.close()
    page.write_text("人工修改", encoding="utf8")
    fingerprint = hashlib.sha256(page.read_bytes()).hexdigest()
    with pytest.raises(ValueError):
        portfolio.publish_portfolio(root)
    assert page.read_text(encoding="utf8") == "人工修改"
    portfolio.publish_portfolio(root, recover=fingerprint)
    assert page.read_text(encoding="utf8") != "人工修改"


def test_k07_saved_record_refresh_failure_retries_without_duplicate(tmp_path, monkeypatch, capsys):
    from tools import plan_to_html
    import json

    root = tmp_path / "workspace"
    space.locate(root, "900001", "模拟")
    runtime = tmp_path / ".runtime/reports"
    runtime.mkdir(parents=True)
    source = runtime / "candidate.json"
    source.write_text(
        json.dumps(
            dict(
                candidate_id="K01",
                revision=1,
                kind="业务规则",
                claim="审核后不能修改",
                conditions=["审核后"],
                evidence=[dict(env="test", scenario="S1", result="通过", source="execution.jsonl")],
                action="新增",
                risk="L2",
            )
        ),
        encoding="utf8",
    )
    monkeypatch.setattr(plan_to_html, "refresh", lambda *a, **k: ["模拟刷新失败"])
    args = ["record", "--id", "900001", "--input", str(source), "--json"]
    assert knowledge.main(args, root=root) == 1
    assert "已记录，工作台待刷新" in capsys.readouterr().out
    assert knowledge.main(args, root=root) == 1
    assert len(knowledge.read_events(root, "900001")) == 1


def test_round2_approved_todo_and_saved_comparison_in_offline_workbench(tmp_path):
    root = tmp_path / "workspace"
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
    knowledge.record(root, "900001", candidate)
    state = knowledge.summarize(root, "900001")
    knowledge.save_comparison(
        root, "900001", state["候选"][0], {"状态": "待人工核对", "匹配": [], "建议": "核实无覆盖后决定新增"}, ["示例"]
    )
    knowledge.review_candidate(root, "900001", "K01", 1, "通过")
    page = portfolio.publish_portfolio(root)
    with sync_playwright() as pw:
        browser = launch_offline_browser(pw)
        tab = browser.new_page(offline=True)
        tab.goto(page.as_uri())
        tab.locator("#scope").select_option("知识待办（全部迭代）")
        detail = tab.locator("#detail").inner_text()
        assert "已审核待入库" in detail and "授权入库" in detail
        assert "待人工核对" in detail and "已登记" in detail
        browser.close()
