"""F26: exercise the fixed-category page adapter and Harness in a local pytest process."""

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path
from xml.etree import ElementTree


import pytest

ROOT = Path(__file__).resolve().parents[2]
UI_FILE = "modules/auto_test/tests/test_sales_order_fixed_category_1003845.py"


def test_f26_confirmed_failure_survives_later_permission_denial():
    run_id = "cr3b2-process-" + uuid.uuid4().hex[:12]
    work = ROOT / ".runtime" / "cache" / run_id
    work.mkdir(parents=True)
    case = work / "test_local_filter.py"
    case.write_text(
        """import pytest
import json
from urllib.parse import quote
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock
from modules.auto_test.pages.sales_order_fixed_category_page import SalesOrderFixedCategoryPage
from modules.auto_test.tests.test_sales_order_fixed_category_1003845 import _run_quantity_filters

class LocalPage(SalesOrderFixedCategoryPage):
    def select_filter(self, *args):
        pass

@pytest.mark.p0
@pytest.mark.requirement("1003845")
@pytest.mark.scenario_id("1003845:LOCAL_F26")
@pytest.mark.checkpoint("FILTER_REQUEST")
@pytest.mark.checkpoint("RETURNED_ORDERS")
def test_local(execution_checkpoints, record_property):
    browser = SimpleNamespace(
        status=200, url="https://offline.invalid/oms-admin/sales/order/batchListNew",
        request=SimpleNamespace(post_data_json={"pageNum": 1, "pageSize": 2,
            "fixedClassId": [{"selectType": "52", "selectFlag": "1"}],
            "salesOrderQueryClassDto": quote(json.dumps([{"selectType": "52", "selectFlag": "1"}]), safe="")},
            headers={}, method="POST"))
    browser.request.url = browser.url
    browser.request.response = lambda: browser
    page = Mock()
    page.expect_request.side_effect = [nullcontext(SimpleNamespace(value=browser.request)), PermissionError("denied")]
    orders = Mock(status=200)
    orders.json.return_value = {"code": 200, "data": {"rows": [{"orderNo": "A"}], "total": 1}}
    items = Mock(status=200)
    items.json.return_value = {"data": {"A": [{"itemId": "sku", "quantity": 2}]}}
    page.context.request.post.side_effect = [orders, items]
    fixed = LocalPage(page, "https://erptest.dayoneerp.com/oms-ui")
    cases = [("local", "1", "52", 1, "52", "1"), ("local", "2", "52", 2, "52", "2")]
    _run_quantity_filters(fixed, cases, record_property, execution_checkpoints)
    assert page.context.request.post.call_count == 2
""",
        encoding="utf-8",
    )
    env = os.environ.copy()
    env.update(
        AUTO_TEST_AUTHORIZED="true", TEST_ENV="test", TEST_RUN_ID=run_id, PYTEST_ADDOPTS="", PYTHONIOENCODING="utf-8"
    )
    junit = ROOT / ".runtime" / "reports" / (run_id + ".xml")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-c",
            str(ROOT / "pytest.ini"),
            str(case),
            "-q",
            "--basetemp",
            str(work / "pytest-temp"),
            "--junitxml",
            str(junit),
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    report = ROOT / ".runtime" / "reports" / "runs" / run_id / "master"
    rows = [json.loads(line) for line in (report / "scenario-results.jsonl").read_text(encoding="utf-8").splitlines()]
    summary = json.loads((report / "execution-summary.json").read_text(encoding="utf-8"))
    assert len(rows) == 1 and rows[0]["status"] == "FAIL"
    assert rows[0]["failure_reason"]["code"] == "ASSERTION"
    assert summary["quality_gate"]["can_deliver"] is False
    assert summary["attempt_status_counts"]["FAIL"] == 1
    assert "PERMISSION_DENIED" in junit.read_text(encoding="utf-8")
    assert "PERMISSION_DENIED" in str(rows[0]["checkpoint_results"])


# Local fixtures run the imported UI test functions without a browser session.
LOCAL_CASE = """
import os
import pytest
import json
from urllib.parse import quote
from types import SimpleNamespace
from modules.auto_test.tests import test_sales_order_fixed_category_1003845 as ui

class Response:
    status = 200
    def __init__(self, data, request_payload=None):
        self.data = data
        self.request_payload = request_payload
    def json(self):
        return self.data

class LocalPage:
    def visible_dropdown_text(self):
        return "多产品种类 多产品种类数量"
    def open_fixed_category(self):
        pass
    def option_values(self, label):
        return {
            "多产品种类": [f"{n}个以上" for n in ui.MULTI_KIND_VALUES],
            "单产品单数量": ["正选", "反选"],
            "产品个数大于": [f"{n}个" for n in ui.GREATER_VALUES],
            "产品个数等于": [f"{n}个" for n in ui.EQUAL_VALUES],
            "多产品种类数量": [f"{n}个" for n in ui.MULTI_KIND_EXACT_VALUES],
        }[label]
    def select_filter(self, *args):
        pass
    def search_responses(self, kind, flag):
        mode = os.environ["CR3B205_MODE"]
        if mode == "denied":
            raise PermissionError("local denial")
        n = int(flag)
        actual = "35" if mode == "wrong" else kind
        request = {"pageNum": 1, "pageSize": 2,
                   "fixedClassId": [{"selectType": actual, "selectFlag": flag}]}
        quantity = (2 if n == 0 else 1) if kind == "50" else n + (kind == "51")
        if mode == "bad":
            quantity = n + 1
        items = [{"itemId": str(i), "quantity": 1} for i in range(n)] if kind in ("28", "35") else [
            {"itemId": "sku", "quantity": quantity}]
        if kind == "35" and mode == "exact_bad":
            items.append({"itemId": "extra", "quantity": 1})
        if kind == "35" and mode == "exact_bundle":
            items = [{"groupSkuId": "group", "detail": [
                {**item, "groupSkuId": "group"} for item in items + [items[0]]]}]
        if kind == "35" and mode == "exact_wrong":
            request["fixedClassId"][0]["selectType"] = "28"
        dto = request["fixedClassId"]
        if kind == "35" and mode == "exact_conflict":
            dto = [{"selectType": "28", "selectFlag": flag}]
        request["salesOrderQueryClassDto"] = quote(json.dumps(dto), safe="")
        rows = [{"orderNo": "A"}]
        if mode == "empty":
            rows, items = [], []
        elif mode == "group":
            items = [{"groupSkuId": "G", "detail": []}]
        elif mode == "duplicate":
            rows = [{"orderNo": "A"}, {"orderNo": "A"}]
        elif mode == "missing":
            rows = [{"orderNo": "A"}, {}]
        orders = Response({"code": 200, "data": {"rows": rows, "total": len(rows)}}, request)
        return orders, Response({"data": {"A": items}})

@pytest.fixture
def logged_in_page(monkeypatch):
    monkeypatch.setattr(ui, "_page", lambda *args: LocalPage())
    return None

@pytest.fixture
def config_manager():
    return SimpleNamespace(base_url="offline")
"""


def run_local_ui(mode, *, whole_file=False, target="test_product_count_equal_all_values"):
    run_id = "cr3b205-" + mode + "-" + uuid.uuid4().hex[:12]
    work = ROOT / ".runtime" / "cache" / run_id
    work.mkdir(parents=True)
    case = work / "test_local_ui.py"
    imports = (
        "test_fixed_category_names_and_options, test_multi_product_kind_boundaries, "
        "test_multi_product_kind_exact_counts, "
        "test_product_count_equal_all_values, test_product_count_greater_all_values, "
        "test_single_product_single_quantity_semantics"
    )
    case.write_text(
        LOCAL_CASE + "\nfrom modules.auto_test.tests.test_sales_order_fixed_category_1003845 "
        "import (" + imports + ")\n",
        encoding="utf-8",
    )
    env = os.environ.copy()
    env.update(
        AUTO_TEST_AUTHORIZED="true",
        TEST_ENV="test",
        TEST_RUN_ID=run_id,
        CR3B205_MODE=mode,
        PYTEST_ADDOPTS="",
        PYTHONIOENCODING="utf-8",
        PYTHONPATH=os.pathsep.join((str(work), str(ROOT))),
    )
    node = str(case) if whole_file else str(case) + "::" + target
    junit = ROOT / ".runtime" / "reports" / (run_id + ".xml")
    command = [
        sys.executable,
        "-m",
        "pytest",
        node,
        "-v",
        "--tb=short",
        "-p",
        "no:playwright",
        "-p",
        "no:asyncio",
        "-p",
        "no:rerunfailures",
        "--no-cov",
        "--basetemp",
        str(work / "temp"),
        "--junitxml",
        str(junit),
    ]
    result = subprocess.run(
        command, cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=60, check=False
    )
    report = ROOT / ".runtime" / "reports" / "runs" / run_id / "master"
    rows = [json.loads(line) for line in (report / "scenario-results.jsonl").read_text(encoding="utf-8").splitlines()]
    summary = json.loads((report / "execution-summary.json").read_text(encoding="utf-8"))
    evidence = {
        "run_id": run_id,
        "mode": mode,
        "exit_code": result.returncode,
        "can_deliver": summary["quality_gate"]["can_deliver"],
        "junit": str(junit.relative_to(ROOT)),
        "scenarios": [
            {
                "scenario_id": row["scenario_id"],
                "status": row["status"],
                "checkpoints": {p["checkpoint_id"]: p["status"] for p in row["checkpoint_results"]},
            }
            for row in rows
        ],
    }
    with (ROOT / ".runtime" / "reports" / (run_id + "-result.json")).open("x", encoding="utf-8") as out:
        json.dump(evidence, out, indent=2)
    return result, rows, summary, junit, run_id


@pytest.mark.parametrize(
    "mode,expected,exit_code",
    [
        pytest.param("bad", "FAIL", 1, id="F37"),
        pytest.param("denied", "BLOCKED", 2, id="F38"),
        pytest.param("empty", "PARTIAL", 2, id="F39"),
        pytest.param("group", "PARTIAL", 2, id="F40"),
        pytest.param("duplicate", "PARTIAL", 2, id="F41-duplicate"),
        pytest.param("missing", "PARTIAL", 2, id="F41-missing"),
        pytest.param("wrong", "FAIL", 1, id="F44"),
    ],
)
def test_ui_conformance_nonpassing_process(mode, expected, exit_code):
    result, rows, summary, junit, _ = run_local_ui(mode)
    assert result.returncode == exit_code, result.stdout + result.stderr
    assert len(rows) == 1 and rows[0]["status"] == expected
    assert summary["quality_gate"]["can_deliver"] is False
    assert junit.is_file()
    if mode == "denied":
        assert "PERMISSION_DENIED" in str(rows[0]["checkpoint_results"])
    if mode == "empty":
        assert any(
            p["checkpoint_id"] == "RETURNED_ORDERS" and p["status"] == "DATA_NOT_READY"
            for p in rows[0]["checkpoint_results"]
        )


@pytest.mark.parametrize(
    "mode,status,exit_code",
    [
        ("exact_bundle", "PASS", 0),
        ("exact_bad", "FAIL", 1),
        ("exact_wrong", "FAIL", 1),
        ("exact_conflict", "FAIL", 1),
    ],
)
def test_multi_kind_exact_process(mode, status, exit_code):
    result, rows, summary, junit, _ = run_local_ui(mode, target="test_multi_product_kind_exact_counts")
    assert result.returncode == exit_code, result.stdout + result.stderr
    assert len(rows) == 1 and rows[0]["status"] == status
    assert summary["quality_gate"]["can_deliver"] is (status == "PASS")
    assert junit.is_file()
    if mode == "exact_conflict":
        points = {p["checkpoint_id"]: p["status"] for p in rows[0]["checkpoint_results"]}
        assert points["FILTER_REQUEST"] == "FAIL"
        assert points["RETURNED_ORDERS"] != "PASS"


def test_ui_conformance_all_actual_entries_and_ci_shard():
    result, rows, summary, junit, run_id = run_local_ui("pass", whole_file=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert {row["scenario_id"] for row in rows} == {
        "1003845:UI_SINGLE",
        "1003845:UI_COUNT_GREATER",
        "1003845:UI_COUNT_EQUAL",
        "1003845:UI_MULTI_KIND",
        "1003845:UI_MULTI_KIND_EXACT",
    }
    assert all(row["status"] == "PASS" for row in rows)
    assert all(
        {p["checkpoint_id"] for p in row["checkpoint_results"]} == {"FILTER_REQUEST", "RETURNED_ORDERS"} for row in rows
    )
    assert summary["quality_gate"]["can_deliver"] is True
    properties = [
        json.loads(prop.attrib["value"])
        for prop in ElementTree.parse(junit).iter("property")
        if prop.get("name") == "quantity_filter_result_completeness"
    ]
    assert len(properties) == 5 and all(p["status"] == "UNCONFIRMED" for p in properties)
    cases = {case.get("name"): case for case in ElementTree.parse(junit).iter("testcase")}
    for name, count in {
        "test_single_product_single_quantity_semantics": 2,
        "test_product_count_greater_all_values": 10,
        "test_product_count_equal_all_values": 10,
        "test_multi_product_kind_boundaries": 10,
        "test_multi_product_kind_exact_counts": 5,
    }.items():
        prop = cases[name].find("./properties/property[@name='quantity_filter_result_completeness']")
        assert prop is not None
        assert json.loads(prop.attrib["value"])["observations"] == count
    workflow = (ROOT / ".github/workflows/ci-cd.yml").read_text(encoding="utf-8")
    assert f'- shard: 13\n            test_files: "{UI_FILE}"' in workflow
    # F33-F36 and F46 run the imported UI functions with the CI flags and local fixtures.
    # F45 checks the formal gate against this observed PASS and a required full-set checkpoint.
    assert_formal_full_set_not_verified(rows, run_id)


def assert_formal_full_set_not_verified(rows, run_id):
    from tools.run_regression import _cumulative_requirement_gate

    observed = next(row for row in rows if row["scenario_id"] == "1003845:UI_COUNT_EQUAL")
    root = ROOT / ".runtime" / "cache" / run_id / "formal-simulation"
    reports = root / ".runtime" / "reports"
    reports.mkdir(parents=True)
    name = "requirement_1003845_simulated.json"
    mapping = {"script_digest": "synthetic-digest", "case_id": "synthetic-case", "case_version": 1}
    manifest = {
        "environment": "test",
        "scenario_signature": "synthetic-signature",
        "build_version": "synthetic-build",
        "run_id": run_id,
        "attempt_id": observed["attempt_id"],
        "checkpoints": observed["checkpoint_results"],
    }
    source = {"results": {"S1": {"status": "PASS", **mapping, "checkpoint_evidence": manifest}}}
    (reports / name).write_text(json.dumps(source), encoding="utf-8")
    view = {
        "requirement_id": "1003845",
        "scenarios": [
            {
                "scenario_id": "S1",
                "priority": "P0",
                "scenario_signature": "synthetic-signature",
                "checkpoint_ids": ["FILTER_REQUEST", "RETURNED_ORDERS", "RESULT_COMPLETENESS"],
                "script_mappings": [mapping],
            }
        ],
    }
    archive = {
        "测试档案": {
            "累计": {
                "test": {
                    "范围": 1,
                    "已通过": ["S1"],
                    "待核": [],
                    "场景": {"S1": {"结果": "通过", "依据": [name]}},
                }
            }
        }
    }
    gate, completion, pass_rate = _cumulative_requirement_gate(view, archive, "test", root, "synthetic-build")
    assert gate["can_deliver"] is False
    assert completion["complete"] is False and pass_rate["completed_pass_scenarios"] == 0
    assert "required_checkpoint_evidence_incomplete" in str(completion["gaps"])
    with (ROOT / ".runtime" / "reports" / (run_id + "-formal-gate.json")).open("x", encoding="utf-8") as out:
        json.dump(
            {"scope": "synthetic_formal_full_set", "gate": gate, "completion": completion, "pass_rate": pass_rate},
            out,
            ensure_ascii=False,
            indent=2,
        )
