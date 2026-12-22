"""需求知识候选、证据水位及只读巡检。正式入库须由调用方单独授权。"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import unicodedata
import uuid
from datetime import datetime
from pathlib import Path, PurePosixPath

if __package__:
    from . import requirement_space as space
else:
    import requirement_space as space

ROOT = Path(__file__).resolve().parents[1]
KINDS = {"业务规则", "页面", "流程", "字段", "公式", "权限", "数据关联", "边界", "测试经验", "自动化经验"}
ACTIONS = {"新增", "更新", "停用", "已覆盖", "无新增"}
RISK = {"L0", "L1", "L2", "L3", "L4"}
PRIORITY = (
    "待确认",
    "待更新",
    "待整理",
    "历史待补漏",
    "已整理",
    "待审核",
    "写入前失败",
    "已发起写入",
    "结果未知",
    "待核验",
    "已审核待入库",
    "已沉淀",
    "已有知识覆盖",
    "无新增知识",
)
CONTENT_FIELDS = (
    "candidate_id",
    "revision",
    "previous_revision",
    "kind",
    "claim",
    "conditions",
    "evidence",
    "action",
    "risk",
    "matches",
    "reason",
    "comparison",
    "effective",
    "lifecycle",
)


def digest(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def number_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,30}", value):
        raise ValueError("需求编号必须为数字字符串")
    return value


def problem_text(exc):
    """错误输出保留定位线索，避免将本机路径或输入值带到工作台。"""
    message = str(exc)
    if re.fullmatch(r"需求 [0-9]+ 知识记录第 [0-9]+ 行损坏，原件保留", message):
        return message
    if isinstance(exc, ValueError) and not re.search(r"[/\\:'\"<>\r\n]", message):
        try:
            return safe_text(message)
        except ValueError:
            pass
    return f"{type(exc).__name__}，请核实档案及目录归属"


def safe_text(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 2000:
        raise ValueError("摘要必须为非空短文本")
    normalized = unicodedata.normalize("NFKC", value)
    if re.search(
        r"(?:密码|口令|令牌|密钥|凭据|会话标识)\s*(?:设置为|设为|为|是)\s*"
        r"[A-Za-z0-9_][A-Za-z0-9_./+=-]*|"
        r"(?<![0-9])[0-9]{11,}(?![0-9])|"
        r"(?<![A-Za-z0-9])(?:SO|PO|ORD)[-_]?[0-9]{5,}(?![A-Za-z0-9])",
        normalized,
        re.IGNORECASE,
    ):
        raise ValueError("摘要含敏感值，请先脱敏")
    if re.search(
        r"[<>\x00-\x1f\x7f]|(?:https?://)|(?:[A-Za-z]:[\\/])|(?:[\w.+-]+@[\w.-]+\.[A-Za-z]{2})|"
        r"(?:password|passwd|pwd|token|secret|authorization|(?:set-)?cookie|"
        r"密码|口令|令牌|密钥|凭据|会话标识)[\"']?\s*[:=]\s*\S|"
        r"\bbearer\s+\S+|\bbasic\s+[A-Za-z0-9+/=]{6,}|"
        r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+|"
        r"(?:\b\d{11,}\b)|(?:\b(?:SO|PO|ORD)[-_]?\d{5,}\b)",
        normalized,
        re.IGNORECASE,
    ):
        raise ValueError("摘要含敏感值或 HTML，请先脱敏")
    return value.strip()


def content_digest(item):
    """候选业务内容的稳定摘要，状态迁移不改变已审核内容。"""
    defaults = {"conditions": [], "evidence": [], "matches": []}
    # 旧档案没有 lifecycle 字段，保留其原有摘要。
    fields = [key for key in CONTENT_FIELDS if key != "lifecycle" or key in item]
    return digest({key: item.get(key, defaults.get(key)) for key in fields})


def lifecycle_scope(item, target=""):
    """将允许的生命周期转换绑定到候选、审核及写入授权。"""
    action = item.get("action")
    if action not in ("新增", "更新", "停用"):
        if "lifecycle" in item:
            raise ValueError("当前动作不允许生命周期转换")
        return None
    default = {
        "新增": {"from": None, "to": "active", "supersedes": []},
        "更新": {"from": "active", "to": "active", "supersedes": []},
    }
    value = item.get("lifecycle", default.get(action))
    if not isinstance(value, dict) or set(value) != {"from", "to", "supersedes"}:
        raise ValueError("维护动作须明确生命周期转换")
    before, after, links = value["from"], value["to"], value["supersedes"]
    # 现有维护校验默认检索不包含 draft 和 superseded。
    statuses = {"active", "deprecated"}
    if (before is not None and not isinstance(before, str)) or not isinstance(after, str):
        raise ValueError("生命周期状态格式错误")
    if (
        not isinstance(links, list)
        or any(not isinstance(x, str) or not re.fullmatch(r"[\w.-]{1,80}", x) for x in links)
        or len(set(links)) != len(links)
        or (target and target in links)
    ):
        raise ValueError("生命周期替代关系错误")
    for link in links:
        safe_text(link)
    if action == "新增":
        valid = before is None and after == "active" and not links
    elif action == "更新":
        valid = before in statuses and after == before and (after == "superseded" or not links)
    else:
        valid = before == "active" and after == "deprecated"
    if not valid or links:
        raise ValueError("生命周期转换与授权动作不符")
    return {"from": before, "to": after, "supersedes": list(links)}


def seal(event):
    value = {k: v for k, v in event.items() if k != "event_digest"}
    return dict(value, event_digest=digest(value))


def review_digest(number, item):
    return digest(
        [
            number,
            item["candidate_id"],
            item["revision"],
            content_digest(item),
            item["evidence_digest"],
            item.get("decision"),
            item.get("target", ""),
        ]
    )


def authorization_scope(number, state, item):
    return dict(
        requirement_id=number,
        candidate_id=item["candidate_id"],
        revision=item["revision"],
        action=item["action"],
        target=item.get("target", ""),
        evidence_digest=state.get("证据摘要"),
        content_digest=content_digest(item),
        review_digest=item.get("review_digest"),
        lifecycle=lifecycle_scope(item, item.get("target", "")),
    )


def safe_ref(value):
    safe_text(value)
    sensitive = re.search(r"(?i)(?:^|/)(?:private|credentials|secrets|logs?|tokens?)(?:/|$)", value)
    sensitive = sensitive or re.search(r"(?i)\.(?:log|har|env|pem|key|sqlite3?|csv|xlsx|zip)$", value)
    if (
        "\\" in value
        or ":" in value
        or value.startswith("/")
        or any(part in ("", ".", "..") for part in value.split("/"))
        or sensitive
        or not re.fullmatch(r"[\w.\-/\u4e00-\u9fff]+", value)
    ):
        raise ValueError("证据引用必须为安全相对路径")
    return str(PurePosixPath(value))


def evidence_snapshot(archive):
    """只纳入业务证据，忽略页面时间和展示顺序。"""
    ledger = archive.get("测试档案", {})
    runs = []
    for run in ledger.get("历史", []):
        details = []
        for item in run.get("明细", []):
            details.append({k: sorted(v) if k == "依据" and isinstance(v, list) else v for k, v in item.items()})
        runs.append(
            {**{k: run.get(k, "") for k in ("时间", "环境", "轮次", "构建版本")}, "明细": sorted(details, key=digest)}
        )
    stages = []
    for text in archive.get("阶段记录", []):
        stages.append(text.strip())
    plan = archive.get("最新计划")
    rules = []
    if plan:
        # 计划只作为设计范围，语义签名由现有计划解析器计算。
        try:
            if __package__:
                from .plan_to_html import parse_plan
            else:
                from plan_to_html import parse_plan
            parsed = parse_plan(Path(plan).read_text(encoding="utf-8-sig"))
            rules = sorted((s["id"], s["signature"]) for s in parsed["scenes"])
        except (OSError, ValueError, KeyError, IndexError):
            rules = ["计划待核实"]
    snapshot = {
        "规则": rules,
        "阶段": sorted(set(stages)),
        "执行": sorted(runs, key=digest),
        "报告变化": sorted(ledger.get("新增或变更报告", [])),
        "缺失报告": sorted(ledger.get("原报告缺失", [])),
    }
    return digest(snapshot), {"计划场景": len(rules), "执行批次": len(runs), "阶段数": len(stages)}


def candidate_stamp(archive, item):
    """有场景关联时仅重核该场景的规则、各环境执行和重新打开事件。"""
    scenes = {e["scenario"] for e in item.get("evidence", []) if e.get("scenario")}
    if not scenes:
        return evidence_snapshot(archive)[0]
    rules = []
    if archive.get("最新计划"):
        try:
            if __package__:
                from .plan_to_html import parse_plan
            else:
                from plan_to_html import parse_plan
            plan = parse_plan(Path(archive["最新计划"]).read_text(encoding="utf-8-sig"))
            rules = sorted((s["id"], s["signature"]) for s in plan["scenes"] if s["id"] in scenes)
        except (OSError, ValueError, KeyError, IndexError):
            rules = ["计划待核实"]
    runs = []
    for run in archive.get("测试档案", {}).get("历史", []):
        details = [d for d in run.get("明细", []) if d.get("场景") in scenes]
        if details:
            runs.append([run.get(k, "") for k in ("时间", "环境", "轮次", "构建版本")] + [sorted(details, key=digest)])
    triggers = {"待复测", "待修复", "待确认", "开发中", "已取消"}
    if item.get("kind") not in ("测试经验", "自动化经验"):
        triggers.add("已发布")
    reopened = [s for s in archive.get("阶段记录", []) if s.splitlines() and s.splitlines()[0].lstrip("# ") in triggers]
    return digest([rules, sorted(runs, key=digest), sorted(set(reopened))])


def evidence_scenarios(archive):
    """需求级核对范围同时包含计划场景和已归档场景。"""
    scenes = {d.get("场景", "") for run in archive.get("测试档案", {}).get("历史", []) for d in run.get("明细", [])}
    if archive.get("最新计划"):
        try:
            if __package__:
                from .plan_to_html import parse_plan
            else:
                from plan_to_html import parse_plan
            plan = parse_plan(Path(archive["最新计划"]).read_text(encoding="utf-8-sig"))
            scenes.update(s["id"] for s in plan["scenes"])
        except (OSError, ValueError, KeyError, IndexError):
            pass
    return sorted(s for s in scenes if isinstance(s, str) and re.fullmatch(r"S[0-9]+", s))


def archive_for(root, number, *, index=None):
    if __package__:
        from .plan_to_html import _dossier
    else:
        from plan_to_html import _dossier
    return _dossier(root, number_id(number), personal=False, index=index)


def event_path(root, number):
    folder = space.locate(root, number_id(number))
    if not folder:
        raise ValueError("未定位唯一固定需求目录，请核实历史归属")
    return space.inside(folder, space.records(folder) / "knowledge.jsonl")


def read_events(root, number):
    try:
        path = event_path(root, number)
    except ValueError:
        raise
    if not path.exists():
        return []
    result, starts, receipts, latest = [], {}, {}, {}
    for line_no, line in enumerate(path.read_text(encoding="utf8").splitlines(), 1):
        try:
            event = json.loads(line)
            if not isinstance(event, dict) or event.get("schema_version") != 1 or event.get("requirement_id") != number:
                raise ValueError()
            if "event_digest" in event and seal(event)["event_digest"] != event["event_digest"]:
                raise ValueError()
            if event.get("event") in (
                "preflight_failed",
                "write_started",
                "write_receipt",
                "write_unknown",
                "comparison",
            ) and not event.get("event_digest"):
                raise ValueError()
            if event.get("event") not in (
                "candidate",
                "review",
                "applied",
                "verify_pending",
                "watermark",
                "notification",
                "preflight_failed",
                "write_started",
                "write_receipt",
                "write_unknown",
                "comparison",
            ):
                raise ValueError()
            datetime.fromisoformat(event["at"])
            if event["event"] in (
                "candidate",
                "review",
                "applied",
                "verify_pending",
                "preflight_failed",
                "write_started",
                "write_receipt",
                "write_unknown",
            ):
                allowed = {
                    "schema_version",
                    "requirement_id",
                    "event",
                    "at",
                    "candidate_id",
                    "revision",
                    "previous_revision",
                    "kind",
                    "claim",
                    "conditions",
                    "evidence",
                    "action",
                    "risk",
                    "matches",
                    "status",
                    "reason",
                    "comparison",
                    "effective",
                    "lifecycle",
                    "evidence_digest",
                    "request_digest",
                    "decision",
                    "target",
                    "written_target",
                    "verified_at",
                    "event_digest",
                    "content_digest",
                    "review_digest",
                    "write_id",
                    "receipt_digest",
                }
                if set(event) - allowed or event.get("status") not in (
                    "已整理",
                    "待审核",
                    "待确认",
                    "无新增知识",
                    "待核验",
                    "已沉淀",
                    "已审核待入库",
                    "写入前失败",
                    "已发起写入",
                    "结果未知",
                    "已有知识覆盖",
                ):
                    raise ValueError()
                for key in ("claim", "reason", "target", "effective"):
                    if event.get(key):
                        safe_text(event[key])
                for value in event.get("conditions", []):
                    safe_text(value)
                for evidence in event.get("evidence", []):
                    for key, value in evidence.items():
                        safe_ref(value) if key == "source" else safe_text(value)
                for match in event.get("matches", []):
                    for value in match.values():
                        safe_text(value)
                if event.get("written_target") and set(event["written_target"]) != {"rule_id", "version"}:
                    raise ValueError()
                for value in (event.get("written_target") or {}).values():
                    safe_text(value)
                if event.get("decision") not in (None, "通过", "待确认", "已覆盖"):
                    raise ValueError()
                for key in ("content_digest", "review_digest", "receipt_digest", "write_id"):
                    if key in event and not re.fullmatch(
                        r"[a-f0-9]{32}" if key == "write_id" else r"[a-f0-9]{64}", event[key]
                    ):
                        raise ValueError()
                if "verified_at" in event:
                    datetime.fromisoformat(event["verified_at"])
                for key in ("evidence_digest", "request_digest"):
                    if not re.fullmatch(r"[a-f0-9]{64}", event.get(key, "")):
                        raise ValueError()
                fields = {
                    "candidate_id",
                    "revision",
                    "kind",
                    "claim",
                    "conditions",
                    "evidence",
                    "action",
                    "risk",
                    "matches",
                    "reason",
                    "previous_revision",
                    "comparison",
                    "effective",
                    "lifecycle",
                }
                payload = {k: v for k, v in event.items() if k in fields}
                payload["status"] = (
                    event["status"] if event["status"] in ("已整理", "待审核", "待确认", "无新增知识") else "已整理"
                )
                validate_candidate(payload)
                if event.get("content_digest") and event["content_digest"] != content_digest(event):
                    raise ValueError()
                if event.get("review_digest") and event["review_digest"] != review_digest(number, event):
                    raise ValueError()
                if not re.fullmatch(r"K[0-9]{2,6}", event.get("candidate_id", "")):
                    raise ValueError()
            elif event["event"] == "comparison":
                validate_comparison(event)
            elif event["event"] == "watermark":
                safe_text(event["reason"])
                if not re.fullmatch(r"[a-f0-9]{64}", event.get("evidence_digest", "")):
                    raise ValueError()
                if any(not isinstance(s, str) or not re.fullmatch(r"S[0-9]+", s) for s in event.get("scenarios", [])):
                    raise ValueError()
            if event["event"] in ("write_started", "write_receipt", "write_unknown", "applied"):
                wid = event.get("write_id")
                identity = (event.get("candidate_id"), event.get("revision"), event.get("review_digest"))
                if event["event"] == "write_started":
                    if not wid or wid in starts:
                        raise ValueError()
                    starts[wid] = identity
                elif event.get("event_digest"):
                    if not wid or starts.get(wid) != identity:
                        raise ValueError()
                    if event["event"] == "write_receipt":
                        if not event.get("written_target") or wid in receipts:
                            raise ValueError()
                        receipts[wid] = (event["event_digest"], event["written_target"])
                    if event["event"] == "applied" and receipts.get(wid) != (
                        event.get("receipt_digest"),
                        event.get("written_target"),
                    ):
                        raise ValueError()
            if event["event"] in (
                "candidate",
                "review",
                "preflight_failed",
                "write_started",
                "write_receipt",
                "write_unknown",
                "applied",
            ):
                cid = event["candidate_id"]
                prior = latest.get(cid)
                if event.get("event_digest") and event["event"] != "candidate":
                    if (
                        not prior
                        or prior["revision"] != event["revision"]
                        or content_digest(prior) != content_digest(event)
                        or prior["evidence_digest"] != event["evidence_digest"]
                    ):
                        raise ValueError()
                    allowed_prior = {
                        "review": ("candidate", "review"),
                        "preflight_failed": ("review", "preflight_failed"),
                        "write_started": ("review", "preflight_failed"),
                        "write_receipt": ("write_started",),
                        "write_unknown": ("write_started",),
                        "applied": ("write_receipt",),
                    }
                    if prior["event"] not in allowed_prior[event["event"]]:
                        raise ValueError()
                    if event["event"] != "review" and prior.get("review_digest") != event.get("review_digest"):
                        raise ValueError()
                latest[cid] = event
            result.append(event)
        except (ValueError, TypeError, AttributeError, KeyError):
            raise ValueError(f"需求 {number} 知识记录第 {line_no} 行损坏，原件保留") from None
    return result


def summarize(root, number, archive=None):
    number_id(number)
    try:
        archive = archive if archive is not None else archive_for(root, number)
        stamp, counts = evidence_snapshot(archive)
        folder = space.locate(root, number)
        events = read_events(root, number) if folder else []
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return {"状态": "待确认", "问题": problem_text(exc), "候选": []}
    latest, watermark, comparisons = {}, None, {}
    for event in events:
        if event.get("event") == "watermark":
            watermark = event
        elif event.get("event") == "comparison":
            comparisons[(event["candidate_id"], event["revision"])] = event
        elif event.get("event") in (
            "candidate",
            "review",
            "applied",
            "verify_pending",
            "preflight_failed",
            "write_started",
            "write_receipt",
            "write_unknown",
        ):
            latest[event["candidate_id"]] = event
    candidates = []
    for event in latest.values():
        item = dict(event)
        if item.get("event") != "candidate" and (not item.get("event_digest") or not item.get("review_digest")):
            item["display_status"] = "待确认"
        elif item.get("evidence_digest") != candidate_stamp(archive, item):
            item["display_status"] = "待更新"
        else:
            item["display_status"] = item.get("status", "已整理")
        candidates.append(item)
    stage = archive.get("阶段记录", [])
    last_stage = stage[-1].splitlines()[0].lstrip("# ") if stage else ""
    if last_stage == "已取消":
        status = "已取消"
    elif candidates:
        states = {c["display_status"] for c in candidates}
        status = next((s for s in PRIORITY if s in states), "待确认")
        if states <= {"已沉淀", "已有知识覆盖", "无新增知识"}:
            if watermark and watermark.get("evidence_digest") == stamp:
                status = "已沉淀" if "已沉淀" in states else "无新增知识"
            else:
                status = "待整理"
        elif watermark and watermark.get("evidence_digest") != stamp and status in ("已沉淀", "无新增知识"):
            status = "待整理"
    elif watermark and watermark.get("evidence_digest") == stamp:
        status = "无新增知识" if watermark.get("status") == "无新增知识" else "待整理"
    elif watermark:
        status = "待更新"
    elif last_stage in ("已发布", "UAT通过"):
        status = "历史待补漏"
    elif counts["执行批次"] or last_stage in ("test通过", "UAT通过", "已发布"):
        status = "待整理"
    else:
        status = "未到整理阶段"
    covered = {e.get("scenario") for c in candidates for e in c.get("evidence", []) if e.get("scenario")}
    observed = set(evidence_scenarios(archive))
    reviewed = set(watermark.get("scenarios", [])) if watermark else set()
    uncovered = []
    if not watermark or watermark.get("evidence_digest") != stamp:
        uncovered = sorted(observed - covered - reviewed)
    if candidates and uncovered and status not in ("已取消", "待确认", "待更新"):
        status = "待整理"
    draft = []
    if status in ("待整理", "历史待补漏", "待更新"):
        for run in archive.get("测试档案", {}).get("历史", []):
            for detail in run.get("明细", []):
                sid = detail.get("场景", "")
                if re.fullmatch(r"S[0-9]+", sid) and run.get("环境") in ("test", "uat"):
                    try:
                        draft.append(
                            {
                                "环境": run["环境"],
                                "场景": sid,
                                "结果": safe_text(detail.get("结果", "")),
                                "来源": "归档轮次",
                                "时间": safe_text(run.get("时间", "")),
                            }
                        )
                    except ValueError:
                        continue
    saved = []
    current_candidates = {c["candidate_id"]: c for c in candidates}
    for (cid, rev), event in comparisons.items():
        current = current_candidates.get(cid)
        saved.append(
            dict(
                event,
                stale=not current
                or current["display_status"] == "待更新"
                or current["revision"] != rev
                or content_digest(current) != event["content_digest"]
                or current["evidence_digest"] != event["evidence_digest"],
            )
        )
    actions = []
    action_map = {
        "待确认": ("核实冲突", "证据或审核待确认"),
        "待更新": ("更新受影响候选", "证据变化"),
        "已整理": ("完成比对", "比对未完成"),
        "待审核": ("审核候选", "等待决策"),
        "已审核待入库": ("授权入库", "等待维护授权"),
        "写入前失败": ("修复前置检查", "维护未发起"),
        "已发起写入": ("核实写入结果", "维护结果未知"),
        "结果未知": ("核实写入结果", "维护结果未知"),
        "待核验": ("核验写入", "等待检索核验"),
    }
    if status != "已取消":
        for item in candidates:
            action = action_map.get(item["display_status"])
            if action:
                actions.append(
                    dict(候选=item["candidate_id"], 修订=item["revision"], 动作=action[0], 问题类型=action[1])
                )
        for comparison in saved:
            if not comparison["stale"] and comparison["状态"] == "比对未完成":
                actions.append(
                    dict(
                        候选=comparison["candidate_id"],
                        修订=comparison["revision"],
                        动作="重新比对",
                        问题类型="检索异常",
                    )
                )
        if status in ("待整理", "历史待补漏") or uncovered or (watermark and watermark.get("evidence_digest") != stamp):
            actions.append(dict(候选="", 修订=0, 动作="整理证据", 问题类型="需求证据未核对"))
    elif any(c.get("status") == "已沉淀" for c in candidates):
        actions.append(dict(候选="", 修订=0, 动作="核实取消影响", 问题类型="已入库需求取消"))
    return {
        "状态": status,
        "证据摘要": stamp,
        "证据数量": counts,
        "候选": candidates,
        "比对记录": saved,
        "待办动作": sorted({a["动作"] for a in actions}),
        "待办明细": sorted(actions, key=digest),
        "草稿线索": draft,
        "已核对摘要": watermark.get("evidence_digest") if watermark else None,
        "缺口": [] if counts["执行批次"] else ["缺执行轮次，不能推定测试通过"],
        "取消后需核实": (
            [c["candidate_id"] for c in candidates if c.get("status") == "已沉淀"] if status == "已取消" else []
        ),
    }


def validate_candidate(data):
    if not isinstance(data, dict):
        raise ValueError("候选必须为对象")
    allowed = {
        "candidate_id",
        "revision",
        "kind",
        "claim",
        "conditions",
        "evidence",
        "action",
        "risk",
        "matches",
        "status",
        "reason",
        "previous_revision",
        "comparison",
        "effective",
        "lifecycle",
    }
    if set(data) - allowed:
        raise ValueError("候选含未知字段")
    cid = data.get("candidate_id", "")
    if not isinstance(cid, str) or not re.fullmatch(r"K[0-9]{2,6}", cid):
        raise ValueError("候选 ID 格式错误")
    if type(data.get("revision")) is not int or data["revision"] < 1:
        raise ValueError("修订号必须为正整数")
    if data.get("kind") not in KINDS or data.get("action") not in ACTIONS or data.get("risk") not in RISK:
        raise ValueError("候选类型、动作或风险错误")
    result = dict(data, claim=safe_text(data.get("claim")))
    if "lifecycle" in data:
        lifecycle_scope(data)
    conditions = data.get("conditions", [])
    evidence = data.get("evidence", [])
    if not isinstance(conditions, list) or not isinstance(evidence, list) or not evidence:
        raise ValueError("候选必须包含证据列表")
    result["conditions"] = [safe_text(c) for c in conditions]
    result["evidence"] = []
    for e in evidence:
        if not isinstance(e, dict) or set(e) - {"env", "batch", "scenario", "result", "source", "type"}:
            raise ValueError("证据字段错误")
        if e.get("env") not in ("test", "uat", "人工", "需求", "用户确认", "推断"):
            raise ValueError("证据环境或来源类型错误")
        if e.get("result") not in ("通过", "失败", "部分验证", "已确认", "设计范围", "推断"):
            raise ValueError("证据结论错误")
        result["evidence"].append({k: safe_ref(v) if k == "source" else safe_text(v) for k, v in e.items()})
        if not all(k in e for k in ("source", "result")):
            raise ValueError("证据缺少来源或结论")
    if data.get("status", "已整理") not in ("已整理", "待审核", "待确认", "无新增知识"):
        raise ValueError("候选状态不可直接标为已沉淀")
    result["status"] = data.get("status", "已整理")
    if "reason" in data:
        result["reason"] = safe_text(data["reason"])
    if "effective" in data:
        result["effective"] = safe_text(data["effective"])
    matches = data.get("matches", [])
    if not isinstance(matches, list):
        raise ValueError("匹配列表错误")
    result["matches"] = []
    for match in matches:
        fields = {"file", "rule_id", "title", "lifecycle", "basis", "difference", "version"}
        if not isinstance(match, dict) or set(match) - fields:
            raise ValueError("匹配字段错误")
        result["matches"].append({k: safe_text(v) for k, v in match.items()})
    if result["status"] == "待审核" and not result["matches"] and data["action"] != "新增":
        raise ValueError("更新或停用须有目标比对依据")
    if "comparison" in data and data["comparison"] not in ("已核对", "比对未完成"):
        raise ValueError("比对状态错误")
    if result["status"] == "待审核" and (
        data.get("comparison") != "已核对"
        or not data.get("reason")
        or not any(e["result"] in ("通过", "已确认") and e["env"] not in ("推断", "需求") for e in result["evidence"])
    ):
        raise ValueError("提交审核须有已核对的差异说明和验证依据")
    if result["status"] == "无新增知识" and not data.get("reason"):
        raise ValueError("无新增须保留核对理由")
    if result["status"] == "无新增知识" and data.get("comparison") != "已核对":
        raise ValueError("无新增须完成比对")
    if data["risk"] == "L4" and result["status"] != "待确认":
        raise ValueError("证据矛盾须待确认")
    if data["kind"] in ("测试经验", "自动化经验") and data["risk"] not in ("L1", "L4"):
        raise ValueError("测试经验须单独整理")
    if (data["kind"] in ("权限", "公式") or data["action"] in ("更新", "停用")) and data["risk"] not in ("L3", "L4"):
        raise ValueError("权限、公式及规则变更须逐条审核")
    return result


def record(root, number, items):
    number_id(number)
    if not isinstance(items, list):
        items = [items]
    if not items:
        raise ValueError("候选批次为空")
    validated = [validate_candidate(item) for item in items]
    for item in validated:
        if item["action"] in ("新增", "更新") and "lifecycle" not in item:
            item["lifecycle"] = lifecycle_scope(item)
    if len({c["candidate_id"] for c in validated}) != len(validated):
        raise ValueError("批次候选 ID 重复")
    with space.writer(root):
        path = event_path(root, number)
        archive = archive_for(root, number)
        current = summarize(root, number, archive)
        if "问题" in current or current["状态"] == "已取消":
            raise ValueError("需求档案异常或已取消")
        events = read_events(root, number)
        latest = {
            e["candidate_id"]: e
            for e in events
            if e.get("event")
            in (
                "candidate",
                "review",
                "applied",
                "verify_pending",
                "preflight_failed",
                "write_started",
                "write_receipt",
                "write_unknown",
            )
        }
        pending = []
        for item in validated:
            prior = latest.get(item["candidate_id"])
            if prior and prior.get("event") in ("write_started", "write_unknown", "write_receipt", "verify_pending"):
                raise ValueError("维护结果尚未核实，须先核验原写入")
            payload = {k: v for k, v in item.items() if k != "previous_revision"}
            item_stamp = candidate_stamp(archive, item)
            request = digest([payload, item_stamp])
            if prior and prior.get("request_digest") == request:
                continue
            if prior and (
                item["revision"] != prior["revision"] + 1 or item.get("previous_revision") != prior["revision"]
            ):
                raise ValueError("候选版本已变化，请恢复最新版本后追加修订")
            if not prior and (item["revision"] != 1 or item.get("previous_revision") not in (None, 0)):
                raise ValueError("首次候选版本必须为 1")
            event = dict(
                payload,
                schema_version=1,
                requirement_id=number,
                event="candidate",
                at=datetime.now(space.ZONE).isoformat(),
                evidence_digest=item_stamp,
                request_digest=request,
                previous_revision=item.get("previous_revision"),
            )
            event["content_digest"] = content_digest(event)
            pending.append(seal(event))
        if pending:
            # 整批验证完成后一次原子替换，避免部分写入。
            previous = path.read_bytes() if path.exists() else b""
            body = b"".join(json.dumps(e, ensure_ascii=False).encode() + b"\n" for e in pending)
            space.atomic(path, previous.rstrip(b"\n") + (b"\n" if previous else b"") + body)
    return {"新增或更新": len(pending), "需求": number}


def compare(candidate, retriever, keywords):
    """只读检索。命中仅为比对线索，业务等价及冲突由审核确认。"""
    item = validate_candidate(candidate)
    if not isinstance(keywords, list) or not keywords:
        raise ValueError("比对需要明确的业务关键词")
    matches = {}
    try:
        for word in keywords:
            for hit in retriever.search_business_rules(safe_text(word), include_history=True):
                key = (str(hit.get("file_id", "")), str(hit.get("rule_id", "")))
                if not all(key):
                    continue
                match = {
                    "file": str(hit.get("file_title", key[0])),
                    "rule_id": key[1],
                    "title": str(hit.get("title") or hit.get("file_title") or key[0]),
                    "lifecycle": str(hit.get("lifecycle_status", "unknown")),
                    "basis": "关键词命中 " + word,
                    "version": str(hit.get("version") or "未标版本"),
                    "difference": "条件与行为需人工核对",
                }
                matches[key] = {k: safe_text(v) for k, v in match.items()}
    except (OSError, ValueError, RuntimeError, TypeError):
        return {"状态": "比对未完成", "匹配": list(matches.values()), "建议": "核实检索服务后重试"}
    return {
        "状态": "待人工核对",
        "匹配": list(matches.values()),
        "建议": "核对条件、生命周期和差异" if matches else "核实无覆盖后决定新增",
    }


def validate_comparison(event):
    allowed = {
        "schema_version",
        "requirement_id",
        "event",
        "at",
        "event_digest",
        "candidate_id",
        "revision",
        "content_digest",
        "evidence_digest",
        "keywords",
        "状态",
        "匹配",
        "建议",
    }
    if (
        set(event) - allowed
        or not re.fullmatch(r"K[0-9]{2,6}", event.get("candidate_id", ""))
        or type(event.get("revision")) is not int
        or event["revision"] < 1
        or not re.fullmatch(r"[a-f0-9]{64}", event.get("content_digest", ""))
        or not re.fullmatch(r"[a-f0-9]{64}", event.get("evidence_digest", ""))
        or event.get("状态") not in ("待人工核对", "比对未完成")
    ):
        raise ValueError("比对记录格式错误")
    if not isinstance(event.get("keywords"), list) or not event["keywords"]:
        raise ValueError("比对缺少关键词")
    for word in event["keywords"]:
        safe_text(word)
    if not isinstance(event.get("匹配"), list):
        raise ValueError("比对结果格式错误")
    for match in event["匹配"]:
        if not isinstance(match, dict) or set(match) - {
            "file",
            "rule_id",
            "title",
            "lifecycle",
            "basis",
            "difference",
            "version",
        }:
            raise ValueError("比对匹配格式错误")
        for value in match.values():
            safe_text(value)
    safe_text(event["建议"])


def save_comparison(root, number, item, result, keywords):
    with space.writer(root):
        state = summarize(root, number)
        current = next((c for c in state["候选"] if c["candidate_id"] == item["candidate_id"]), None)
        if (
            not current
            or current["revision"] != item["revision"]
            or content_digest(current) != content_digest(item)
            or current.get("evidence_digest") != item.get("evidence_digest")
            or current["display_status"] == "待更新"
        ):
            raise ValueError("候选或证据已变化，请重新比对")
        event = dict(
            result,
            event="comparison",
            candidate_id=current["candidate_id"],
            revision=current["revision"],
            content_digest=content_digest(current),
            evidence_digest=current["evidence_digest"],
            keywords=list(keywords),
        )
        validate_comparison(event)
        comparable = {key: value for key, value in event.items()}
        for old in state.get("比对记录", []):
            if all(old.get(key) == value for key, value in comparable.items()):
                return False
        append_locked(root, number, event)
    return True


def append_locked(root, number, event):
    """调用方持有 writer 锁。"""
    path = event_path(root, number)
    space.append_event(
        path, seal(dict(event, schema_version=1, requirement_id=number, at=datetime.now(space.ZONE).isoformat()))
    )


def mark_no_new(root, number, reason, evidence_digest):
    """明确核对全部相关证据后记录无新增水位。"""
    reason = safe_text(reason)
    with space.writer(root):
        archive = archive_for(root, number)
        state = summarize(root, number, archive)
        if (
            not evidence_digest
            or "问题" in state
            or state.get("证据摘要") != evidence_digest
            or state["状态"] == "已取消"
            or not any(state.get("证据数量", {}).values())
        ):
            raise ValueError("证据已变化或需求已取消，请重新核对")
        if any(c.get("display_status") not in ("无新增知识", "已有知识覆盖", "已沉淀") for c in state["候选"]):
            raise ValueError("仍有未闭环候选")
        events = read_events(root, number)
        if any(
            e.get("event") == "watermark" and e.get("evidence_digest") == evidence_digest and e.get("reason") == reason
            for e in events
        ):
            return False
        append_locked(
            root,
            number,
            dict(
                event="watermark",
                status="已核对" if state["候选"] else "无新增知识",
                reason=reason,
                evidence_digest=evidence_digest,
                scenarios=evidence_scenarios(archive),
            ),
        )
    return True


def review_candidate(root, number, candidate_id, revision, decision, target=""):
    """审核决定与入库授权分离。"""
    if decision not in ("通过", "待确认", "已覆盖"):
        raise ValueError("审核决定错误")
    with space.writer(root):
        state = summarize(root, number)
        item = next((c for c in state["候选"] if c["candidate_id"] == candidate_id), None)
        if (
            item
            and item["revision"] == revision
            and item.get("event") == "review"
            and item.get("review_digest")
            and item.get("decision") == decision
            and item.get("target") == target
            and item["display_status"] != "待更新"
        ):
            return False
        if not item or item["revision"] != revision or item["display_status"] not in ("已整理", "待审核", "待确认"):
            raise ValueError("候选版本或证据已变化")
        if decision == "通过" and (
            item["risk"] == "L4" or item["status"] == "待确认" or item["action"] in ("已覆盖", "无新增")
        ):
            raise ValueError("请先解决冲突或记录核对结论")
        if decision == "已覆盖" and (item["action"] != "已覆盖" or not target or item["risk"] == "L4"):
            raise ValueError("已有覆盖须核对目标规则且无冲突")
        if decision in ("通过", "已覆盖"):
            fields = {
                "candidate_id",
                "revision",
                "kind",
                "claim",
                "conditions",
                "evidence",
                "action",
                "risk",
                "matches",
                "reason",
                "previous_revision",
                "comparison",
                "effective",
                "lifecycle",
            }
            validate_candidate(dict({k: v for k, v in item.items() if k in fields}, status="待审核"))
            if decision == "通过":
                if "lifecycle" not in item:
                    raise ValueError("旧候选须先追加生命周期修订")
                lifecycle = lifecycle_scope(item, target)
                if item["action"] in ("更新", "停用") and not any(
                    m.get("rule_id") == target and m.get("lifecycle") == lifecycle["from"] for m in item["matches"]
                ):
                    raise ValueError("目标规则生命周期与审核范围不符")
            archive = archive_for(root, number)
            runs = archive.get("测试档案", {}).get("历史", [])
            for evidence in item["evidence"]:
                if evidence["env"] not in ("test", "uat"):
                    continue
                if not any(
                    run.get("环境") == evidence["env"]
                    and (not evidence.get("batch") or run.get("轮次") == evidence["batch"])
                    and any(
                        d.get("场景") == evidence.get("scenario")
                        and d.get("结果") == evidence["result"]
                        and (evidence["source"] == "execution.jsonl" or evidence["source"] in d.get("依据", []))
                        for d in run.get("明细", [])
                    )
                    for run in runs
                ):
                    raise ValueError("候选的环境、轮次、场景或结论缺少对应归档证据")
        if item["action"] in ("更新", "停用") and not target:
            raise ValueError("更新或停用需要明确目标")
        if target:
            safe_text(target)
            if not any(m.get("rule_id") == target for m in item["matches"]):
                raise ValueError("目标不在候选比对记录中")
        event = {k: v for k, v in item.items() if k not in ("display_status", "at")}
        event.update(
            event="review",
            status={"通过": "已审核待入库", "已覆盖": "已有知识覆盖", "待确认": "待确认"}[decision],
            decision=decision,
            target=target,
        )
        event["content_digest"] = content_digest(event)
        event["review_digest"] = review_digest(number, event)
        append_locked(root, number, event)
    return True


def apply_authorized(root, number, candidate_id, revision, authorization, writer, verify):
    """单独授权后执行。只有持久化写入回执才允许检索核验完成。"""

    def checked():
        state = summarize(root, number)
        item = next((c for c in state["候选"] if c["candidate_id"] == candidate_id), None)
        if not item or item["revision"] != revision or state["状态"] == "已取消":
            raise ValueError("候选或授权版本不符")
        if "lifecycle" not in item:
            raise ValueError("旧审核须先追加生命周期修订并重新审核")
        if authorization != authorization_scope(number, state, item):
            raise ValueError("授权范围或已审核内容不符")
        if (
            not item.get("review_digest")
            or item["review_digest"] != review_digest(number, item)
            or item.get("content_digest") != content_digest(item)
            or item.get("decision") != "通过"
        ):
            raise ValueError("候选缺少有效审核或内容已变化")
        if item["display_status"] == "待更新":
            raise ValueError("证据已变化，须重新审核")
        return item

    def transition(item, event, status, **extra):
        value = {k: v for k, v in item.items() if k not in ("display_status", "at", "event_digest")}
        value.update(event=event, status=status, **extra)
        append_locked(root, number, value)
        return value

    with space.writer(root):
        item = checked()
        event = item.get("event")
        if event == "applied":
            return "已沉淀"
        if event in ("write_started", "write_unknown", "verify_pending"):
            return "结果未知"
        if event == "write_receipt":
            receipt = item.get("written_target")
            if not receipt or not item.get("write_id"):
                return "结果未知"
            should_write = False
        elif event in ("review", "preflight_failed"):
            should_write = True
        else:
            raise ValueError("候选尚未审核通过")

    if should_write:
        # 前置检查失败没有发起维护操作，允许修正原因后重试。
        try:
            prepared = writer.prepare(dict(authorization), dict(item)) if hasattr(writer, "prepare") else None
        except Exception:
            with space.writer(root):
                latest = checked()
                if latest.get("event") in ("review", "preflight_failed"):
                    transition(latest, "preflight_failed", "写入前失败")
            return "写入前失败"
        with space.writer(root):
            latest = checked()
            if latest.get("event") not in ("review", "preflight_failed"):
                return "结果未知"
            write_id = uuid.uuid4().hex
            started = transition(latest, "write_started", "已发起写入", write_id=write_id)
        try:
            if hasattr(writer, "write_prepared"):
                target = writer.write_prepared(prepared)
            else:
                target = writer(dict(authorization), dict(started))
            if not isinstance(target, dict) or not target.get("rule_id") or not target.get("version"):
                raise ValueError("缺少维护回执")
            receipt = {k: safe_text(target[k]) for k in ("rule_id", "version")}
        except Exception:
            with space.writer(root):
                latest = checked()
                if latest.get("event") == "write_started" and latest.get("write_id") == write_id:
                    transition(latest, "write_unknown", "结果未知")
            return "结果未知"
        with space.writer(root):
            latest = checked()
            if latest.get("event") != "write_started" or latest.get("write_id") != write_id:
                return "结果未知"
            transition(latest, "write_receipt", "待核验", written_target=receipt)
    # 只有已保存的成功回执允许重试核验。
    with space.writer(root):
        item = checked()
        if item.get("event") != "write_receipt":
            return "已沉淀" if item.get("event") == "applied" else "结果未知"
        receipt = item.get("written_target")
        receipt_digest = item["event_digest"]
    try:
        result = verify(dict(authorization), receipt)
    except Exception:
        return "待核验"
    if (
        not isinstance(result, dict)
        or not result.get("verified")
        or result.get("lifecycle") != authorization.get("lifecycle")
    ):
        return "待核验"
    if not receipt or any(result.get(key) != value for key, value in receipt.items()):
        return "待核验"
    with space.writer(root):
        latest = checked()
        if latest.get("event") == "applied":
            return "已沉淀"
        if latest.get("event") != "write_receipt" or latest.get("event_digest") != receipt_digest:
            return "待核验"
        transition(
            latest, "applied", "已沉淀", receipt_digest=receipt_digest, verified_at=datetime.now(space.ZONE).isoformat()
        )
    return "已沉淀"


class MaintenanceAdapter:
    """单独授权后的维护适配器。仅接受已审核的暂存文件及固定摘要。

    更新时通过检索 API 核对原文，确保暂存文件仅改变目标规则。
    本模块的查询和巡检不会创建或调用此适配器。
    """

    def __init__(self, root, scope, source, source_digest, title, retriever_factory, *, runner=subprocess.run):
        self.root = root
        self.scope = dict(scope)
        self.source = Path(source)
        self.source_digest = source_digest
        self.title = safe_text(title)
        if (
            not re.fullmatch(r"[\w\u4e00-\u9fff -]+", self.title)
            or self.title.strip() != self.title
            or self.title.upper()
            in {"CON", "PRN", "AUX", "NUL", *[f"COM{i}" for i in range(1, 10)], *[f"LPT{i}" for i in range(1, 10)]}
        ):
            raise ValueError("知识文件标题不合法")
        runtime = space.inside(root.parent, root.parent / ".runtime")
        if not self.source.resolve().is_relative_to(runtime.resolve()) or self.source.is_symlink():
            raise ValueError("维护源必须位于 .runtime 内")
        self.retriever_factory = retriever_factory
        self.runner = runner

    def prepared(self):
        raw = self.source.read_bytes()
        if hashlib.sha256(raw).hexdigest() != self.source_digest:
            raise ValueError("暂存文件已变化，请重新授权")
        data = json.loads(raw.decode("utf-8-sig"))
        rules = data.get("business_rules") if isinstance(data, dict) else None
        if not isinstance(rules, list) or not rules or any(not isinstance(r, dict) for r in rules):
            raise ValueError("暂存文件缺少结构化规则")
        return data, rules

    def command(self, *args):
        command = [sys.executable, str(ROOT / "tools/kb_manager.py"), *map(str, args)]
        result = self.runner(command, cwd=ROOT, capture_output=True, text=True, check=False)
        if result.returncode:
            raise RuntimeError("知识维护命令失败，请先核验现场，禁止重复写入")

    def prepare(self, scope, candidate):
        if scope != self.scope:
            raise ValueError("维护授权范围不符")
        lifecycle = lifecycle_scope(candidate, scope.get("target", ""))
        if not lifecycle or scope.get("lifecycle") != lifecycle:
            raise ValueError("维护授权生命周期范围不符")
        document, rules = self.prepared()
        action, target = scope["action"], scope["target"]
        retriever = self.retriever_factory()
        titles = retriever.list_available_files()
        if action == "新增":
            if self.title in titles or len(rules) != 1:
                raise ValueError("新增要求独立文件且标题尚不存在")
            rule = rules[0]
        elif action in ("更新", "停用"):
            matches = [
                m for m in candidate.get("matches", []) if m.get("rule_id") == target and m.get("file") == self.title
            ]
            if not matches or self.title not in titles:
                raise ValueError("授权目标与知识文件不符")
            original = retriever.load_aggregated_data(self.title)
            if not isinstance(original, dict):
                raise ValueError("无法核实原知识版本")
            old_rules = original.get("business_rules", [])
            if not isinstance(old_rules, list) or any(not isinstance(r, dict) for r in old_rules):
                raise ValueError("原知识规则结构异常")
            old = [r for r in old_rules if isinstance(r, dict) and r.get("rule_id") == target]
            new = [r for r in rules if isinstance(r, dict) and r.get("rule_id") == target]
            if (
                len(old) != 1
                or len(new) != 1
                or not old[0].get("version")
                or str(old[0]["version"]) != matches[0].get("version")
            ):
                raise ValueError("目标规则版本已变化")
            if {k: v for k, v in original.items() if k != "business_rules"} != {
                k: v for k, v in document.items() if k != "business_rules"
            } or [r for r in old_rules if r.get("rule_id") != target] != [
                r for r in rules if r.get("rule_id") != target
            ]:
                raise ValueError("暂存文件包含授权范围外的变更")
            rule = new[0]
            if str(rule.get("version")) == str(old[0]["version"]):
                raise ValueError("规则变更需要新版本")
            if old[0].get("status") != lifecycle["from"] or matches[0].get("lifecycle") != lifecycle["from"]:
                raise ValueError("原规则生命周期与授权不符")
            if action == "更新" and old[0].get("supersedes", []) != lifecycle["supersedes"]:
                raise ValueError("普通更新不得变更替代关系")
        else:
            raise ValueError("不支持的维护动作")
        if rule.get("status") != lifecycle["to"] or rule.get("supersedes", []) != lifecycle["supersedes"]:
            raise ValueError("暂存规则生命周期与已授权转换不符")
        if rule.get("content") != candidate.get("claim"):
            raise ValueError("暂存规则正文与已审核候选不一致")
        conditions = candidate.get("conditions", [])
        if not isinstance(conditions, list) or rule.get("conditions", []) != conditions:
            raise ValueError("暂存规则适用条件与已审核候选不一致")
        rid, version = safe_text(rule.get("rule_id")), safe_text(str(rule.get("version") or ""))
        keywords = rule.get("keywords", [])
        if not isinstance(keywords, list) or not keywords:
            raise ValueError("规则缺少检索关键词")
        keywords = [safe_text(k) for k in keywords]
        # 固定已校验的字节供维护入口使用，避免暂存源在命令间被替换。
        runtime = space.inside(self.root.parent, self.root.parent / ".runtime/reports")
        runtime.mkdir(parents=True, exist_ok=True)
        snapshot = runtime / ("knowledge_" + uuid.uuid4().hex + ".json")
        content = json.dumps(document, ensure_ascii=False).encode("utf8")
        with snapshot.open("xb") as stream:
            stream.write(content)
        self.command("lint", "--file", snapshot)
        return dict(
            scope=scope,
            snapshot=snapshot,
            rule_id=rid,
            version=version,
            keywords=keywords,
            snapshot_digest=hashlib.sha256(content).hexdigest(),
        )

    def write_prepared(self, prepared):
        if (
            prepared["scope"] != self.scope
            or hashlib.sha256(prepared["snapshot"].read_bytes()).hexdigest() != prepared["snapshot_digest"]
        ):
            raise ValueError("维护暂存内容或授权已变化")
        self.command("migrate", "--source", prepared["snapshot"], "--title", self.title)
        return {"rule_id": prepared["rule_id"], "version": prepared["version"]}

    def __call__(self, scope, candidate):
        return self.write_prepared(self.prepare(scope, candidate))

    def finish(self, rule):
        """重试可重复执行扫描和校验，避免重复迁移。"""
        self.command("scan")
        args = ["validate", "--title", self.title, "--expect-rule-id", rule["rule_id"], "--strict-rules"]
        for keyword in rule["keywords"]:
            args.extend(["--keyword", keyword])
        self.command(*args)

    def verify(self, scope, written):
        if scope != self.scope or not written:
            raise ValueError("核验授权范围不符")
        _, rules = self.prepared()
        target = written["rule_id"] if written else scope["target"]
        if not target and len(rules) == 1:
            target = rules[0].get("rule_id")
        rule = next((r for r in rules if r.get("rule_id") == target), None)
        if not rule or not rule.get("keywords"):
            return {}
        lifecycle = scope.get("lifecycle")
        if (
            not lifecycle
            or rule.get("status") != lifecycle["to"]
            or rule.get("supersedes", []) != lifecycle["supersedes"]
        ):
            return {}
        self.finish(rule)
        hits = self.retriever_factory().search_business_rules(rule["keywords"][0], include_history=True)
        for hit in hits:
            if (
                hit.get("file_title") == self.title
                and hit.get("rule_id") == target
                and str(hit.get("version")) == str(rule.get("version"))
                and hit.get("content") == rule.get("content")
                and hit.get("conditions", []) == rule.get("conditions", [])
                and hit.get("lifecycle_status") == lifecycle["to"]
                and hit.get("supersedes", []) == lifecycle["supersedes"]
            ):
                return {
                    "verified": True,
                    "rule_id": target,
                    "version": str(rule["version"]),
                    "lifecycle": lifecycle,
                    "scope": scope,
                }
        return {}


def discover(root):
    ids = {p.name.split("_", 1)[0] for p in space.folders(root)}
    for path in root.glob("????????/需求*"):
        match = re.match(r"需求([0-9]+)", path.name)
        if match and path.is_file() and path.resolve().is_relative_to(root.resolve()):
            ids.add(match.group(1))
    return sorted(n for n in ids if re.fullmatch(r"[0-9]{1,30}", n))


def scan(root, *, iterations=None, limit=None, cursor=None, day=None, index=None):
    """共享档案索引，按未处理、证据日期及编号稳定排序。"""
    if iterations is not None and not 1 <= iterations <= 100:
        raise ValueError("迭代数必须为 1 至 100")
    if limit is not None and not 1 <= limit <= 10000:
        raise ValueError("限制必须为 1 至 10000")
    current = space.period(day or space.today())[0]
    from datetime import timedelta

    earliest = current - timedelta(days=14 * ((iterations or 1) - 1))
    rows, errors = [], []
    index = {} if index is None else index
    for number in discover(root):
        try:
            archive = archive_for(root, number, index=index)
            state = summarize(root, number, archive)
            folder = space.locate(root, number)
            origin = ""
            if folder:
                if re.fullmatch(r"[0-9]{8}-[0-9]{8}", folder.parent.name):
                    origin = str(space.iteration(folder.parent.name[:8]))
            elif archive.get("最新计划"):
                origin = str(space.iteration(Path(archive["最新计划"]).parent.name))
            dates = [e.get("时间", "") for e in archive.get("测试档案", {}).get("历史", [])]
            if folder:
                stage_file = space.inside(folder, space.records(folder) / "stages.jsonl")
                dates.extend(e.get("时间", "") for e in space.lines(stage_file))
            dates = [d for d in dates if isinstance(d, str) and re.match(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", d)]
            relevant = any(earliest <= space.iteration(d[:10]) <= current for d in dates)
            if iterations and origin and not earliest <= space.iteration(origin) <= current and not relevant:
                continue
            stamp = max(dates, default=origin)
            status = state["状态"]
            if "问题" in state:
                errors.append(dict(需求=number, 问题=state["问题"]))
            actionable = bool(state.get("待办明细") or state.get("问题"))
            fp = digest([number, state.get("证据摘要"), state.get("待办明细", []), state.get("问题", "")])
            rows.append(
                dict(
                    需求=number,
                    状态=status,
                    迭代=origin,
                    证据时间=stamp,
                    可处理=actionable,
                    指纹=fp,
                    候选数=len(state["候选"]),
                    待办动作=state.get("待办动作", []),
                    待办明细=state.get("待办明细", []),
                    取消后需核实=state.get("取消后需核实", []),
                )
            )
        except (OSError, ValueError, KeyError, TypeError) as exc:
            errors.append(dict(需求=number, 问题=problem_text(exc)))
    rows.sort(key=lambda r: (r["可处理"], r["证据时间"], r["需求"]), reverse=True)
    if cursor:
        positions = [i for i, row in enumerate(rows) if row["指纹"] == cursor]
        if not positions:
            raise ValueError("游标已失效，请重新扫描")
        rows = rows[positions[0] + 1 :]
    more = bool(limit and len(rows) > limit)
    page = rows[:limit] if limit else rows
    return dict(
        需求=page,
        异常=errors,
        下一游标=page[-1]["指纹"] if more else None,
        归属待核实=[r["需求"] for r in page if not r["迭代"]],
        待处理=sum(r["可处理"] for r in page),
    )


def reminder(root, rows):
    """预览不登记提醒。仅成功交付后调用 acknowledge。"""
    result = []
    delivered = {(e["需求"], e["指纹"]) for e in notification_events(root)}
    for row in rows:
        if not row["可处理"]:
            continue
        if (row["需求"], row["指纹"]) not in delivered:
            result.append(row)
    return result


def notification_events(root):
    base = space.inside(root.parent, root.parent / ".runtime/cache")
    path = space.inside(base, base / "requirement-knowledge-notifications.jsonl")
    return space.lines(path)


def acknowledge(root, rows, delivered):
    if delivered is not True:
        return 0
    count = 0
    with space.writer(root):
        base = space.inside(root.parent, root.parent / ".runtime/cache")
        path = space.inside(base, base / "requirement-knowledge-notifications.jsonl")
        previous = {(e["需求"], e["指纹"]) for e in notification_events(root)}
        for row in rows:
            key = (number_id(row["需求"]), row["指纹"])
            if not re.fullmatch(r"[a-f0-9]{64}", key[1]):
                raise ValueError("提醒指纹错误")
            if key in previous:
                continue
            space.append_event(path, {"需求": key[0], "指纹": key[1]})
            previous.add(key)
            count += 1
    return count


def review_list(root):
    index = {}
    result = scan(root, index=index)
    pending = []
    groups = {}
    for row in result["需求"]:
        state = summarize(root, row["需求"], archive_for(root, row["需求"], index=index))
        for c in state["候选"]:
            if c["display_status"] == "待审核" and c.get("decision") != "通过":
                try:
                    lifecycle = lifecycle_scope(c, c.get("target", ""))
                except ValueError:
                    lifecycle = None  # 历史候选缺转换信息，审核通过时须补齐。
                pending.append(
                    dict(
                        需求=row["需求"],
                        候选=c["candidate_id"],
                        修订=c["revision"],
                        动作=c["action"],
                        匹配=c["matches"],
                        证据=c["evidence"],
                        证据摘要=c["evidence_digest"],
                        风险=c["risk"],
                        正文=c["claim"],
                        类型=c["kind"],
                        适用条件=c["conditions"],
                        审核理由=c.get("reason", ""),
                        生效范围=c.get("effective", ""),
                        生命周期=lifecycle,
                    )
                )
            key = digest([c["kind"], c["claim"], sorted(c["conditions"]), c.get("effective", "")])
            groups.setdefault(key, []).append(dict(需求=row["需求"], 候选=c["candidate_id"], 修订=c["revision"]))
    return dict(
        待审核=pending, 同规则线索=[g for g in groups.values() if len({x["需求"] for x in g}) > 1], 异常=result["异常"]
    )


def refresh_after_record(root, number, result):
    try:
        if __package__:
            from .plan_to_html import refresh
        else:
            from plan_to_html import refresh
        warnings = refresh(root, number)
    except (OSError, ValueError, RuntimeError):
        warnings = ["已记录，工作台待刷新"]
    if warnings:
        result["工作台"] = "已记录，工作台待刷新"
        return 1
    return 0


def main(argv=None, *, root=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    s = sub.add_parser("scan")
    scope = s.add_mutually_exclusive_group()
    scope.add_argument("--iterations", type=int)
    scope.add_argument("--all", action="store_true")
    s.add_argument("--limit", type=int)
    s.add_argument("--cursor")
    sh = sub.add_parser("show")
    sh.add_argument("--id", required=True)
    r = sub.add_parser("record")
    r.add_argument("--id", required=True)
    r.add_argument("--input", type=Path, required=True)
    rv = sub.add_parser("review")
    rv.add_argument("--pending", action="store_true", required=True)
    cp = sub.add_parser("compare")
    cp.add_argument("--id", required=True)
    cp.add_argument("--candidate", required=True)
    cp.add_argument("--keyword", action="append", required=True)
    cp.add_argument("--save", action="store_true", help="保存脱敏比对结果供恢复")
    decision = sub.add_parser("decide")
    decision.add_argument("--id", required=True)
    decision.add_argument("--candidate", required=True)
    decision.add_argument("--revision", type=int, required=True)
    decision.add_argument("--decision", choices=("通过", "待确认", "已覆盖"), required=True)
    decision.add_argument("--target", default="")
    none = sub.add_parser("no-new")
    none.add_argument("--id", required=True)
    none.add_argument("--digest", required=True)
    none.add_argument("--reason", required=True)
    check = sub.add_parser("check")
    check.add_argument("--iterations", type=int)
    check.add_argument("--limit", type=int)
    check.add_argument("--cursor")
    for p in (s, sh, r, rv, cp, decision, none, check):
        p.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    root = root or ROOT / "workspace"
    code = 0
    try:
        if args.command == "scan":
            result = scan(root, iterations=args.iterations, limit=args.limit, cursor=args.cursor)
            code = int(bool(result["异常"]))
        elif args.command == "show":
            result = summarize(root, args.id)
            code = int("问题" in result)
        elif args.command == "review":
            result = review_list(root)
            code = int(bool(result["异常"]))
        elif args.command == "check":
            result = scan(root, iterations=args.iterations, limit=args.limit, cursor=args.cursor)
            result["提醒"] = reminder(root, result["需求"])
            code = int(bool(result["异常"]))
        elif args.command == "compare":
            state = summarize(root, args.id)
            item = next((c for c in state["候选"] if c["candidate_id"] == args.candidate), None)
            if not item:
                raise ValueError("候选不存在")
            fields = {
                "candidate_id",
                "revision",
                "kind",
                "claim",
                "conditions",
                "evidence",
                "action",
                "risk",
                "matches",
                "reason",
                "previous_revision",
                "comparison",
                "effective",
                "lifecycle",
            }
            sys.path.insert(0, str(ROOT))
            from modules.trae_test.utils.knowledge_retriever import KnowledgeRetriever

            result = compare(
                dict({k: v for k, v in item.items() if k in fields}, status="已整理"),
                KnowledgeRetriever(read_only=True),
                args.keyword,
            )
            code = int(result["状态"] == "比对未完成")
            if args.save:
                result["已记录"] = save_comparison(root, args.id, item, {k: v for k, v in result.items()}, args.keyword)
        elif args.command == "decide":
            changed = review_candidate(root, args.id, args.candidate, args.revision, args.decision, args.target)
            result = {"需求": args.id, "已记录": changed}
            code = refresh_after_record(root, args.id, result) if changed else 0
        elif args.command == "no-new":
            changed = mark_no_new(root, args.id, args.reason, args.digest)
            result = {"需求": args.id, "已记录": changed}
            code = refresh_after_record(root, args.id, result) if changed else 0
        else:
            runtime = root.parent / ".runtime"
            path = args.input if args.input.is_absolute() else root.parent / args.input
            if not path.resolve().is_relative_to(runtime.resolve()) or path.is_symlink():
                raise ValueError("候选输入必须位于 .runtime 内")
            result = record(root, args.id, json.loads(path.read_text(encoding="utf-8-sig")))
            code = refresh_after_record(root, args.id, result)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        result, code = {"错误": problem_text(exc)}, 2
    print(json.dumps(result, ensure_ascii=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
