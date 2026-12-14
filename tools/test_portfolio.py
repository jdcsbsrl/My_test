"""个人测试工作台。读取已归档的需求索引，不连接业务环境。"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.plan_to_html import PlanFormatError, dossier, parse_plan, personal_records

TEMPLATE = ROOT / ".agents/skills/erp-requirement-test-plan/references/portfolio.html"


def registry_index(path: Path) -> dict:
    """只读登记关系，不初始化、不迁移用户数据库，不取用例正文。"""
    index = {}
    if path.is_file():
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            for rid, cid, version, script in db.execute(
                "SELECT requirement_id,case_id,version,script_id FROM cases WHERE active=1 ORDER BY case_id"
            ):
                index.setdefault(str(rid), {})[cid] = {"version": version, "script": script}
    return index


def project_row(root: Path, number: str, registry: dict) -> dict:
    archive = dossier(root, number, personal=False)
    files = [Path(p) for p in archive["关联文件"]]
    path = Path(archive["最新计划"]) if archive["最新计划"] else None
    source = path or files[-1]
    title = re.sub(r"^需求\d+[_ -]*", "", source.stem).split("_")[0]
    history = archive["阶段记录"]
    row = {
        "id": number,
        "title": title or number,
        "date": max(p.parent.name for p in files),
        "stage": history[-1].splitlines()[0].lstrip("# ") if history else "进度待核实",
        "links": {},
        "cases": registry.get(number, {}),
        "scenes": [],
        "questions": [],
        "warning": "",
        "estimate": "",
    }
    ledger = archive.get("测试档案", {})
    row["ledger"] = ledger
    if "累计" in ledger and not history:
        row["stage"] = ledger["最近一轮"]["环境"].upper() + " · " + ledger["最近一轮"]["轮次"]
    for p in files:
        for kind in ("测试计划", "测试执行看板", "TAPD任务", "测试用例", "阶段记录"):
            if kind in p.stem and p.suffix in {".md", ".html", ".xlsx"}:
                row["links"][kind] = p.as_uri()
    if path is None:
        row["warning"] = "未找到标准命名的计划"
        return row
    row["links"]["测试计划"] = path.as_uri()
    try:
        plan = parse_plan(path.read_text(encoding="utf-8-sig"))
    except (PlanFormatError, UnicodeError, IndexError):
        row["warning"] = "历史版式，打开原计划核实"
        return row
    row["estimate"] = plan["stats"]["hours"]
    row["questions"] = [r[1] for r in plan["pending"]["rows"] if len(r) > 1 and r[1] not in ("无", "—", "-")]
    for scene in plan["scenes"]:
        fields = scene["fields"]
        row["scenes"].append(
            {
                "id": scene["id"],
                "title": scene["title"],
                "signature": scene["signature"],
                "rule": fields.get("规则编号", ""),
                "impact": fields.get("关联影响", ""),
                "assets": fields.get("复用资料", ""),
                "priority": scene["priority"],
                "cases": re.findall(r"[^,，、\s]+", fields.get("关联用例", "")),
            }
        )
    return row


def portfolio(root: Path, db: Path) -> list[dict]:
    numbers = set()
    for p in root.glob("????????/需求*"):
        match = re.match(r"需求([0-9]+)", p.name)
        if (
            match
            and p.is_file()
            and re.fullmatch(r"[0-9]{8}", p.parent.name)
            and p.resolve().is_relative_to(root.resolve())
        ):
            numbers.add(match.group(1))
    registry = registry_index(db)
    rows = [project_row(root, number, registry) for number in sorted(numbers)]
    return sorted(rows, key=lambda row: row["date"], reverse=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--find", help="按需求 ID 或名称检索索引")
    parser.add_argument("--reuse", help="从已归档个人备份查找数据和操作方法，不写入看板")
    args = parser.parse_args()
    root = ROOT / "workspace"
    if args.reuse:
        latest = {}
        for e in personal_records(root)["events"]:
            if e.get("kind") in ("测试数据", "操作路径") and len(e["values"]) >= 4:
                latest[e["id"], e["kind"], *e["values"][:2]] = e
        for e in latest.values():
            if args.reuse in " ".join(e["values"]) and e["values"][-2] not in ("已消耗", "失效", "已失效"):
                print(json.dumps(e, ensure_ascii=False))
        return
    rows = portfolio(root, ROOT / "data/private/case_registry.sqlite3")
    if args.find:
        selected = [r for r in rows if r["id"] == args.find or (not args.find.isdigit() and args.find in r["title"])]
        print(json.dumps(selected, ensure_ascii=False, indent=2))
        return
    today = datetime.now(timezone(timedelta(hours=8))).strftime("%Y%m%d")
    folder = root / today
    if not folder.resolve().is_relative_to(root.resolve()):
        raise ValueError("交付目录越界")
    folder.mkdir(exist_ok=True)
    data = json.dumps(rows, ensure_ascii=False).replace("<", "\\u003c")
    html = TEMPLATE.read_text(encoding="utf8").replace("__PORTFOLIO__", data)
    for n in range(10000):
        suffix = f"_修订{n:02}" if n else ""
        path = folder / f"个人测试工作台_需求总览{suffix}.html"
        if path.is_symlink():
            continue
        if path.exists():
            if path.read_text(encoding="utf8") != html:
                continue
        else:
            with path.open("x", encoding="utf8") as stream:
                stream.write(html)
        print(path, len(rows), "个需求")
        return
    raise FileExistsError("无可用修订号")


if __name__ == "__main__":
    main()
