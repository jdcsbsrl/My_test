"""从脱敏轮次记录恢复需求状态。只读扫描报告元数据，不从文件名猜测通过。"""

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone

if __package__:
    from . import requirement_space as space
else:
    import requirement_space as space

ZONE = timezone(timedelta(hours=8))
STATES = {"通过", "部分验证", "失败", "数据不足", "待确认", "需复测", "阻断", "跳过", "未执行"}


def inventory(root, number, index=None):
    """单次调用共享报告快照，独立查询只读取本需求元数据。"""
    if index is not None and "reports" in index:
        return index["reports"].get(number, {})
    reports = root.parent / ".runtime" / "reports"
    pattern = re.compile(r"^(?:requirement_|req_?|需求)([0-9]+)(?!\d)", re.I)
    grouped = {}
    if reports.is_dir():
        base = reports.resolve()
        for path in reports.rglob("*"):
            match = pattern.match(path.name)
            if not match or (index is None and match[1] != number):
                continue
            if path.suffix.lower() not in {".json", ".md", ".log", ".txt", ".jsonl"}:
                continue
            try:
                if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(base):
                    continue
                stat = path.stat()
            except FileNotFoundError:
                continue
            grouped.setdefault(match[1], {})[
                path.relative_to(reports).as_posix()
            ] = f"{stat.st_size}-{stat.st_mtime_ns}"
    if index is not None:
        index["reports"] = grouped
    return grouped.get(number, {})


def evidence_date(value):
    try:
        if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            raise ValueError
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        raise ValueError("人工证据日期必须为有效 YYYY-MM-DD") from None


def validate(batch, number, signatures, files):
    batch = {**batch, "环境": str(batch.get("环境", "")).strip().lower()}
    if "构建版本" in batch and not isinstance(batch["构建版本"], str):
        raise ValueError("构建版本必须为文本")
    if set(batch) - {"需求", "环境", "时间", "轮次", "明细", "已查报告", "构建版本"}:
        raise ValueError("只接收脱敏轮次字段")
    checked = batch.get("已查报告", [])
    if not isinstance(checked, list) or any(f not in files for f in checked):
        raise ValueError("已查报告不属于本需求")
    if batch["需求"] != number or batch["环境"] not in ("test", "uat"):
        raise ValueError("需求编号或环境不一致")
    datetime.strptime(batch["时间"], "%Y-%m-%d %H:%M:%S")
    if (
        not isinstance(batch["轮次"], str)
        or not batch["轮次"].strip()
        or not isinstance(batch["明细"], list)
        or not batch["明细"]
    ):
        raise ValueError("缺少轮次或明细")
    seen = set()
    for row in batch["明细"]:
        if not isinstance(row, dict) or any(not isinstance(v, str) for k, v in row.items() if k != "依据"):
            raise ValueError("明细字段除依据外应为文本")
        if set(row) - {"场景", "方式", "摘要", "依据", "缺陷", "结果", "下一步", "用例", "来源", "日期", "范围"}:
            raise ValueError("只接收脱敏场景字段")
        sid = row["场景"]
        if sid not in signatures or row["结果"] not in STATES:
            raise ValueError("场景或结果无效")
        if row["方式"] not in ("自动化", "人工", "用户确认", "影响分析") or not row["摘要"].strip():
            raise ValueError("缺少验证方式或摘要")
        if row["方式"] in {"人工", "用户确认"}:
            if any(not row.get(k, "").strip() for k in ("来源", "日期", "范围")):
                raise ValueError(f"{sid} 人工证据需要来源、日期、范围")
            evidence_date(row["日期"])
        if row["方式"] == "影响分析" and row["结果"] != "需复测":
            raise ValueError("影响分析不能替代执行")
        refs = row["依据"]
        if not isinstance(refs, list) or not refs or any(name not in files for name in refs):
            raise ValueError("依据须指向本需求的报告文件名")
        bug = row.get("缺陷", "")
        if bug and (not re.fullmatch(r"[\w.-]+", bug) or row["结果"] not in ("失败", "通过")):
            raise ValueError("缺陷须记录失败或原问题复测通过")
        if row["结果"] == "失败" and not bug:
            raise ValueError("失败请标明稳定缺陷编号")
        if row["结果"] not in ("通过", "失败") and not row.get("下一步", "").strip():
            raise ValueError("未完项需要下一步")
        key = (sid, bug)
        if key in seen:
            raise ValueError("同轮同场景请合并重复结论")
        seen.add(key)
    return batch


def restore(root, number, paths, scenes, batch=None, *, index=None):
    signatures = {s["id"]: s["signature"] for s in scenes}
    if not signatures or len(signatures) != len(scenes):
        raise ValueError("计划缺少唯一场景编号")
    prefix = f"需求{number}_测试档案_"
    archives = sorted(p for p in paths if p.name.startswith(prefix) and p.suffix == ".json")
    folder = space.locate(root, number)
    log = space.records(folder) / "execution.jsonl" if folder else None
    stored = space.lines(space.inside(folder, log)) if folder else []
    files = inventory(root, number, index) if archives or stored or batch is not None else {}
    if not archives and not stored and batch is None:
        return {"状态": "没有归档轮次，先核对本需求原始报告，不能判断是否测试"}

    def token(name):
        return hashlib.sha256(name.encode()).hexdigest()

    def digest_of(value):
        return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()

    runs, known = [], {}
    for data in [json.loads(path.read_text(encoding="utf-8")) for path in archives] + stored:
        if data["版本"] not in (1, 2) or data["批次"]["需求"] != number:
            raise ValueError("档案版本或编号异常")
        event = data["批次"]
        checksum = digest_of([event, data["指纹"]])
        fields = ("批次", "指纹", "报告标记") if data["版本"] == 2 else ("批次", "指纹")
        if data["版本"] == 2 or checksum != data["标识"]:
            changed = [k for k in fields if data.get("分项校验", {}).get(k) != digest_of(data[k])]
            if data["版本"] == 2 and data.get("整体校验") != digest_of([2, *(data[k] for k in fields)]):
                changed.append("整体校验")
            if checksum != data["标识"] or changed:
                raise ValueError(f"{event['时间']} {event['轮次']} 校验异常：{changed or ['标识']}")
        normalized = {}
        for name, mark in data["报告标记"].items():
            if re.fullmatch("[0-9a-fA-F]{64}", name):
                key = name.lower()
            elif data["版本"] == 1:
                key = token(name.replace("\\", "/"))
            else:
                raise ValueError("报告标记格式异常")
            if key in normalized and normalized[key] != mark:
                raise ValueError(f"{event['轮次']} 报告标记冲突，请核实原始证据")
            normalized[key] = mark
        data["报告标记"] = normalized
        known.update(normalized)
        runs.append(data)
    baseline = set(runs[0]["报告标记"]) if runs else set()
    if batch is not None:
        batch = validate(batch, number, signatures, files)
        digest = hashlib.sha256(json.dumps([batch, signatures], sort_keys=True).encode()).hexdigest()
        if any(
            r["批次"]["环境"] == batch["环境"] and r["批次"]["时间"] == batch["时间"] and r["标识"] != digest
            for r in runs
        ):
            prior = next(
                r["批次"] for r in runs if r["批次"]["时间"] == batch["时间"] and r["批次"]["环境"] == batch["环境"]
            )
            raise ValueError(
                f"时间冲突：{prior['时间']} {prior['轮次']} 共{len(prior['明细'])}项，与{batch['轮次']}不同"
            )
        if not any(r["标识"] == digest for r in runs):
            refs = {f for row in batch["明细"] for f in row["依据"]}
            # 首次历史盘点只建立元数据基线，不视作这些文件都已验证。
            refs.update(batch.get("已查报告", []))
            marks = files if not runs else {f: files[f] for f in refs}
            if not runs:
                baseline = {token(k) for k in files}
            data = {
                "版本": 2,
                "批次": batch,
                "标识": digest,
                "指纹": signatures,
                "报告标记": {token(k): v for k, v in marks.items()},
            }
            fields = ("批次", "指纹", "报告标记")
            data["分项校验"] = {k: digest_of(data[k]) for k in fields}
            data["整体校验"] = digest_of([2, *(data[k] for k in fields)])
            runs.append(data)
            known.update(data["报告标记"])
        else:
            batch = None
    pending = sorted(name for name, mark in files.items() if known.get(token(name)) != mark)
    runs.sort(key=lambda r: r["批次"]["时间"])
    current = {"test": {}, "uat": {}}
    failures, closures = {}, {}
    defects, history, sources, touched = {}, [], set(), {}
    for run in runs:
        event = run["批次"]
        env, at = event["环境"], event["时间"]
        history.append({k: v for k, v in event.items() if k != "已查报告"})
        for row in event["明细"]:
            sid, bug = row["场景"], row.get("缺陷")
            state = row["结果"]
            sources.update(row["依据"])
            changed = run["指纹"].get(sid) != signatures.get(sid)
            item = {**row, "时间": at, "构建版本": event.get("构建版本", "")}
            if bug:
                if state == "失败":
                    failures[env, sid] = at
                else:
                    closures.setdefault((env, sid), []).append((at, item["构建版本"], changed))
                key = (env, sid, bug)
                if state == "通过" and (key not in defects or defects[key]["时间"] >= at):
                    raise ValueError(f"{bug} 缺少同环境同场景的先前失败")
                defects[key] = {**item, "环境": env, "状态": "未关闭" if state == "失败" else "已关闭"}
            if sid not in signatures:
                continue
            if env == "test" and (bug or state == "需复测"):
                touched[sid] = at
            if bug and state == "通过":
                current[env].setdefault(sid, {**item, "结果": "部分验证", "下一步": "确认原场景其他断言"})
                continue  # 关闭单个问题不能把整个场景判为通过
            if not bug:
                current[env][sid] = (
                    item if not changed else {**item, "结果": "需复测", "下一步": "计划条件或判定变化，复核后重测"}
                )
    for (env, sid), events in closures.items():
        previous = current[env].get(sid)
        if not previous or previous["结果"] != "通过":
            continue
        for at, build, changed in events:
            if at <= previous["时间"]:
                continue
            if changed or previous["时间"] <= failures[env, sid]:
                previous.update(结果="待复核", 下一步="整场景通过早于缺陷或规则变化，先核实修复影响范围")
                break
            if not build.strip() or build != previous["构建版本"]:
                previous.update(结果="待复核", 下一步="先比对整场景与专项复测的构建版本和变更范围")
                break
        else:
            previous["判定依据"] = "整场景已通过，后续无影响该结论的专项变更"
    opened = [b for b in defects.values() if b["状态"] == "未关闭"]
    for b in opened:
        if b["场景"] in signatures:
            current[b["环境"]][b["场景"]] = b
    for sid, row in current["uat"].items():
        verified = current["test"].get(sid, {})
        if row["结果"] == "通过" and (verified.get("结果") != "通过" or row["时间"] <= verified["时间"]):
            row.update(结果="待复核", 下一步="先确认 TEST 有效通过并核实 UAT 部署版本和验证顺序")
    required = set(touched) | {
        s["id"]
        for s in scenes
        if s["priority"] == "P0" or s["fields"].get("UAT复测", "") not in ("", "否", "不复测", "按风险")
    }
    if not required.intersection(signatures):
        required = set(signatures)
    summary = {}
    for env, records in current.items():
        scope = [s for s in signatures if env == "test" or s in required or s in records]
        gaps = [s for s in scope if records.get(s, {}).get("结果") != "通过"]
        summary[env] = {
            "范围": len(scope),
            "通过": len(scope) - len(gaps),
            "待核": gaps,
            "场景": records,
            "已通过": [s for s in scope if s not in gaps],
            "复核建议": {s: records[s].get("下一步") or records[s]["摘要"] for s in gaps if s in records},
        }
    advice = "核对部署、人工记录和版本后评估发布，不能自动放行"
    if pending or opened or summary["test"]["待核"] or sources - files.keys():
        advice = "先核实 TEST 缺口、报告变化及遗留问题，暂不建议发布"
    elif summary["uat"]["待核"]:
        advice = "确认 TEST 通过并部署后，按范围进行 UAT 复测"
    if batch is not None:
        if folder is None:
            raise ValueError("归档前请创建需求目录")
        space.append_event(log, data)
    reviewed = {token(n) for run in runs for n in run["批次"].get("已查报告", [])}
    reviewed.update(token(n) for n in sources)
    return {
        "基线盘点": len(baseline),
        "基线未关联": len(baseline - reviewed),
        "归档批次": len(history),
        "最近一轮": history[-1],
        "累计": summary,
        "缺陷": list(defects.values()),
        "未关闭": len(opened),
        "新增或变更报告": pending,
        "原报告缺失": sorted(sources - files.keys()),
        "发布建议": advice,
        "历史": history,
    }
