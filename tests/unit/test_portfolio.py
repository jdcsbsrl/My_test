import json
import sqlite3
from contextlib import closing

import pytest

from tools.plan_to_html import dossier
from tools.test_portfolio import portfolio

pytestmark = pytest.mark.unit


def test_portfolio_exact_id_history_and_readonly_registry(tmp_path):
    root = tmp_path / "workspace"
    folder = root / "20261214"
    folder.mkdir(parents=True)
    for name in ("需求12订单_测试计划.md", "需求123退款_测试计划.md"):
        (folder / name).write_text("旧版", encoding="utf8")
    db = tmp_path / "cases.db"
    assert len(portfolio(root, db)) == 2 and not db.exists()
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE cases(requirement_id,case_id,version,script_id,active)")
        conn.execute("INSERT INTO cases VALUES ('12','TC1',2,'test_demo.py',1)")
        conn.execute("INSERT INTO cases VALUES ('12','TC2',3,'',0)")
        conn.commit()
    raw = db.read_bytes()
    rows = {row["id"]: row for row in portfolio(root, db)}
    assert db.read_bytes() == raw
    assert list(rows["12"]["cases"]) == ["TC1"]
    assert not rows["123"]["cases"]
    assert rows["12"]["warning"] and rows["12"]["stage"] == "进度待核实"


def test_private_backup_is_not_in_portfolio(tmp_path):
    root = tmp_path / "workspace"
    folder = root / "20261214"
    folder.mkdir(parents=True)
    (folder / "需求12订单_测试计划.md").write_text("旧版", encoding="utf8")
    path = tmp_path / "data/private/portfolio.json"
    path.parent.mkdir(parents=True)
    event = {"kind": "测试数据", "id": "12", "values": ["TD01", "test", "动态数据", "可用", "仅模拟"]}
    path.write_text(json.dumps({"portfolio": 1, "events": [event], "results": {}}), encoding="utf8")
    assert dossier(root, "12")["个人记录"] == [event]
    assert not dossier(root, "123")["个人记录"]
    assert "TD01" not in str(portfolio(root, tmp_path / "missing.db"))
