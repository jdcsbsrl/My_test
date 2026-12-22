# -*- coding: utf-8 -*-
"""tools/plan_to_html.py 的单元测试：只验证解析与注入，不渲染浏览器。"""

import pytest

from tools.plan_to_html import PlanFormatError, build, dossier, parse_plan, render_html, task_description

SAMPLE_PLAN = """# 需求 999999 示例需求 测试计划（修订 02）

## 摘要

### 一句话结论

入口可测，字段口径缺失。

### 测什么 / 不测什么

- 测：S1、S2 两个场景。
- 不测：并发压测。
- 明确例外：按店铺页面不新增入口。

### 执行波次

| 波次 | 场景 | 这一波结束能判断什么 | 前置 | 预计 |
|---|---|---|---|---|
| A 入口核对 | S1 | 按钮齐全 | 账号 | 1h |
| B 单维度导出 | S2 | 范围正确 | 数据 | 2h |

### 主要风险

| 风险 | 影响 | 应对 | 关联 |
|---|---|---|---|
| 串店 | 结论不可用 | 两家店铺对账 | S2 |

### 待确认（阻塞项）

| # | 问题 | 阻塞场景 | 找谁确认 | 未确认时的处理 |
|---|---|---|---|---|
| 1 | 阈值未知 | S2 | 产品 | 只记录现象 |

### 工作量建议

| 环节 | 建议人时 | 依据 |
|---|---|---|
| 执行 | 3 | 两个场景 |
| 合计 | 3 | 约半天 |

### 执行前检查

- [ ] 环境：test
- [ ] 账号：导出权限

## 执行卡

### 波次 A 入口核对（1h · 判断按钮是否齐全）

#### S1 导出入口（P1 · covered）

| 项 | 内容 |
|---|---|
| 目标 | 入口齐全 |
| 前置 | 销售报表 |
| 数据 | 无 |
| 步骤 | 1. 打开页面<br>2. 记录按钮文案 |
| 通过标准 | 两个入口都在 |
| 失败即缺陷 | 少一个入口 |
| 待确认 | 无 |
| 自动化 | 按钮断言 |

### 波次 B 单维度导出（2h · 判断范围是否正确）

#### S2 按维度导出（P1 · needs_confirmation）

| 项 | 内容 |
|---|---|
| 目标 | 范围跟随条件 |
| 前置 | 有数据 |
| 数据 | 多维度值 |
| 步骤 | 1. 设条件<br>2. 导出<br>3. 对账 |
| 通过标准 | 不多不少 |
| 失败即缺陷 | 含条件外数据 |
| 待确认 | 字段口径 |
| 自动化 | 文件对账 |

## 需求与场景矩阵

| 场景 ID | 需求 ID | 证据 ID | 覆盖维度 | 优先级 | 账号/权限 | 页面入口 | 页面对象 | 数据/状态 | 步骤（摘要） | 可观察预期（摘要） | 测试方式 | 覆盖状态 | 依据状态 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| S1 | R1 | E1 | 业务规则 | P1 | 查看 | 销售报表 | 按钮 | 页面正常 | 记录文案 | 两入口齐全 | UI 断言 | covered | E1 |
| S2 | R1 | E1 | 业务对象 | P1 | 查看 | 销售报表 | 导出 | 多维度值 | 导出对账 | 范围正确 | 文件对账 | needs_confirmation | 字段待确认 |

## 七维覆盖自查

| 基础维度 | 状态 | 关联场景或不适用理由 |
|---|---|---|
| 业务规则 | covered | S1 |
| 业务对象 | covered | S2 |
| 正常场景 | covered | S1、S2 |
| 异常场景 | needs_confirmation | 未给预期 |
| 边界场景 | not_applicable | 无边界要求 |
| 回滚场景 | not_applicable | 只读 |
| 排除项 | covered | 按店铺页面 |

## 排除项和未决问题

| 项目 | 类型 | 原因与证据 | 影响 | 责任人 |
|---|---|---|---|---|
| 并发压测 | 排除 | 需求未要求 | 不在范围 | 产品 |

## 回归范围

1. 销售报表导出。
2. 共享导出链路。

## 修订记录

| 修订 | 日期 | 变更点 | 原因 |
|---|---|---|---|
| 修订 02 | 2026-12-03 | 改为执行版 | 原版宽表 |
"""


SAMPLE_TASK = """## 任务内容（粘贴到 TAPD 描述）
**负责人：**示例人员
1. 测试销售报表的两个导出入口能否打开。
2. 筛选一家店铺再导出，检查文件里有没有其他店铺的订单。

**完成标准：**
- 两个入口都能使用，导出结果只包含所选店铺的数据。
## 已测试内容（执行中追加）
示例记录
## 字段填写（不粘进描述）
工时
"""


def test_workbench_optional_brief_and_task(tmp_path):
    source = tmp_path / "需求999999_测试计划.md"
    task = tmp_path / "需求999999_TAPD任务.md"
    out = tmp_path / "board.html"
    assert parse_plan(SAMPLE_PLAN)["brief"] == []
    brief = "### 举个例子\n选甲店。\n\n|店铺|是否导出|\n|---|---|\n|乙|否|\n"
    source.write_text(SAMPLE_PLAN.replace("### 执行波次", brief + "### 执行波次"), encoding="utf-8")
    task.write_text(SAMPLE_TASK, encoding="utf-8")
    html = build(source, out, tapd_path=task).read_text(encoding="utf-8")
    assert "选甲店" in html and "是否导出" in html and "两个入口都能使用" in html
    assert "示例人员" not in html and "示例记录" not in html
    with pytest.raises(PlanFormatError, match="已存在"):
        build(source, out)
    with pytest.raises(PlanFormatError, match="编号不一致"):
        build(source, tmp_path / "other.html", tapd_path=tmp_path / "需求8888.md")
    with pytest.raises(PlanFormatError, match="修订号不一致"):
        build(source, tmp_path / "other.html", tapd_path=tmp_path / "需求999999_TAPD任务_修订02.md")
    with pytest.raises(PlanFormatError, match="任务内容"):
        task_description("## 字段填写\n负责人")


def test_parse_plan_extracts_summary_and_stats():
    plan = parse_plan(SAMPLE_PLAN)

    assert plan["conclusion"] == "入口可测，字段口径缺失。"
    assert plan["scope"]["test"] == "S1、S2 两个场景。"
    assert plan["scope"]["notTest"] == "并发压测。"
    assert plan["scope"]["exception"] == "按店铺页面不新增入口。"
    assert plan["stats"]["scenes"] == 2
    assert plan["stats"]["covered"] == 1
    assert plan["stats"]["confirm"] == 1
    assert plan["stats"]["waves"] == 2
    assert plan["stats"]["pending"] == 1
    assert plan["stats"]["hours"] == "3"
    assert plan["revision"] == "修订 02"


def test_dossier_uses_exact_id_and_preserves_history(tmp_path):
    folder = tmp_path / "20261201"
    folder.mkdir()
    for name in ("需求12A_测试计划.md", "需求12A_测试计划_修订02.md", "需求123A_测试计划.md"):
        (folder / name).write_text("历史", encoding="utf8")
    assert dossier(tmp_path, "12")["最新计划"].endswith("修订02.md")
    first = dossier(tmp_path, "12", "开发完成", "用户反馈，尚未部署")
    assert len(first["关联文件"]) == 3
    assert dossier(tmp_path, "12", "开发完成", "用户反馈，尚未部署") == first
    assert len(dossier(tmp_path, "12", "test已部署", "用户确认部署")["阶段记录"]) == 2
    with pytest.raises(PlanFormatError):
        dossier(tmp_path, "../12")


def test_revision_retains_titles_but_invalidates_changed_assertions(tmp_path):
    old = tmp_path / "需求12A_测试计划.md"
    new = tmp_path / "需求12A_测试计划_修订01.md"
    old.write_text(SAMPLE_PLAN, encoding="utf8")
    updated = SAMPLE_PLAN.replace("S1 导出入口", "S1 查看导出入口").replace("不多不少", "按订单号逐条比对")
    new.write_text(updated, encoding="utf8")
    output = build(new, tmp_path / "demo.html", previous=old)
    assert '"需重测": ["S2"]' in output.read_text(encoding="utf8")
    with pytest.raises(PlanFormatError):
        build(new, tmp_path / "other.html", previous=tmp_path / "需求123A_测试计划.md")


def test_parse_plan_extracts_cards_and_steps():
    plan = parse_plan(SAMPLE_PLAN)
    scene = plan["scenes"][0]

    assert scene["id"] == "S1"
    assert scene["title"] == "导出入口"
    assert scene["priority"] == "P1"
    assert scene["status"] == "covered"
    assert scene["wave"] == "A"
    assert scene["fields"]["步骤"] == ["打开页面", "记录按钮文案"]
    assert scene["fields"]["通过标准"] == "两个入口都在"

    assert [wave["key"] for wave in plan["waves"]] == ["A", "B"]
    assert plan["waves"][1]["meta"] == "2h · 判断范围是否正确"


def test_parse_plan_rejects_missing_sections():
    with pytest.raises(PlanFormatError, match="执行卡"):
        parse_plan("# 只有标题的测试计划\n")


def test_parse_plan_rejects_card_without_table():
    head, rest = SAMPLE_PLAN.split("#### S1", 1)
    _, tail = rest.split("### 波次 B", 1)
    broken = head + "#### S1 无表格场景（P1 · covered）\n\n### 波次 B" + tail

    with pytest.raises(PlanFormatError, match="执行卡"):
        parse_plan(broken)


def test_render_html_injects_payload_without_placeholder():
    plan = parse_plan(SAMPLE_PLAN)
    html = render_html(plan, "<html><script>var PLAN = __PLAN_DATA__;</script></html>")

    assert "__PLAN_DATA__" not in html
    assert '"S1"' in html
    assert "导出入口" in html


def test_render_html_escapes_closing_script_tag():
    plan = parse_plan(SAMPLE_PLAN)
    plan["conclusion"] = "</script><b>注入</b>"
    html = render_html(plan, "<script>var PLAN = __PLAN_DATA__;</script>")

    assert "</script><b>" not in html
    assert "<\\/script>" in html


def test_render_html_requires_placeholder():
    with pytest.raises(PlanFormatError, match="__PLAN_DATA__"):
        render_html({"title": "x"}, "<html></html>")


def test_signature_tracks_rule_not_automation():
    from tools.plan_to_html import scenario_signature

    def signature(**fields):
        return scenario_signature({"status": "可执行", "fields": fields})

    assert signature(规则编号="R1") == signature(业务规则="R1")
    assert signature(规则编号="R1") != signature(规则编号="R2")
    assert signature(规则编号="R1") == signature(规则编号="R1", 自动化候选="文件对账")


def test_history_recovery_and_defect_scope(tmp_path):
    root = tmp_path / "workspace"
    folder = root / "20261214"
    folder.mkdir(parents=True)
    plan = folder / "需求12订单_测试计划.md"
    plan.write_text(SAMPLE_PLAN, encoding="utf8")
    reports = tmp_path / ".runtime/reports"
    reports.mkdir(parents=True)
    name = "requirement_12_sample.json"
    (reports / name).write_text("{}")
    (reports / "requirement_123_sample.json").touch()

    def record(day, sid, state, bug="", env="test", close=False):
        row = dict(场景=sid, 结果=state, 方式="自动化", 摘要="模拟", 依据=[name], 缺陷=bug)
        if close:
            row.update(方式="用户确认", 来源="模拟确认", 日期="2026-12-13", 范围="S2", 缺陷关闭="是")
        batch = dict(需求="12", 时间=f"2026-12-{day} 09:00:00", 环境=env, 轮次="模拟", 明细=[row])
        return dossier(root, "12", batch=batch)["测试档案"]

    record(10, "S1", "通过")
    record(11, "S2", "失败", "BUG1")
    record(11, "S2", "失败", "BUG1")
    with pytest.raises(PlanFormatError):
        record(12, "S2", "通过", "BUG1", "uat", close=True)
    result = record(12, "S2", "通过", "BUG1")
    assert result["未关闭"] == 1 and len(result["历史"]) == 3
    assert result["累计"]["test"]["待核"] == ["S2"]
    result = record(13, "S2", "通过", "BUG1", close=True)
    assert result["未关闭"] == 0
    record(14, "S2", "通过")
    result = record(15, "S2", "通过", env="uat")
    assert not result["累计"]["test"]["待核"]
    assert not result["累计"]["uat"]["待核"]
    assert not result["新增或变更报告"]
    plan.write_text(SAMPLE_PLAN.replace("不多不少", "数量一致"), encoding="utf8")
    (reports / name).write_text("changed")
    result = dossier(root, "12")["测试档案"]
    assert result["新增或变更报告"] == [name]
    for env in ("test", "uat"):
        assert result["累计"][env]["待核"] == ["S2"]
    with pytest.raises(PlanFormatError):
        record(15, "S999", "通过")


def test_delivery_archive_excludes_raw_fields():
    from tools.report_generator import delivery_batch, PROJECT_ROOT

    row = dict(状态="缺陷", 缺陷编号="B1", 方式="自动化", 归档摘要="脱敏", 观察="原始明细")
    data = dict(需求="12", 环境="TEST", 时间="2026-12-14 10:00:00", 轮次="首轮", 结果={"S1": row})
    result = delivery_batch(data, PROJECT_ROOT / ".runtime/reports/requirement_12_demo.json")
    assert result["明细"][0]["结果"] == "失败" and "原始明细" not in str(result)


@pytest.mark.parametrize("expected", [0, 1, 2])
def test_delivery_archive_then_restore_offline(tmp_path, monkeypatch, capsys, expected):
    import json
    import sys
    from tools import report_generator as report

    folder = tmp_path / "workspace/20261214"
    folder.mkdir(parents=True)
    (folder / "需求12_测试计划.md").write_text(SAMPLE_PLAN, encoding="utf8")
    path = tmp_path / ".runtime/reports/requirement_12_run.json"
    path.parent.mkdir(parents=True)
    data = dict(
        需求="12",
        环境="TEST",
        时间="2026-12-14 10:00:00",
        轮次="首轮",
        角色="模拟",
        范围="入口",
        周期与样本="模拟",
        验收建议="有条件通过",
        风险="尚有未测",
        用户待办="无",
        数据变更与清理="只读",
        计划={"S1": "关键"},
        结果={
            "S1": dict(
                状态="通过",
                方式="自动化",
                观察="敏感原文",
                证据="本地",
                预期结果="两个入口",
                预期依据="模拟需求",
                归档摘要="两个入口均可见",
            )
        },
    )
    path.write_text(json.dumps(data), encoding="utf8")
    monkeypatch.setattr(report, "PROJECT_ROOT", tmp_path)
    manual = dict(data["结果"]["S1"], 方式="人工", 日期="2026-02-30", 来源="手测", 范围="入口")
    audit = report.audit_delivery(dict(data, 结果={"S1": manual}), archive=True)
    assert not audit.passed and "日期" in str(audit.to_dict())
    monkeypatch.setattr(sys, "argv", ["report_generator", "--check-delivery", str(path), "--archive"])
    from tools import plan_to_html as cli, test_portfolio

    monkeypatch.setattr(cli, "PROJECT_ROOT", tmp_path)
    if expected == 0:
        invalid = dict(data, 轮次="")
        path.write_text(json.dumps(invalid), encoding="utf8")
        assert report.main() == 2
        assert not json.loads(capsys.readouterr().out)["记录已保存"]
        assert not list(folder.parent.rglob("execution.jsonl"))
        path.write_text(json.dumps(data), encoding="utf8")
    with monkeypatch.context() as faults:
        if expected == 1:
            (tmp_path / "workspace/个人测试工作台.html").write_bytes(b"manual")
        if expected == 2:

            def crash(*args, **kwargs):
                raise KeyError("mock template")

            faults.setattr(test_portfolio, "publish_portfolio", crash)
        assert report.main() == expected
        output = json.loads(capsys.readouterr().out)
        assert output["记录已保存"] and output["exit_code"] == expected
        assert bool(output["warnings"]) == bool(expected)
        if expected == 0:
            assert report.main() == 0
            replay = json.loads(capsys.readouterr().out)
            assert replay["记录已保存"] and replay["exit_code"] == 0
            assert len(dossier(tmp_path / "workspace", "12")["测试档案"]["历史"]) == 1
    if expected:
        personal = tmp_path / "workspace/个人测试工作台.html"
        if expected == 1:
            sha = cli.space.publication_status(personal.parent, personal.name)["当前指纹"]
            test_portfolio.publish_portfolio(personal.parent, recover=sha)
        assert cli.main(["--resume", "12", "--refresh"]) == 0
    result = dossier(tmp_path / "workspace", "12")["测试档案"]
    assert len(result["历史"]) == 1
    assert result["累计"]["test"]["已通过"] == ["S1"]
    assert "敏感原文" not in str(result)
    assert result["累计"]["uat"]["通过"] == 0
    assert result["新增或变更报告"] == []


def test_fixed_workspace_history_and_iterations(tmp_path):
    from datetime import date
    from tools import requirement_space as space
    from tools.plan_to_html import publish_plan
    from tools.test_portfolio import portfolio

    assert space.period(date(2026, 12, 15)) == (date(2026, 12, 2), date(2026, 12, 15))
    assert space.period(date(2026, 12, 16)) == (date(2026, 12, 16), date(2026, 12, 29))
    root = tmp_path / "workspace"
    plan = tmp_path / "需求12_测试计划.md"
    plan.write_text(SAMPLE_PLAN, encoding="utf8")
    page = publish_plan(root, "12", "测试订单", plan)
    assert page.exists() and (root / "个人测试工作台.html").exists()
    assert not list(root.rglob("*.xlsx"))
    plan.write_text(SAMPLE_PLAN.replace("按钮断言", "接口断言"), encoding="utf8")
    assert publish_plan(root, "12", "改名", plan) == page
    assert '"自动化复核": ["S1"]' in page.read_text(encoding="utf8")
    assert len(list(page.parent.glob("历史版本/*/测试计划.md"))) == 1
    dossier(root, "12", "待复测", "开发反馈")
    row = portfolio(root, tmp_path / "none")[0]
    row["first"] = "20261202"
    space.classify(row, date(2026, 12, 16))
    assert row["carry"] and row["group"] == "优先测试"
    row["stage"] = "已发布"
    space.classify(row, date(2026, 12, 16))
    assert not row["carry"] and row["group"] == "历史"
    (page.parent / "测试计划.md").write_text("手动修改", encoding="utf8")
    with pytest.raises(ValueError, match="保留外部修改"):
        publish_plan(root, "12", "测试订单", plan)


def test_auto_previous_and_arg_conflict(tmp_path):
    from tools.plan_to_html import main

    old = tmp_path / "需求12A_测试计划.md"
    new = tmp_path / "需求12A_测试计划_修订01.md"
    old.write_text(SAMPLE_PLAN, encoding="utf8")
    new.write_text(SAMPLE_PLAN.replace("按钮断言", "接口断言"), encoding="utf8")
    assert '"自动化复核": ["S1"]' in build(new, tmp_path / "page.html").read_text(encoding="utf8")
    with pytest.raises(SystemExit):
        main(["--resume", "12", "--out", "x"])


def test_archive_nested_manual_and_baseline(tmp_path):
    root = tmp_path / "workspace"
    folder = root / "20261214"
    folder.mkdir(parents=True)
    (folder / "需求12_测试计划.md").write_text(SAMPLE_PLAN, encoding="utf8")
    reports = tmp_path / ".runtime/reports/registered/run"
    reports.mkdir(parents=True)
    for name in ("requirement_12_run.json", "req12_old.log", "req123_other.json"):
        (reports / name).touch()
    row = dict(
        场景="S1",
        结果="通过",
        方式="用户确认",
        摘要="已确认",
        依据=["registered/run/requirement_12_run.json"],
        来源="聊天",
        日期="2026-12-14",
        范围="入口",
    )
    batch = dict(需求="12", 环境=" TEST ", 时间="2026-12-14 10:00:00", 轮次="人工", 明细=[row])
    result = dossier(root, "12", batch=batch)["测试档案"]
    assert result["基线盘点"] == 2 and result["基线未关联"] == 1
    assert result["累计"]["test"]["场景"]["S1"]["来源"] == "聊天"
    with pytest.raises(PlanFormatError, match="人工"):
        dossier(root, "12", batch=dict(batch, 轮次="其他"))


def test_archive_rejects_missing_fields_before_print(tmp_path, monkeypatch, capsys):
    import json
    import sys
    from tools import report_generator as report

    path = tmp_path / "data.json"
    data = dict(
        环境="test",
        角色="模拟",
        范围="入口",
        周期与样本="模拟",
        验收建议="不建议通过",
        风险="有",
        用户待办="无",
        数据变更与清理="只读",
        计划={"S1": "关键"},
        结果={"S1": dict.fromkeys(("观察 证据 " + report._DELIVERY_FIELDS["缺陷"]).split(), "说明")},
    )
    data["结果"]["S1"]["状态"] = "缺陷"
    assert report.audit_delivery(data).passed
    path.write_text(json.dumps(data), encoding="utf8")
    monkeypatch.setattr(sys, "argv", ["report_generator", "--check-delivery", str(path), "--archive"])
    assert report.main() == 2
    output = json.loads(capsys.readouterr().out)
    assert not output["passed"] and "缺陷编号" in str(output) and "归档摘要" in str(output)


@pytest.mark.parametrize("build,review", [("A", False), ("B", True), ("", True)])
def test_legacy_and_build_history(tmp_path, build, review):
    import hashlib
    import json
    from tools import requirement_history as rh

    root = tmp_path / "workspace"
    folder = root / "20261214"
    folder.mkdir(parents=True)
    (folder / "需求12_测试计划.md").write_text(SAMPLE_PLAN, encoding="utf8")
    report = tmp_path / ".runtime/reports/requirement_12_old.json"
    report.parent.mkdir(parents=True)
    report.touch()

    def event(day, state, bug, version):
        row = dict(场景="S1", 结果=state, 方式="自动化", 摘要="模拟", 依据=[report.name], 缺陷=bug)
        return dict(需求="12", 环境="test", 时间=f"2026-12-{day} 09:00:00", 轮次="模拟", 构建版本=version, 明细=[row])

    first = event(10, "失败", "B1", "A")
    sig = {x["id"]: x["signature"] for x in parse_plan(SAMPLE_PLAN)["scenes"]}
    key = hashlib.sha256(json.dumps([first, sig], sort_keys=True).encode()).hexdigest()
    archive = dict(版本=1, 批次=first, 标识=key, 指纹=sig, 报告标记=rh.inventory(root, "12"))
    (folder / "需求12_测试档案_01.json").write_text(json.dumps(archive), encoding="utf8")
    saved = dossier(root, "12")["测试档案"]
    assert not saved["新增或变更报告"] and saved["基线未关联"] == 0
    full = event(11, "通过", "", "A")
    full["环境"] = " TEST "
    dossier(root, "12", batch=full)
    assert full["环境"] == " TEST "
    closure = event(12, "通过", "B1", build)
    closure["明细"][0].update(方式="用户确认", 来源="模拟确认", 日期="2026-12-12", 范围="S1", 缺陷关闭="是")
    saved = dossier(root, "12", batch=closure)["测试档案"]
    assert ("S1" in saved["累计"]["test"]["待核"]) == review
    log = next(root.rglob("execution.jsonl"))
    rows = log.read_text(encoding="utf8").splitlines()
    data = json.loads(rows[-1])
    data["报告标记"] = {}
    log.write_text(rows[0] + "\n" + json.dumps(data) + "\n", encoding="utf8")
    assert "报告标记" in dossier(root, "12")["测试档案"]["状态"]


def test_interrupted_publish_and_conflict(tmp_path, monkeypatch):
    from tools import requirement_space as space

    name = "需求工作台.html"
    path = space.publish(tmp_path, name, b"old")
    save = space._save

    def crash(manifest, index):
        if not index["_pending"]:
            raise OSError("interrupt")
        save(manifest, index)

    with monkeypatch.context() as ctx:
        ctx.setattr(space, "_save", crash)
        with pytest.raises(OSError):
            space.publish(tmp_path, name, b"new")
    assert "中断" in space.publication_status(tmp_path, name)["状态"]
    space.publish(tmp_path, name, b"new")
    path.write_bytes(b"manual")
    with pytest.raises(ValueError):
        space.publish(tmp_path, name, b"next")
    sha = space.publication_status(tmp_path, name)["当前指纹"]
    space.publish(tmp_path, name, b"next", recover=sha)
    assert any(x.read_bytes() == b"manual" for x in (tmp_path / "历史版本").rglob(name))


def test_saved_stage_survives_refresh_conflict(tmp_path, monkeypatch):
    from tools import plan_to_html as plan

    root = tmp_path / "workspace"
    root.mkdir()
    src = tmp_path / "plan.md"
    src.write_text(SAMPLE_PLAN, encoding="utf8")
    monkeypatch.setattr(plan, "PROJECT_ROOT", tmp_path)
    page = plan.publish_plan(root, "12", "测试", src)
    page.write_bytes(b"manual")
    result = dossier(root, "12", "待复测", "说明")
    assert result["记录已保存"] and result["工作台待刷新"]
    assert page.read_bytes() == b"manual"
    assert len(dossier(root, "12")["阶段记录"]) == 1


def test_sqlite_lock_is_readable(tmp_path, monkeypatch):
    import sqlite3
    from tools import requirement_space as space

    def fail(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(sqlite3, "connect", fail)
    with pytest.raises(ValueError):
        with space.writer(tmp_path):
            pytest.fail("lock not held")


def test_doc_links_ignore_examples():
    from tools.doc_consistency_checker import markdown_links

    text = "[real](real.md#top) `[inline](fake.md)`\n~~~md\n[x](missing)\n~~~\n<!-- [x](missing) -->"
    assert list(markdown_links(text)) == ["real.md"]


def test_nonblocking_index_warning(monkeypatch, capsys):
    import json
    import sys
    from tools import doc_consistency_checker as checker

    monkeypatch.setattr(sys, "argv", ["audit", "--json", "--blocking-only", "--check-index"])
    monkeypatch.setattr(checker.subprocess, "check_output", lambda *args, **kw: b"")
    monkeypatch.setattr(checker.DocConsistencyChecker, "run", lambda self: dict(exit_code=1))
    assert checker.main() == 0
    out = json.loads(capsys.readouterr().out)
    assert out["exit_code"] == 0 and out["audit_exit_code"] == 1
    assert out["index_check"]["status"] == "skipped_no_staged_changes"


@pytest.fixture
def board_cli(tmp_path, monkeypatch):
    from tools import plan_to_html as cli

    monkeypatch.setattr(cli, "PROJECT_ROOT", tmp_path)
    root = tmp_path / "workspace"
    root.mkdir()
    src = tmp_path / "plan.md"
    src.write_text(SAMPLE_PLAN, encoding="utf8")
    page = cli.publish_plan(root, "12", "模拟", src)
    return cli, root, src, page


def test_cli_files_and_recover(board_cli, capsys):
    import json

    cli, root, src, page = board_cli

    def run(*args):
        return cli.main(["--resume", "12", *args])

    assert run("--check") == 0
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 5
    assert any("测试用例.xlsx" in r["文件"] and r["状态"] == "尚未生成" for r in rows)
    page.write_bytes(b"manual")
    assert run("--check") == 1
    sha = next(r["当前指纹"] for r in json.loads(capsys.readouterr().out) if r["文件"] == str(page))
    assert run("--refresh") == 2
    assert run("--refresh", "--recover", "wrong") == 2
    assert page.read_bytes() == b"manual"
    assert run("--refresh", "--recover", sha) == 0
    assert any(p.read_bytes() == b"manual" for p in (page.parent / "历史版本").rglob(page.name))
    assert run("--check") == 0
    assert not dossier(root, "12")["阶段记录"]
    (page.parent / "测试计划.md").write_bytes(b"changed")
    assert run("--check") == 1
    assert run("--refresh", "--recover", sha) == 2
    assert (page.parent / "测试计划.md").read_bytes() == b"changed"


def test_cli_saved_with_warning(board_cli, capsys):
    import json

    cli, root, src, page = board_cli
    (root / "个人测试工作台.html").write_bytes(b"manual")
    assert cli.main(["--plan", str(src), "--publish", "12"]) == 1
    assert json.loads(capsys.readouterr().out)["计划已保存"]
    assert cli.main(["--resume", "12", "--stage", "待复测", "--note", "修复"]) == 1
    assert json.loads(capsys.readouterr().out)["记录已保存"]
    assert len(dossier(root, "12")["阶段记录"]) == 1
    assert cli.main(["--resume", "12", "--refresh"]) == 2


def test_cli_internal_fault_keeps_stage(board_cli, monkeypatch, capsys):
    from tools import test_portfolio

    cli, root, src, page = board_cli

    def crash(*args, **kwargs):
        raise KeyError("template field")

    monkeypatch.setattr(test_portfolio, "publish_portfolio", crash)
    assert cli.main(["--resume", "12", "--stage", "待复测", "--note", "修复"]) == 2
    output = capsys.readouterr()
    assert "内部异常" in output.out and "Traceback" in output.err
    assert len(dossier(root, "12")["阶段记录"]) == 1


def test_cli_record_one_report_scan(board_cli, monkeypatch, capsys):
    from pathlib import Path
    import json

    cli, root, src, page = board_cli
    reports = root.parent / ".runtime/reports"
    reports.mkdir(parents=True)

    def batch(number):
        report = reports / f"requirement_{number}_a.json"
        report.touch()
        return dict(
            需求=number,
            环境="test",
            时间="2026-12-14 08:00:00",
            轮次="模拟",
            明细=[dict(场景="S1", 方式="自动化", 摘要="模拟", 结果="通过", 依据=[report.name])],
        )

    cli.publish_plan(root, "123", "另一个", src)
    dossier(root, "123", batch=batch("123"))
    path = reports.parent / "record.json"
    path.write_text(json.dumps(batch("12")), encoding="utf8")
    (root / "个人测试工作台.html").write_bytes(b"manual")
    scans = []
    original = Path.rglob

    def track(self, *args, **kw):
        if self == reports:
            scans.append(self)
        return original(self, *args, **kw)

    monkeypatch.setattr(Path, "rglob", track)
    assert cli.main(["--resume", "12", "--record", str(path), "--summary"]) == 1
    assert scans == [reports]
    data = json.loads(capsys.readouterr().out)
    assert data["记录已保存"] and not data["新增或变更报告"]
    (reports / "req12_new.json").touch()
    saved = dossier(root, "12")["测试档案"]
    assert len(saved["历史"]) == 1 and saved["新增或变更报告"] == ["req12_new.json"]


def test_personal_check_and_recovery(board_cli, monkeypatch, capsys):
    import sys
    import json
    from tools import test_portfolio as portfolio

    cli, root, src, page = board_cli
    monkeypatch.setattr(portfolio, "ROOT", root.parent)
    personal = root / "个人测试工作台.html"
    personal.write_bytes(b"manual")
    monkeypatch.setattr(sys, "argv", ["portfolio", "--check"])
    with pytest.raises(SystemExit) as exc:
        portfolio.main()
    assert exc.value.code == 1
    sha = json.loads(capsys.readouterr().out)["当前指纹"]
    monkeypatch.setattr(sys, "argv", ["portfolio", "--refresh", "--recover", sha])
    portfolio.main()
    assert personal.read_bytes() != b"manual"
    assert any(p.read_bytes() == b"manual" for p in (root / "历史版本").rglob(personal.name))


def test_case_cli_internal_failure(monkeypatch, capsys):
    import sys
    from tools import case_generator_cli as cases

    def crash(*args, **kwargs):
        raise RuntimeError("mock generation")

    monkeypatch.setattr(cases, "generate_case", crash)
    monkeypatch.setattr(sys, "argv", ["cases", "generate", "-m", "模拟", "-f", "查询", "--requirement", "查询订单"])
    assert cases.main() == 2
    assert "RuntimeError" in capsys.readouterr().err


def test_sprint_assignment(tmp_path, monkeypatch):
    from datetime import date
    from tools import plan_to_html as cli, requirement_space as space
    from tools.test_portfolio import portfolio
    from modules.trae_test.utils.workspace_manager import WorkspaceManager

    monkeypatch.setattr(cli, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(space, "today", lambda: date(2026, 12, 15))
    root = tmp_path / "workspace"
    plan = tmp_path / "src.md"
    plan.write_text(SAMPLE_PLAN, encoding="utf8")
    page = cli.publish_plan(root, "12", "订单", plan, iteration="2027-01-01")
    folder = root / "需求/2026/20261230-20270112/12_订单"
    assert page.parent == folder
    assert cli.main(["--resume", "12", "--iteration", "下期"]) == 0
    assert space.locate(root, "12") == folder
    row = portfolio(root, tmp_path / "none")[0]
    assert row["target"] == "2026-12-16" and row["origin"] == "2026-12-30"
    x = folder / "测试用例.xlsx"
    x.touch()
    assert WorkspaceManager(str(tmp_path)).validate_file_path(str(x))[0]
    old = root / "需求/2025/13_原稿"
    old.mkdir(parents=True)
    assert space.locate(root, "13", "新名") == old
    (root / "需求/2025/12_重复").mkdir()
    with pytest.raises(ValueError, match="多个目录"):
        space.locate(root, "12")


def test_legacy_explore_and_schedule(tmp_path, monkeypatch, capsys):
    import json
    from tools import plan_to_html as cli, test_portfolio as tp
    from modules.trae_test.utils.knowledge_retriever import KnowledgeRetriever

    monkeypatch.setattr(cli, "PROJECT_ROOT", tmp_path)
    root = tmp_path / "workspace"
    old = root / "20261203"
    old.mkdir(parents=True)
    plan = old / "需求56_测试计划.md"
    plan.write_text(SAMPLE_PLAN, encoding="utf8")
    monkeypatch.setattr(KnowledgeRetriever, "__init__", lambda self, *, read_only: None)
    monkeypatch.setattr(
        KnowledgeRetriever,
        "search_business_rules",
        lambda self, q: [dict(file_title="模拟", rule="POD 按钮", lifecycle_status="legacy")],
    )
    assert cli.main(["--resume", "56", "--explore", "销售店铺", "--lookup"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert "按钮" in data["检索线索"]
    assert data["明确例外复核"] == ["明确例外：按店铺页面不新增入口。"]
    assert not any("明确例外" in item for item in data["原稿排除线索"])
    assert any("并发压测 | 排除" in x for x in data["原稿排除线索"])
    assert all("类型" not in x for x in data["原稿排除线索"])
    assert cli.main(["--resume", "56", "--iteration", "2026-12-16"]) == 0
    assert tp.portfolio(root, tmp_path / "none")[0]["target"] == "2026-12-16"
    assert plan.read_text(encoding="utf8") == SAMPLE_PLAN
    assert not list(root.rglob("测试计划.md"))


def test_report_releases_and_duplicate(tmp_path, monkeypatch, capsys):
    import sys
    import json
    from tools import test_portfolio as tp, requirement_space as space

    monkeypatch.setattr(tp, "ROOT", tmp_path)
    root = tmp_path / "workspace"
    old = root / "20261202"
    old.mkdir(parents=True)
    (old / "需求12_阶段记录_20261202.md").write_text("## 已发布", encoding="utf8")
    folder = space.locate(root, "12", "测试", target=space.iteration("2026-12-02"))
    for day, stage in [("2026-12-18", "已发布"), ("2026-12-20", "待复测")]:
        space.append_event(space.records(folder) / "stages.jsonl", dict(时间=day, 内容="## " + stage))
    for year in ("2025", "2026"):
        (root / "需求" / year / "13_重复").mkdir(parents=True)
    for day in ("2026-12-02", "2026-12-16"):
        monkeypatch.setattr(sys, "argv", ["portfolio", "--report", day])
        tp.main()
        data = json.loads(capsys.readouterr().out)
        assert data["发布"] == ["12"] and data["需求"][0]["最新阶段"] == "待复测"
        assert data["首次发布"] == (["12"] if day == "2026-12-02" else [])
        assert "13" not in data["新增"] and "13" in data["需核实"] and data["归属待核实"][0]["编号"] == "13"


@pytest.mark.parametrize("placeholder", [False, True])
def test_legacy_title_report(tmp_path, monkeypatch, capsys, placeholder):
    import json
    import sys
    from tools import plan_to_html as cli, test_portfolio as tp

    root = tmp_path / "workspace"
    old = root / "20261203"
    old.mkdir(parents=True)
    plan = old / "需求56_销售店铺_POD获取_开头的属性_测试计划_修订02.md"
    plan.write_text(SAMPLE_PLAN, encoding="utf8")
    if placeholder:
        (root / "需求/2026/56_历史需求").mkdir(parents=True)
    monkeypatch.setattr(cli, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(tp, "ROOT", tmp_path)
    for _ in range(2):
        assert cli.main(["--resume", "56", "--iteration", "2026-12-16"]) == 0
    capsys.readouterr()
    monkeypatch.setattr(sys, "argv", ["portfolio", "--report", "2026-12-16"])
    tp.main()
    title = "销售店铺_POD获取_开头的属性"
    assert json.loads(capsys.readouterr().out)["需求"][0]["名称"] == title
    assert tp.portfolio(root, tmp_path / "none")[0]["title"] == title
    assert cli.space.locate(root, "56").name == "56_" + ("历史需求" if placeholder else title)
    assert plan.read_text(encoding="utf8") == SAMPLE_PLAN
    assert cli.space.plan_title(plan, "999999") == "示例需求"


@pytest.mark.parametrize("content", [None, "{", "{}", '{"files":null}'])
def test_lookup_read_only_failure(tmp_path, monkeypatch, capsys, content):
    import json
    from tools import plan_to_html as cli
    from modules.trae_test.utils.path_utils import PathManager
    from modules.trae_test.utils.metadata_manager import MetadataManager

    kb = tmp_path / "isolated"
    monkeypatch.setattr(PathManager, "_kb_base_dir", str(kb))
    monkeypatch.setattr(cli, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(MetadataManager, "scan_and_register_all", lambda *a, **kw: pytest.fail("unexpected rebuild"))
    path = kb / "metadata/file_registry.json"
    if content is not None:
        path.parent.mkdir(parents=True)
        path.write_text(content, encoding="utf8")
    before = {x: x.stat().st_mtime_ns for x in tmp_path.rglob("*")}
    assert cli.main(["--resume", "56", "--explore", "POD", "--lookup"]) == 1
    output = json.loads(capsys.readouterr().out)
    assert output["检索异常"] and output["调查方向"]
    assert {x: x.stat().st_mtime_ns for x in tmp_path.rglob("*")} == before


def test_read_only_registry_reload(tmp_path, monkeypatch):
    from modules.trae_test.utils.path_utils import PathManager
    from modules.trae_test.utils.knowledge_retriever import KnowledgeRetriever
    from modules.trae_test.utils.metadata_manager import MetadataManager

    monkeypatch.setattr(PathManager, "_kb_base_dir", str(tmp_path))
    path = tmp_path / "metadata/file_registry.json"
    path.parent.mkdir()
    path.write_text('{"files":{},"tags":{}}', encoding="utf8")
    stamp = path.stat().st_mtime_ns
    kb = KnowledgeRetriever(read_only=True)
    kb.refresh_registry()
    assert kb.list_available_files() == []
    for action in (kb.add_file, kb.update_file):
        with pytest.raises(PermissionError):
            action("sample")
    assert path.stat().st_mtime_ns == stamp and not (tmp_path / "data").exists()
    path.rename(path.with_suffix(".offline"))
    calls = []
    monkeypatch.setattr(MetadataManager, "scan_and_register_all", lambda *a: calls.append(1))
    with pytest.raises(FileNotFoundError):
        kb.refresh_registry()
    assert not calls
    with pytest.raises(FileNotFoundError):
        KnowledgeRetriever()
    with pytest.raises(ValueError, match="初始化失败"):
        KnowledgeRetriever(read_only=False)
    assert calls == [1]


def test_invalid_period_isolated(tmp_path, monkeypatch, capsys):
    import sys
    import json
    from tools import test_portfolio as tp, requirement_space as space

    monkeypatch.setattr(tp, "ROOT", tmp_path)
    root = tmp_path / "workspace"
    space.locate(root, "12", "正常", target=space.iteration("2026-12-02"))
    bad = root / "需求/2026/20261202-20261216/13_订单"
    bad.mkdir(parents=True)
    tp.publish_portfolio(root)
    monkeypatch.setattr(sys, "argv", ["portfolio", "--report", "2026-12-02"])
    tp.main()
    data = json.loads(capsys.readouterr().out)
    assert data["归属待核实"][0]["编号"] == "13"
    assert data["新增"] == ["12"]
    with pytest.raises(ValueError):
        space.locate(root, "13", "订单")
    assert not list(bad.iterdir())
