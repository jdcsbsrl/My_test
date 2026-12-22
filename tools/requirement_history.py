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


def legacy_failure_evidence(row, sid, reports_root):
    """仅从本地报告中确认旧版部分验证记录是否含失败证据。"""
    refs = row.get("依据", [])
    if isinstance(refs, str):
        refs = [refs]
    for ref in refs if isinstance(refs, list) else []:
        if not isinstance(ref, str):
            continue
        relative = ref.replace("\\", "/")
        parts = relative.split("/")
        if not relative or relative.startswith("/") or any(part in {"", ".", ".."} for part in parts):
            continue
        path = reports_root.joinpath(*parts)
        cursor = reports_root
        if any((cursor := cursor / part).is_symlink() for part in parts):
            continue
        try:
            if not path.resolve().is_relative_to(reports_root.resolve()) or not path.is_file():
                continue
            report = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        rows = report.get("结果", report.get("场景", report.get("results", {}))) if isinstance(report, dict) else {}
        result = rows.get(sid) if isinstance(rows, dict) else None
        if not isinstance(result, dict):
            continue
        if str(result.get("status", result.get("状态", ""))).upper() in {"FAIL", "失败"}:
            return True
        evidence = result.get("checkpoint_evidence", result.get("检查点证据", {}))
        points = evidence.get("checkpoints", []) if isinstance(evidence, dict) else []
        if any(isinstance(point, dict) and str(point.get("status", "")).upper() == "FAIL" for point in points):
            return True
    return False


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
        if set(row) - {
            "场景",
            "方式",
            "摘要",
            "依据",
            "缺陷",
            "结果",
            "下一步",
            "用例",
            "来源",
            "日期",
            "范围",
            "缺陷登记状态",
            "关联历史失败",
            "关联失败时间",
            "缺陷关闭",
        }:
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
        if row.get("缺陷登记状态", "") not in {"", "已关联", "待关联"}:
            raise ValueError("缺陷登记状态必须为已关联或待关联")
        if bug and row.get("缺陷登记状态") not in {None, "", "已关联"}:
            raise ValueError("已关联缺陷必须标记为已关联")
        if (
            row["结果"] == "失败"
            and not bug
            and (row.get("缺陷登记状态") not in {None, "", "待关联"} or not row.get("下一步", "").strip())
        ):
            raise ValueError("未关联缺陷的失败必须标记待关联并提供下一步")
        if row.get("关联历史失败") and (row["结果"] not in ("通过", "失败") or not bug):
            raise ValueError("关联历史失败需要带缺陷编号的失败或通过记录")
        if row.get("关联失败时间"):
            if row.get("关联历史失败") != "是":
                raise ValueError("关联失败时间需要同时确认关联历史失败")
            datetime.strptime(row["关联失败时间"], "%Y-%m-%d %H:%M:%S")
        if row.get("缺陷关闭") and (
            row["结果"] != "通过" or not bug or row.get("缺陷关闭") != "是" or row["方式"] not in ("人工", "用户确认")
        ):
            raise ValueError("正式缺陷关闭需要人工或用户确认的通过记录")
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
    failures, closures, unlinked = {}, {}, {}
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
            item = {
                **row,
                "实际执行结果": state,
                "时间": at,
                "轮次": event["轮次"],
                "构建版本": event.get("构建版本", ""),
            }
            prior_failure = failures.get((env, sid))
            issue_keys = [key for key in unlinked if key[:2] == (env, sid)]
            for issue_key in issue_keys:
                unlinked[issue_key].update(最近执行结果=state, 最近执行时间=at)
            legacy_failure = (
                state == "部分验证"
                and not bug
                and not issue_keys
                and not any(key[:2] == (env, sid) and value["状态"] == "未关闭" for key, value in defects.items())
                and legacy_failure_evidence(row, sid, root.parent / ".runtime/reports")
            )
            if state == "失败" or legacy_failure:
                failures[env, sid] = at
                if not bug:
                    unlinked[env, sid, at] = {
                        "环境": env,
                        "场景": sid,
                        "状态": "待关联",
                        "原始失败": item,
                        "最近执行结果": state,
                        "最近执行时间": at,
                    }
            if bug:
                key = (env, sid, bug)
                previous_defect = defects.get(key)
                if (
                    previous_defect
                    and previous_defect["状态"] == "已关闭"
                    and (state == "失败" or row.get("关联历史失败") == "是")
                ):
                    raise ValueError(f"{bug} 已关闭，请确认重新打开规则或提供新的真实缺陷编号")
                associated = None
                if row.get("关联历史失败") == "是":
                    if not prior_failure or prior_failure >= at or not issue_keys:
                        raise ValueError(f"{bug} 关联前没有同环境历史失败记录")
                    if (env, sid, bug) in defects and defects[env, sid, bug]["状态"] == "未关闭":
                        raise ValueError(f"{bug} 已关联其他未关闭失败，不能重复关联")
                    target_time = row.get("关联失败时间")
                    if len(issue_keys) > 1 and not target_time:
                        raise ValueError(f"{sid} 存在多个待关联失败，请指定关联失败时间")
                    target = (env, sid, target_time) if target_time else issue_keys[0]
                    if target not in unlinked:
                        raise ValueError(f"{sid} 指定的历史失败不存在")
                    associated = unlinked.pop(target)
                close_defect = row.get("缺陷关闭") == "是"
                if state == "通过" and key not in defects and row.get("关联历史失败") != "是":
                    raise ValueError(f"{bug} 复测通过前没有关联的失败记录")
                if close_defect and (
                    key not in defects or defects[key]["状态"] != "未关闭" or defects[key]["时间"] >= at
                ):
                    raise ValueError(f"{bug} 缺陷关闭前没有同环境同编号的未关闭记录")
                if close_defect:
                    closures.setdefault((env, sid), []).append((at, item["构建版本"], changed))
                origin = (
                    associated["原始失败"]
                    if associated
                    else (
                        defects[key]["原始失败"]
                        if key in defects and (defects[key]["状态"] == "未关闭" or state == "通过")
                        else item
                    )
                )
                already_closed = key in defects and defects[key]["状态"] == "已关闭" and state == "通过"
                failure_records = list(previous_defect.get("失败记录", [origin])) if previous_defect else [origin]
                if state == "失败" and item != origin:
                    failure_records.append(item)
                defects[key] = {
                    **item,
                    "环境": env,
                    "状态": "已关闭" if close_defect or already_closed else "未关闭",
                    "原始失败": origin,
                    "失败记录": failure_records,
                    "最近执行结果": state,
                    "最近执行时间": at,
                }
            if sid not in signatures:
                continue
            if env == "test" and (bug or state == "需复测"):
                touched[sid] = at
            if bug and state == "通过":
                if sid not in current[env] or current[env][sid]["结果"] == "失败":
                    current[env][sid] = {**item, "结果": "部分验证", "下一步": "确认原场景其他断言"}
                current[env][sid]["最近专项执行"] = item
                continue  # 关闭单个问题不能把整个场景判为通过
            if not bug or state == "失败":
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
    unresolved = list(unlinked.values()) + opened
    for sid, row in current["uat"].items():
        verified = current["test"].get(sid, {})
        if row["结果"] == "通过" and (
            verified.get("结果") != "通过"
            or row["时间"] <= verified["时间"]
            or any(issue["环境"] == "test" and issue["场景"] == sid for issue in unresolved)
        ):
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
        issue_sids = {
            issue["场景"] for issue in unresolved if issue["环境"] == env or (env == "uat" and issue["环境"] == "test")
        }
        gaps = [s for s in scope if records.get(s, {}).get("结果") != "通过" or s in issue_sids]
        summary[env] = {
            "范围": len(scope),
            "通过": len(scope) - len(gaps),
            "待核": gaps,
            "场景": records,
            "已通过": [s for s in scope if s not in gaps],
            "复核建议": {s: records[s].get("下一步") or records[s]["摘要"] for s in gaps if s in records},
        }
        for issue in unresolved:
            if issue["环境"] == env or (env == "uat" and issue["环境"] == "test"):
                summary[env]["复核建议"][issue["场景"]] = (
                    "先关联真实缺陷编号并复测" if issue["状态"] == "待关联" else "核实缺陷复测并确认正式关闭"
                )
    advice = "核对部署、人工记录和版本后评估发布，不能自动放行"
    if pending or unresolved or summary["test"]["待核"] or sources - files.keys():
        advice = "先核实 TEST 缺口、报告变化及遗留问题，暂不建议发布"
    elif summary["uat"]["待核"]:
        advice = "确认 TEST 通过并部署后，按范围进行 UAT 复测"
    if batch is not None:
        if folder is None:
            raise ValueError("归档前请创建需求目录")
        space.append_event(log, data)
    reviewed = {token(n) for run in runs for n in run["批次"].get("已查报告", [])}
    reviewed.update(token(n) for n in sources)
    result = {
        "基线盘点": len(baseline),
        "基线未关联": len(baseline - reviewed),
        "归档批次": len(history),
        "最近一轮": history[-1],
        "累计": summary,
        "缺陷": list(defects.values()),
        "未解决失败": unresolved,
        "未关闭": len(unresolved),
        "新增或变更报告": pending,
        "原报告缺失": sorted(sources - files.keys()),
        "发布建议": advice,
        "历史": history,
    }
    if batch is not None:
        # 直接归档入口也提供知识待办，失败不得改变已归档的测试结论。
        try:
            if __package__:
                from .requirement_knowledge import summarize
            else:
                from requirement_knowledge import summarize
            stages = space.lines(space.inside(folder, space.records(folder) / "stages.jsonl")) if folder else []
            plans = [p for p in paths if p.name == "测试计划.md" or re.search(r"_测试计划(?:_修订\d+)?\.md$", p.name)]
            archive = {
                "测试档案": result,
                "阶段记录": [e["内容"] for e in stages],
                "最新计划": str(plans[-1]) if plans else None,
            }
            result["知识沉淀"] = summarize(root, number, archive)
        except Exception as exc:
            result["知识沉淀"] = {"状态": "待确认", "问题": f"知识投影失败（{type(exc).__name__}）", "候选": []}
    return result
