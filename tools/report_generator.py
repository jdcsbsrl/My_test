#!/usr/bin/env python3
"""
测试报告生成工具
生成可视化的测试报告
"""

import json
import sys
import argparse
from datetime import datetime
from html import escape
from pathlib import Path

PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


class TestReportGenerator:
    def __init__(self):
        self.results = []
        self.start_time = datetime.now()
        self.end_time = None
        self.planned_count = 0

    @property
    def exit_code(self) -> int:
        if any(r["status"] == "FAIL" for r in self.results):
            return 1
        if not self.results or len(self.results) < self.planned_count:
            return 2
        return 2 if any(r["status"] != "PASS" for r in self.results) else 0

    def summary(self) -> dict:
        decision = getattr(self, "release_decision", None)
        conclusion = (
            {
                "READY_FOR_DELIVERY": "可交付",
                "BLOCKED": "阻断",
                "REQUIRES_REVIEW": "需要复核",
                "INCOMPLETE": "验证不完整",
            }.get(decision.get("status"), "未判定")
            if isinstance(decision, dict)
            else {0: "通过", 1: "失败", 2: "验证不完整"}[self.exit_code]
        )
        return {
            "total": len(self.results),
            "planned": max(self.planned_count, len(self.results)),
            "executed": sum(r["status"] in {"PASS", "FAIL"} for r in self.results),
            "passed": sum(r["status"] == "PASS" for r in self.results),
            "failed": sum(r["status"] == "FAIL" for r in self.results),
            "skipped": sum(r["status"] == "SKIP" for r in self.results),
            "blocked": sum(r["status"] == "BLOCKED" for r in self.results),
            "conclusion": conclusion,
            "release_decision": decision,
        }

    def add_test_result(self, test_name: str, status: str, message: str = "", duration: float = 0):
        if status not in {"PASS", "FAIL", "SKIP", "BLOCKED"}:
            raise ValueError("Unknown test status")
        self.results.append(
            {
                "test_name": test_name,
                "status": status,
                "message": message,
                "duration": duration,
                "timestamp": datetime.now().isoformat(),
            }
        )

    def generate_html_report(self, output_path: str = None) -> str:
        self.end_time = datetime.now()
        duration = (self.end_time - self.start_time).total_seconds()

        passed = sum(1 for r in self.results if r["status"] == "PASS")
        failed = sum(1 for r in self.results if r["status"] == "FAIL")
        skipped = sum(1 for r in self.results if r["status"] == "SKIP")

        html_content = f"""
<!DOCTYPE html>
<html lang="zh-CN">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>test_erp 回归测试报告</title>
    <style>
        * {{ margin: 0; padding: 0; box-sizing: border-box; }}
        body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
            padding: 20px;
            background: #f5f5f5;
            }}
        .container {{ max-width: 1200px;
            margin: 0 auto;
            background: white;
            border-radius: 12px;
            box-shadow: 0 4px 20px rgba(0,0,0,0.1);
            overflow: hidden;
            }}
        .header {{ background: linear-gradient(135deg, #667eea 0%, #764ba2 100%); color: white; padding: 30px; }}
        .header h1 {{ font-size: 28px; margin-bottom: 10px; }}
        .header p {{ opacity: 0.9; }}
        .summary {{ display: grid;
            grid-template-columns: repeat(4, 1fr);
            gap: 20px;
            padding: 30px;
            background: #f8f9fa;
            }}
        .summary-card {{ text-align: center;
            padding: 20px;
            background: white;
            border-radius: 8px;
            box-shadow: 0 2px 8px rgba(0,0,0,0.05);
            }}
        .summary-card .number {{ font-size: 36px; font-weight: bold; }}
        .summary-card.pass {{ color: #10b981; }}
        .summary-card.fail {{ color: #ef4444; }}
        .summary-card.skip {{ color: #f59e0b; }}
        .summary-card.total {{ color: #6366f1; }}
        .summary-card .label {{ font-size: 14px; opacity: 0.7; margin-top: 5px; }}
        .results {{ padding: 30px; }}
        .results h2 {{ font-size: 20px; margin-bottom: 20px; color: #374151; }}
        .test-row {{ display: flex;
            align-items: center;
            padding: 15px;
            border-bottom: 1px solid #e5e7eb;
            transition: background 0.2s;
            }}
        .test-row:hover {{ background: #f9fafb; }}
        .test-row:last-child {{ border-bottom: none; }}
        .status-badge {{ width: 10px; height: 10px; border-radius: 50%; margin-right: 15px; }}
        .status-badge.pass {{ background: #10b981; }}
        .status-badge.fail {{ background: #ef4444; }}
        .status-badge.skip {{ background: #f59e0b; }}
        .test-name {{ flex: 1; font-weight: 500; color: #374151; }}
        .test-message {{ flex: 1; color: #6b7280; font-size: 14px; }}
        .test-duration {{ color: #9ca3af; font-size: 14px; }}
        .footer {{ padding: 20px; text-align: center; color: #9ca3af; font-size: 14px; background: #f8f9fa; }}
        .chart-container {{ padding: 30px; background: white; }}
        .chart-bar {{ display: flex; align-items: flex-end; height: 100px; gap: 20px; }}
        .chart-item {{ flex: 1; display: flex; flex-direction: column; align-items: center; }}
        .chart-bar-inner {{ width: 100%; border-radius: 4px 4px 0 0; transition: height 0.5s; }}
        .chart-label {{ margin-top: 8px; font-size: 12px; color: #6b7280; }}
    </style>
</head>
<body>
    <div class="container">
        <div class="header">
            <h1>test_erp 回归测试报告</h1>
            <p>结论: {self.summary()['conclusion']}
                | 计划: {self.summary()['planned']}
                | 实际执行: {self.summary()['executed']}
                | 环境/数据阻断: {self.summary()['blocked']}</p>
            <p>生成时间: {self.end_time.strftime('%Y-%m-%d %H:%M:%S')} | 执行时长: {duration:.2f} 秒</p>
        </div>

        <div class="summary">
            <div class="summary-card total">
                <div class="number">{len(self.results)}</div>
                <div class="label">总测试数</div>
            </div>
            <div class="summary-card pass">
                <div class="number">{passed}</div>
                <div class="label">通过</div>
            </div>
            <div class="summary-card fail">
                <div class="number">{failed}</div>
                <div class="label">失败</div>
            </div>
            <div class="summary-card skip">
                <div class="number">{skipped}</div>
                <div class="label">跳过</div>
            </div>
        </div>

        <div class="chart-container">
            <h2 style="margin-bottom: 20px;">测试结果分布</h2>
            <div class="chart-bar">
                <div class="chart-item">
                    <div class="chart-bar-inner"
                         style="height: {passed/len(self.results)*100 if self.results else 0}%;
            background: #10b981;"></div>
                    <div class="chart-label">通过 ({passed})</div>
                </div>
                <div class="chart-item">
                    <div class="chart-bar-inner"
                         style="height: {failed/len(self.results)*100 if self.results else 0}%;
            background: #ef4444;"></div>
                    <div class="chart-label">失败 ({failed})</div>
                </div>
                <div class="chart-item">
                    <div class="chart-bar-inner"
                         style="height: {skipped/len(self.results)*100 if self.results else 0}%;
            background: #f59e0b;"></div>
                    <div class="chart-label">跳过 ({skipped})</div>
                </div>
            </div>
        </div>

        <div class="results">
            <h2>测试用例详情</h2>
            {''.join([f'''
            <div class="test-row">
                <div class="status-badge {r['status'].lower()}"></div>
                <div class="test-name">{escape(str(r['test_name']))}</div>
                <div class="test-message">{escape(str(r['message']))}</div>
                <div class="test-duration">{r['duration']:.2f}s</div>
            </div>
            ''' for r in self.results])}
        </div>

        <div class="footer">
            <p>报告由 test_erp 测试框架自动生成</p>
        </div>
    </div>
</body>
</html>
        """

        if output_path:
            output_dir = Path(output_path).parent
            output_dir.mkdir(parents=True, exist_ok=True)
            with open(output_path, "w", encoding="utf-8") as f:
                f.write(html_content)

        return html_content

    def generate_json_report(self, output_path: str = None) -> str:
        report = {
            "generated_at": datetime.now().isoformat(),
            "duration": (self.end_time - self.start_time).total_seconds() if self.end_time else 0,
            "summary": self.summary(),
            "results": self.results,
        }

        json_str = json.dumps(report, ensure_ascii=False, indent=2)

        if output_path:
            output_dir = Path(output_path).parent
            output_dir.mkdir(parents=True, exist_ok=True)
            with open(output_path, "w", encoding="utf-8") as f:
                f.write(json_str)

        return json_str


def run_regression_tests(*, env_name: str = "test", scope: str = "module"):
    """Execute approved read-only queries and render their business results."""
    from modules.auto_test.core.regression_checks import execute_sales_queries, planned_scenario_count
    from modules.auto_test.core.regression_session import regression_session
    from modules.auto_test.facades.api.sales_order_facade import SalesOrderFacade
    from modules.trae_test.orchestrator.release_quality_gate import ReleaseQualityGate
    from modules.trae_test.utils.runtime_paths import runtime_dir

    if env_name not in {"test", "uat"} or scope not in {"smoke", "module", "release"}:
        raise ValueError("Only test/uat and smoke/module/release are supported")
    report = TestReportGenerator()
    report.planned_count = planned_scenario_count(scope)
    try:
        with regression_session(env_name) as client:
            execute_sales_queries(SalesOrderFacade(client), report, scope=scope)
    except Exception as exc:
        report.add_test_result("初始化", "BLOCKED", type(exc).__name__)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    root = runtime_dir("reports")
    decision = ReleaseQualityGate().evaluate(
        cases=[],
        regression_report=report,
        release_scope=scope,
        require_regression=True,
        require_p0=False,
        require_cases=False,
    )
    report.release_decision = decision.to_dict()
    report.generate_html_report(str(root / f"regression_report_{stamp}.html"))
    report.generate_json_report(str(root / f"regression_report_{stamp}.json"))
    print(report.summary())
    return report


_OPEN_FIELDS = "问题类型 已查路径 原因 影响 下一步 所需支持"
_DELIVERY_FIELDS = {
    "通过": "预期结果 预期依据",
    "缺陷": "标题 模块 严重程度 前置条件 复现步骤 实际结果 预期结果 预期依据 复现情况 影响 根因状态 回归范围",
    "数据不足": "已查路径 角色与入口 补充步骤 字段与条件 最少数量 就绪检查 副作用与清理 影响 下一步",
    **dict.fromkeys(("验证不完整", "待确认", "阻断", "跳过", "未执行"), _OPEN_FIELDS),
}


def audit_delivery(data: object, *, archive=False):
    """检查需求交付材料的结构，不推断业务结论。"""
    from modules.trae_test.orchestrator.audit_models import AuditIssue, AuditResult

    result = AuditResult()

    def error(location: str, message: str) -> None:
        result.issues.append(AuditIssue("error", "DELIVERY", "report", message, location))

    def require(row: dict, fields: str, location: str) -> None:
        for name in fields.split():
            value = row.get(name)
            if not isinstance(value, str) or not value.strip():
                error(location, f"缺少有效文本：{name}")

    if not isinstance(data, dict):
        error("报告", "顶层必须是对象")
        return result
    require(data, "环境 角色 范围 周期与样本 验收建议 风险 用户待办 数据变更与清理", "报告")
    if archive:
        require(data, "需求 时间 轮次", "归档")
        if not str(data.get("需求", "")).isascii() or not str(data.get("需求", "")).isdigit():
            error("归档", "需求必须为数字字符串")
        if str(data.get("环境", "")).strip().lower() not in {"test", "uat"}:
            error("归档", "环境应为 test 或 uat")
        try:
            datetime.strptime(str(data.get("时间")), "%Y-%m-%d %H:%M:%S")
        except ValueError:
            error("归档", "时间应为 YYYY-MM-DD HH:MM:SS")
    plan, rows = data.get("计划"), data.get("结果")
    if not isinstance(plan, dict) or not plan or not isinstance(rows, dict):
        error("报告", "需要非空计划和结果映射")
        return result
    advice = data.get("验收建议")
    if advice not in ("建议通过", "有条件通过", "不建议通过", "暂无法判定"):
        error("报告", "验收建议无效")
    for key in sorted(rows.keys() - plan.keys()):
        error(key, "结果未列入计划")
    for key, priority in plan.items():
        if not key.strip() or priority not in ("关键", "普通"):
            error(key, "检查场景编号及优先级")
        row = rows.get(key)
        if not isinstance(row, dict):
            error(key, "缺少场景结果对象")
            continue
        status = row.get("状态")
        if not isinstance(status, str) or status not in _DELIVERY_FIELDS:
            error(key, "缺少或不支持的状态")
            continue
        if archive:
            require(row, "方式 归档摘要", key)
            if status == "缺陷":
                require(row, "缺陷编号", key)
            elif status != "通过":
                require(row, "归档下一步", key)
            if row.get("方式") in ("人工", "用户确认"):
                require(row, "来源 日期 范围", key)
                from tools.requirement_history import evidence_date

                try:
                    evidence_date(row.get("日期"))
                except ValueError as exc:
                    error(key, str(exc))
        require(row, "观察 证据 " + _DELIVERY_FIELDS[status], key)
        if status != "通过" and (advice == "建议通过" or (priority == "关键" and advice == "有条件通过")):
            error(key, "场景结论不支持该验收建议")
    return result


def _unique_fields(pairs: list) -> dict:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("重复字段或场景编号")
    return fields


def delivery_batch(data, path):
    """仅导出已明确映射及脱敏的字段，不复制原始样本。"""
    reports = (PROJECT_ROOT / ".runtime/reports").resolve()
    if path.is_symlink() or not path.resolve().is_relative_to(reports):
        raise ValueError("归档来源应为本地报告目录")
    batch = {key: data[key] for key in ("需求", "时间", "轮次")}
    if data.get("构建版本"):
        batch["构建版本"] = data["构建版本"]
    batch["环境"] = data["环境"].strip().lower()
    batch["明细"] = []
    for key, row in data["结果"].items():
        state = {"缺陷": "失败", "验证不完整": "部分验证"}.get(row["状态"], row["状态"])
        item = {
            "场景": key,
            "结果": state,
            "摘要": row["归档摘要"],
            "方式": row["方式"],
            "依据": [path.resolve().relative_to(reports).as_posix()],
        }
        for field in ("来源", "日期", "范围", "用例"):
            if field in row:
                item[field] = row[field]
        if row.get("缺陷编号"):
            item["缺陷"] = row["缺陷编号"]
        if state not in ("通过", "失败"):
            item["下一步"] = row["归档下一步"]
        batch["明细"].append(item)
    return batch


def main() -> int:
    parser = argparse.ArgumentParser(description="生成 test_erp 回归测试 HTML/JSON 报告")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--run-regression", action="store_true", help="执行回归测试并生成报告")
    actions.add_argument("--check-delivery", type=Path, help="只审核需求交付 JSON，不执行回归")
    parser.add_argument("--archive", action="store_true", help="审核成功后按脱敏映射归档到需求计划")
    args = parser.parse_args()
    if args.archive and not args.check_delivery:
        parser.error("--archive 需要 --check-delivery")
    if args.check_delivery:
        try:
            data = json.loads(args.check_delivery.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique_fields)
        except (OSError, ValueError) as exc:
            parser.error(f"无法读取交付明细：{exc}")
        result = audit_delivery(data, archive=args.archive)
        code = 0
        if args.archive and result.passed:
            from tools.plan_to_html import dossier, refresh_code

            try:
                batch = delivery_batch(data, args.check_delivery)
                archived = dossier(PROJECT_ROOT / "workspace", batch["需求"], batch=batch, personal=False)
                code = refresh_code(archived.get("工作台待刷新", []))
                for warning in archived.get("工作台待刷新", []):
                    result.add_warning("REFRESH_PENDING", "测试记录已保存，" + warning, "工作台")
            except (KeyError, ValueError, OSError, TypeError, AttributeError) as exc:
                result.add_error("ARCHIVE", f"归档失败，请核实档案：{exc}", "归档")
        output = result.to_dict()
        if args.archive:
            output.update(记录已保存=result.passed, exit_code=code if result.passed else 2)
        print(json.dumps(output, ensure_ascii=False))
        return code if result.passed else 2
    if not args.run_regression:
        parser.print_help()
        return 0
    report = run_regression_tests()
    return report.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
