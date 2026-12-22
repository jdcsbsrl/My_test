"""需求目录、固定交付入口及两周迭代。旧日期目录只读兼容。"""

import hashlib
import json
import os
import re
import sqlite3
import uuid
from pathlib import Path
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta, timezone

ZONE = timezone(timedelta(hours=8))
ANCHOR = date(2026, 12, 2)


def today():
    return datetime.now(ZONE).date()


def period(day):
    start = ANCHOR + timedelta(days=((day - ANCHOR).days // 14) * 14)
    return start, start + timedelta(days=13)


def inside(root, p):
    if not p.resolve().is_relative_to(root.resolve()) or p.is_symlink():
        raise ValueError(f"目录越界或存在链接：{p}")
    return p


@contextmanager
def writer(root):
    cache = root.parent / ".runtime/cache"
    cache.mkdir(parents=True, exist_ok=True)
    try:
        with closing(sqlite3.connect(cache / "requirement-writer.sqlite3", timeout=20)) as db:
            db.execute("BEGIN IMMEDIATE")
            yield
    except sqlite3.Error as exc:
        if any(word in str(exc).lower() for word in ("locked", "busy")):
            raise ValueError("需求写入锁被占用，请等待其他会话结束后重试") from exc
        raise ValueError(f"本地数据库操作失败，请检查目录权限和磁盘空间：{exc}") from exc


def iteration(value=None):
    if value in (None, "current", "本期"):
        day = today()
    elif value in ("next", "下期"):
        day = today() + timedelta(days=14)
    else:
        day = date.fromisoformat(value)
    return period(day)[0]


def iteration_directory(day):
    start, end = period(day)
    return f"{start:%Y%m%d}-{end:%Y%m%d}"


def validate_iteration(path):
    try:
        start = date.fromisoformat(path.name[:8])
        expected = iteration_directory(start)
    except OverflowError as exc:
        raise ValueError(f"迭代日期超出范围 {path.name}") from exc
    if path.name != expected or path.parent.name != str(start.year):
        raise ValueError(f"迭代与起始年或双周日历不符 {path.name}")


def folders(root, number="*"):
    base = inside(root, root / "需求")
    for middle in ("", "????????-????????/"):
        for path in base.glob(f"[0-9][0-9][0-9][0-9]/{middle}{number}_*"):
            if path.is_dir() and path.name.partition("_")[0].isascii() and path.name.partition("_")[0].isdigit():
                yield path


def schedule(folder, start):
    path = inside(folder, records(folder) / "iterations.jsonl")
    events = lines(path)
    if not events or events[-1]["目标"] != str(start):
        append_event(path, {"时间": datetime.now(ZONE).isoformat(), "目标": str(start)})


def locate(root, number, title=None, *, target=None):
    if not isinstance(number, str) or not re.fullmatch("[0-9]+", number):
        raise ValueError("需求 ID 必须为数字")
    base = inside(root, root / "需求")
    matches = [inside(base, p) for p in folders(root, number)]
    for path in matches:
        if path.parent.parent != base:
            validate_iteration(path.parent)
    if len(matches) > 1:
        raise ValueError(f"需求 {number} 存在多个目录，先核实归属")
    if matches or title is None:
        return matches[0] if matches else None
    slug = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", title)[:60].strip(" .") or "需求"
    start, _ = period(target or today())
    folder = inside(base, base / str(start.year) / iteration_directory(start) / f"{number}_{slug}")
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def records(folder):
    return inside(folder, folder / ".records")


def atomic(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name("." + uuid.uuid4().hex + ".tmp")
    with temp.open("xb") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, path)


def lines(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf8").splitlines() if line.strip()]


def append_event(path, event):
    # 保留原有字节，先写完整副本再原子替换，读取者不会看到半条记录。
    previous = path.read_bytes() if path.exists() else b""
    lines(path)
    atomic(
        path,
        previous.rstrip(b"\n") + (b"\n" if previous else b"") + json.dumps(event, ensure_ascii=False).encode() + b"\n",
    )


def _hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def _manifest(folder):
    meta = records(folder)
    path = inside(meta, meta / "published.json")
    index = json.loads(path.read_text(encoding="utf8")) if path.exists() else {}
    if not isinstance(index, dict):
        raise ValueError(f"发布清单损坏：{path}")
    return path, index


def _save(path, index):
    atomic(path, json.dumps(index, ensure_ascii=False).encode())


def publication_status(folder, name):
    path = inside(folder, folder / name)
    _, index = _manifest(folder)
    actual = _hash(path)
    pending = index.get("_pending", {}).get(name)
    if pending and actual in (pending["before"], pending["after"]):
        status = "发布中断，可重试"
    elif actual is None:
        status = "尚未生成"
    elif index.get(name) == actual:
        status = "文件与清单一致"
    else:
        status = "保留外部修改"
    if not pending and actual is None and name in index:
        status = "已登记文件缺失"
    return {"文件": str(path), "状态": status, "当前指纹": actual}


def check_exit(rows):
    return int(any(row["状态"] not in ("文件与清单一致", "尚未生成") for row in rows))


def check_files(root, folder):
    _, index = _manifest(folder)
    names = {"测试计划.md", "TAPD任务.md", "需求工作台.html", "测试用例.xlsx"}
    names.update(k for k in index if not k.startswith("_"))
    names.update(index.get("_pending", {}))
    if any(Path(k).name != k or not k for k in names):
        raise ValueError("清单文件名异常")
    return [publication_status(folder, k) for k in sorted(names)] + [publication_status(root, "个人测试工作台.html")]


def check_current(folder, name, *, recover=None):
    """只在写锁内调用。中断后根据实际文件指纹完成或撤销待提交标记。"""
    path = inside(folder, folder / name)
    manifest, index = _manifest(folder)
    current = _hash(path)
    jobs = index.get("_pending", {})
    job = jobs.get(name)
    if job and current in (job["before"], job["after"]):
        if current == job["after"]:
            index[name] = current
        jobs.pop(name)
        _save(manifest, index)
    if recover is not None:
        if name not in ("需求工作台.html", "个人测试工作台.html") or not current or current != recover:
            raise ValueError("恢复指纹与当前工作台不一致，请重新核对")
    elif current is not None and index.get(name) != current:
        raise ValueError(f"保留外部修改，请先用 --check 核对：{path}")
    return manifest, index, current


def publish(folder, name, data, *, recover=None):
    """调用方持有 writer。先持久化前后指纹，再替换文件，最后提交清单。"""
    path = inside(folder, folder / name)
    manifest, index, before = check_current(folder, name, recover=recover)
    after = hashlib.sha256(data).hexdigest()
    if before == after and index.get(name) == after:
        return path
    if before is not None:
        stamp = datetime.now(ZONE).strftime("%Y%m%d_%H%M%S%f")
        backup = inside(folder, folder / "历史版本" / stamp / name)
        atomic(backup, path.read_bytes())
        if _hash(backup) != before:
            raise ValueError(f"备份时内容变化，请核实：{path}")
    index.setdefault("_created", today().isoformat())
    jobs = index.setdefault("_pending", {})
    jobs[name] = {"before": before, "after": after}
    _save(manifest, index)
    if _hash(path) != before:
        raise ValueError(f"发布期间文件已变化：{path}")
    atomic(path, data)
    index[name] = after
    jobs.pop(name)
    _save(manifest, index)
    return path


def classify(row, day):
    stage = row["stage"]
    ledger = row.get("ledger", {})
    closed = stage in ("已发布", "已取消")
    if closed or stage == "暂停":
        group = "历史" if closed else "暂停"
    elif (
        "需核查" in ledger.get("状态", "")
        or stage in ("待确认", "数据不足")
        or ledger.get("新增或变更报告")
        or ledger.get("原报告缺失")
    ):
        group = "需核实"
    elif stage in ("待复测", "test已部署", "UAT已部署", "test测试中", "UAT复测中"):
        group = "优先测试"
    elif ledger.get("未关闭") or stage in (
        "需求分析",
        "开发中",
        "开发完成",
        "待修复",
        "等待提测",
        "test通过",
        "UAT通过",
    ):
        group = "等待"
    elif ledger.get("累计"):
        group = "需核实" if ledger["累计"]["test"]["待核"] else "等待"
    else:
        group = "进度待核"
    start, end = period(day)
    first = date.fromisoformat(row["first"])
    row.update(
        group=group,
        carry=first < start and group not in ("历史", "暂停", "进度待核"),
        iteration=f"{start} 至 {end}",
        origin=str(period(first)[0]),
    )


def plan_title(path, number):
    """保留标题内部的下划线，避免误用不同编号的模板标题。"""
    fallback = f"{number} 名称待核实"
    if not path:
        return fallback
    if path.suffix == ".md" and "测试计划" in path.stem:
        with path.open(encoding="utf-8-sig") as stream:
            first = stream.readline().strip()
        m = re.fullmatch(
            r"#\s*需求\s*" + re.escape(number) + r"(?!\d)[ _：:-]*(.*?)\s*测试计划(?:[（(]修订\s*\d+[）)])?", first
        )
        if m and m[1].strip(" _"):
            return m[1].strip(" _")
    stem = re.sub(r"^需求\s*" + re.escape(number) + r"(?!\d)[ _-]*", "", path.stem)
    stem = re.sub(r"(?:^|_)(?:测试计划|TAPD任务|需求工作台|测试用例|阶段记录|测试档案)(?:_修订\d+|_\d.*)?$", "", stem)
    return stem.strip(" _") or fallback


def excel_layout(parts):
    """返回固定目录中的需求编号，非法路径返回空串。"""
    if len(parts) not in (4, 5) or parts[0] != "需求" or parts[-1] != "测试用例.xlsx":
        return ""
    if not re.fullmatch("[0-9]{4}", parts[1]) or not re.fullmatch("[0-9]+_.+", parts[-2]):
        return ""
    if len(parts) == 5:
        try:
            validate_iteration(Path(parts[1]) / parts[2])
        except (ValueError, OverflowError):
            return ""
    return parts[-2].partition("_")[0]


def historical_workbooks(root, number=None):
    for path in root.glob("[0-9]" * 8 + "/*.xlsx"):
        if (
            path.name.startswith(("~$", "."))
            or not path.is_file()
            or path.is_symlink()
            or not path.resolve().is_relative_to(root.resolve())
        ):
            continue
        try:
            date.fromisoformat(path.parent.name)
        except ValueError:
            continue
        if number and not re.match(rf"需求{number}(?!\d)", path.name):
            continue
        yield path
    for folder in folders(root, number or "*"):
        path = folder / "测试用例.xlsx"
        if not excel_layout(path.relative_to(root).parts):
            continue
        if path.is_file() and not path.is_symlink() and path.resolve() == path.absolute():
            yield path
