"""个人测试工作台。读取已归档的需求索引，不连接业务环境。"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import requirement_space as space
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


def project_row(root: Path, number: str, registry: dict, *, index=None) -> dict:
    archive = dossier(root, number, personal=False, index=index)
    files = [Path(p) for p in archive["关联文件"]]
    path = Path(archive["最新计划"]) if archive["最新计划"] else None
    folder = space.locate(root, number)
    dated = [p.parent.name for p in files if re.fullmatch(r"[0-9]{8}", p.parent.name)]
    if folder:
        dated.extend(
            space.datetime.fromtimestamp(p.stat().st_mtime, space.ZONE).strftime("%Y%m%d")
            for p in files
            if p.parent in (folder, space.records(folder))
        )
        for entry in ("execution.jsonl", "stages.jsonl"):
            log = space.records(folder) / entry
            if log.exists():
                dated.append(space.datetime.fromtimestamp(log.stat().st_mtime, space.ZONE).strftime("%Y%m%d"))
    if not dated:
        dated.append(space.today().strftime("%Y%m%d"))
    source = path or (files[-1] if files else folder)
    title = re.sub(r"^需求\d+[_ -]*", "", source.stem).split("_")[0]
    history = archive["阶段记录"]
    row = {
        "id": number,
        "title": folder.name.split("_", 1)[1] if folder else title or number,
        "date": max(dated),
        "first": min(dated),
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
    if folder:
        manifest = space.records(folder) / "published.json"
        if manifest.exists():
            origin = json.loads(manifest.read_text(encoding="utf8")).get("_created")
            if origin:
                row["first"] = min(row["first"], origin.replace("-", ""))
    space.classify(row, space.today())
    for p in files:
        for kind in ("需求工作台", "测试计划", "测试执行看板", "TAPD任务", "测试用例", "阶段记录"):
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


def portfolio(root: Path, db: Path, *, index=None) -> list[dict]:
    index = {} if index is None else index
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
    for folder in (root / "需求").glob("[0-9][0-9][0-9][0-9]/*_*"):
        number = folder.name.split("_")[0]
        if folder.is_dir() and re.fullmatch("[0-9]+", number) and folder.resolve().is_relative_to(root.resolve()):
            numbers.add(number)
    registry = registry_index(db)
    rows = []
    for number in sorted(numbers):
        try:
            row = project_row(root, number, registry, index=index)
        except (ValueError, OSError) as exc:
            stamp = space.today().strftime("%Y%m%d")
            row = dict(
                id=number,
                title="档案需核查",
                first=stamp,
                date=stamp,
                stage="待确认",
                warning=f"需求 {number} 读取失败：{exc}",
                ledger={},
                cases={},
                scenes=[],
                questions=[],
                links={},
                estimate="",
            )
            space.classify(row, space.today())
        rows.append(row)
    rank = ["需核实", "优先测试", "等待", "进度待核", "暂停", "历史"]
    return sorted(rows, key=lambda row: (rank.index(row["group"]), -int(row["date"])))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--find", help="按需求 ID 或名称检索索引")
    parser.add_argument("--reuse", help="从已归档个人备份查找数据和操作方法，不写入看板")
    parser.add_argument("--check", action="store_true", help="只读检查个人工作台和当前指纹，检查发现异常返回 1")
    parser.add_argument("--refresh", action="store_true", help="重新生成个人工作台，单独刷新失败返回 2")
    parser.add_argument("--recover", help="核实手工修改后，指定当前 SHA256，先备份再刷新")
    args = parser.parse_args()
    if args.recover and not args.refresh:
        parser.error("--recover 需要 --refresh")
    if sum(bool(v) for v in (args.check, args.refresh, args.find, args.reuse)) > 1:
        parser.error("查询、检查、刷新不可同时使用")
    root = ROOT / "workspace"
    if args.check:
        status = space.publication_status(root, "个人测试工作台.html")
        print(json.dumps(status, ensure_ascii=False))
        if space.check_exit([status]):
            raise SystemExit(1)
        return
    if args.reuse:
        latest = {}
        for e in personal_records(root)["events"]:
            if e.get("kind") in ("测试数据", "操作路径") and len(e["values"]) >= 4:
                latest[e["id"], e["kind"], *e["values"][:2]] = e
        for e in latest.values():
            if args.reuse in " ".join(e["values"]) and e["values"][-2] not in ("已消耗", "失效", "已失效"):
                print(json.dumps(e, ensure_ascii=False))
        return
    if args.find:
        rows = portfolio(root, ROOT / "data/private/case_registry.sqlite3")
        selected = [r for r in rows if r["id"] == args.find or (not args.find.isdigit() and args.find in r["title"])]
        print(json.dumps(selected, ensure_ascii=False, indent=2))
        return
    with space.writer(root):
        print(publish_portfolio(root, recover=args.recover))


def publish_portfolio(root, *, recover=None, index=None):
    rows = portfolio(root, root.parent / "data/private/case_registry.sqlite3", index=index)
    data = json.dumps(rows, ensure_ascii=False).replace("<", "\\u003c")
    html = TEMPLATE.read_text(encoding="utf8").replace("__PORTFOLIO__", data)
    return space.publish(root, "个人测试工作台.html", html.encode(), recover=recover)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f"个人工作台操作失败：{exc}", file=sys.stderr)
        raise SystemExit(2)
    except Exception:
        import traceback

        traceback.print_exc()
        print("个人工作台内部异常，请核对堆栈", file=sys.stderr)
        raise SystemExit(2)
