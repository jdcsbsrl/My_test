"""样本就绪契约接入真实本地 Pytest Harness 的隔离验证。"""

from tests.integration.test_execution_contract_pytest import _json, _jsonl, _run_pytest


def test_sample_readiness_and_existing_failure_survive_harness(tmp_path):
    source = """
import pytest
from datetime import datetime, timedelta, timezone
from modules.auto_test.core.data_selection import (
    DataCondition, DataRequest, DataSample, DataScope, MemorySampleSource, SampleRef,
)
from modules.auto_test.core.test_data_factory import TestDataFactory as Factory

scope = DataScope("sim-role", "v1", ("W1",), ("SHOP1",))
request = DataRequest("sales_order", "test", scope, (DataCondition("status", "eq", "ready"),),
                      ("orders",), "v1", minimum=2)
sample = DataSample(SampleRef("orders", "private-order"), "sales_order", "test", scope, "v1",
                    datetime.now(timezone.utc) + timedelta(hours=1), {"status": "ready"},
                    visibility_verified=True, complete=True, warehouse="W1", store="SHOP1")

def lookup(mode):
    factory = Factory()
    source = MemorySampleSource("orders", [sample])
    if mode == "empty":
        source.samples = []
    if mode == "unavailable":
        source.available = False
    if mode == "ready":
        source.samples.append(DataSample(SampleRef("orders", "private-order-2"), "sales_order", "test",
            scope, "v1", sample.valid_until, {"status": "ready"},
            visibility_verified=True, complete=True, warehouse="W1", store="SHOP1"))
    factory.register_sample_source(source)
    return factory.find(request)

@pytest.mark.requirement("990610")
@pytest.mark.scenario_id("990610:S01")
@pytest.mark.checkpoint("C_READY")
@pytest.mark.checkpoint("C_BUSINESS")
def test_failure_and_shortage(execution_checkpoints):
    execution_checkpoints.record("C_BUSINESS", "FAIL", evidence="sim:assertion", reason="simulated mismatch")
    lookup("short").record_readiness(execution_checkpoints, "C_READY")

@pytest.mark.requirement("990610")
@pytest.mark.scenario_id("990610:S02")
@pytest.mark.checkpoint("C_READY")
def test_partial(execution_checkpoints):
    lookup("short").record_readiness(execution_checkpoints, "C_READY")

@pytest.mark.requirement("990610")
@pytest.mark.scenario_id("990610:S03")
@pytest.mark.checkpoint("C_READY")
def test_unavailable(execution_checkpoints):
    lookup("unavailable").record_readiness(execution_checkpoints, "C_READY")

@pytest.mark.requirement("990610")
@pytest.mark.scenario_id("990610:S04")
@pytest.mark.checkpoint("C_READY")
def test_ready(execution_checkpoints):
    lookup("ready").record_readiness(execution_checkpoints, "C_READY", evidence_ref="sim:ready")

@pytest.mark.requirement("990610")
@pytest.mark.scenario_id("990610:S05")
@pytest.mark.checkpoint("C_READY")
def test_no_data(execution_checkpoints):
    lookup("empty").record_readiness(execution_checkpoints, "C_READY")

@pytest.mark.requirement("990610")
@pytest.mark.scenario_id("990610:S06")
@pytest.mark.checkpoint("C_READY")
def test_source_programming_error(execution_checkpoints):
    class BrokenSource(MemorySampleSource):
        def fetch_page(self, *args):
            raise ValueError("simulated source contract error")
    factory = Factory()
    factory.register_sample_source(BrokenSource("orders", []))
    factory.find(request).record_readiness(execution_checkpoints, "C_READY")
"""
    result, run_dir = _run_pytest(tmp_path, source)
    assert result.returncode == 1, result.stdout + result.stderr
    rows = {row["scenario_id"]: row for row in _jsonl(run_dir / "master/scenario-results.jsonl")}
    assert rows["990610:S01"]["status"] == "FAIL"
    assert rows["990610:S02"]["status"] == "PARTIAL"
    assert rows["990610:S03"]["status"] == "BLOCKED"
    assert rows["990610:S04"]["status"] == "PASS"
    assert rows["990610:S05"]["status"] == "DATA_NOT_READY"
    assert rows["990610:S06"]["status"] == "ERROR"
    checks = {x["checkpoint_id"]: x["status"] for x in rows["990610:S01"]["checkpoint_results"]}
    assert checks == {"C_BUSINESS": "FAIL", "C_READY": "PARTIAL"}
    assert "private-order" not in str(rows)
    assert _json(run_dir / "master/execution-summary.json")["quality_gate"]["can_deliver"] is False
