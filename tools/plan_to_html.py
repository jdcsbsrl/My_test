# -*- coding: utf-8 -*-
"""把执行版测试计划 Markdown 渲染成单文件 HTML 看板。

只做展示转换：不修改计划内容，不替代 `AuditAgent.audit_test_plan()`。
输入必须是 `.agents/skills/erp-requirement-test-plan/references/test-plan-template.md`
描述的结构；结构缺失时直接报错，不猜测补全。

用法：
    python tools/plan_to_html.py --plan workspace/20261203/需求X_测试计划.md \
        --out workspace/20261203/需求X_测试执行看板.html
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if __package__:
    from . import requirement_space as space
else:
    import requirement_space as space
STAGES = (
    "需求分析",
    "开发中",
    "开发完成",
    "test已部署",
    "test测试中",
    "test通过",
    "UAT已部署",
    "UAT复测中",
    "UAT通过",
    "已发布",
    "待确认",
    "等待提测",
    "待修复",
    "待复测",
    "数据不足",
    "暂停",
    "已取消",
)
DEFAULT_TEMPLATE = (
    PROJECT_ROOT / ".agents" / "skills" / "erp-requirement-test-plan" / "references" / "plan-dashboard.html"
)

SECTION_RE = re.compile(r"^##\s+(.+?)\s*$")
SUBSECTION_RE = re.compile(r"^###\s+(.+?)\s*$")
CARD_RE = re.compile(r"^####\s+(.+?)\s*$")
TABLE_SEP_RE = re.compile(r":?-{3,}:?")
CARD_TITLE_RE = re.compile(r"^(S\d+)\s+(.*?)(?:（(.+?)）)?\s*$")
SCENE_ID_IN_WAVE_RE = re.compile(r"S\d+")

REQUIRED_SECTIONS = ("摘要", "执行卡", "需求与场景矩阵")


class PlanFormatError(ValueError):
    """计划 Markdown 不符合执行版模板时抛出。"""


def personal_records(root: Path) -> dict:
    """只读用户明确归档的个人备份，不扫描下载目录或浏览器。"""
    path = root.parent / "data/private/portfolio.json"
    if not path.is_file():
        return {"events": [], "results": {}}
    if not path.resolve().is_relative_to((root.parent / "data/private").resolve()):
        raise PlanFormatError("个人记录路径越界")
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if (
        not isinstance(data, dict)
        or data.get("portfolio") != 1
        or not isinstance(data.get("events"), list)
        or not isinstance(data.get("results"), dict)
    ):
        raise PlanFormatError("个人记录版本或格式错误")
    for event in data["events"]:
        if not isinstance(event, dict) or not isinstance(event.get("values"), list):
            raise PlanFormatError("无效个人记录")
    return data


def dossier(root, number, stage="", note="", *, personal=True, batch=None, index=None):
    if not (stage or note or batch is not None):
        return knowledge_view(root, number, _dossier(root, number, personal=personal, index=index))
    index = {}
    with space.writer(root):
        result = _dossier(root, number, stage, note, personal=personal, batch=batch, index=index)
    if root.resolve() == (PROJECT_ROOT / "workspace").resolve():
        result["工作台待刷新"] = refresh(root, number, index=index)
        result["记录已保存"] = True
    return knowledge_view(root, number, result)


def knowledge_view(root, number, archive):
    """知识投影失败不得改变原测试归档结果或发布建议。"""
    try:
        if __package__:
            from .requirement_knowledge import summarize
        else:
            from requirement_knowledge import summarize
        archive["知识沉淀"] = summarize(root, number, archive)
    except Exception as exc:
        archive["知识沉淀"] = {
            "状态": "待确认",
            "问题": f"知识投影失败（{type(exc).__name__}），请单独核查",
            "候选": [],
        }
    return archive


def _dossier(
    root: Path,
    number: str,
    stage: str = "",
    note: str = "",
    *,
    personal: bool = True,
    batch: dict | None = None,
    index=None,
) -> dict:
    """按需求精确查找交付物与阶段记录。事件只追加，不改历史计划。"""
    if not isinstance(number, str) or not re.fullmatch(r"[0-9]+", number):
        raise PlanFormatError("请输入数字需求 ID")
    prefix = f"需求{number}"
    files = [
        p
        for p in root.glob(f"????????/{prefix}*")
        if re.fullmatch(r"\d{8}", p.parent.name)
        and p.is_file()
        and re.match(prefix + r"(?!\d)", p.name)
        and p.resolve().is_relative_to(root.resolve())
    ]

    def order(path: Path) -> tuple:
        rev = re.search(r"_修订(\d+)$", path.stem)
        return path.parent.name, int(rev.group(1)) if rev else 0, path.name

    files.sort(key=order)
    events = [p for p in files if p.name.startswith(prefix + "_阶段记录_") and p.suffix == ".md"]
    history = [p.read_text(encoding="utf-8").strip() for p in events]
    folder = space.locate(root, number)
    if (stage or note) and (stage not in STAGES or not note.strip()):
        raise PlanFormatError("记录阶段需要 --stage 和 --note，注明依据、影响和下一步")
    if not folder and (stage or note or batch is not None):
        name = next((f.stem.split("_测试计划")[0][len(prefix) :] for f in reversed(files) if "_测试计划" in f.name), "")
        folder = space.locate(root, number, name)
    if folder:
        files.extend(sorted(space.inside(folder, f) for f in folder.iterdir() if f.is_file()))
        stages = space.inside(folder, space.records(folder) / "stages.jsonl")
        history.extend(e["内容"] for e in space.lines(stages))
    plans = [p for p in files if p.name == "测试计划.md" or re.search(r"_测试计划(?:_修订\d+)?\.md$", p.name)]
    result = {
        "需求": number,
        "需求目录": str(folder) if folder else None,
        "最新计划": str(plans[-1]) if plans else None,
        "阶段记录": history,
        "旧阶段事件": [
            {"内容": e.read_text(encoding="utf-8-sig").strip(), "时间": e.name.split("_阶段记录_")[-1][:8]}
            for e in events
        ],
    }
    data = personal_records(root) if personal else None
    if plans:
        if __package__:
            from .requirement_history import restore
        else:
            from requirement_history import restore
        try:
            scenes = parse_plan(plans[-1].read_text(encoding="utf-8-sig"))["scenes"]
            result["测试档案"] = restore(root, number, files, scenes, batch, index=index)
            if "累计" in result["测试档案"]:
                result["测试档案"]["计划"] = plans[-1].name
        except (ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
            if batch is not None:
                raise PlanFormatError(f"归档失败：{exc}") from exc
            result["测试档案"] = {"状态": f"档案或计划需核查，不能判通过：{exc}"}
    elif batch is not None:
        raise PlanFormatError("请先归档对应需求测试计划")
    if personal:
        result["个人记录"] = [e for e in data["events"] if e.get("id") == number]
        result["双环境快照"] = data["results"].get(number)
    if stage or note:
        event = f"## {stage}\n\n{note.strip()}"
        if not history or history[-1] != event:
            now = datetime.now(timezone(timedelta(hours=8)))
            space.append_event(stages, {"时间": now.isoformat(), "内容": event})
            history.append(event)
        if stages not in files:
            files.append(stages)
    elif folder and stages.exists():
        files.append(stages)
    result["关联文件"] = [str(p) for p in files]
    return result


def scenario_signature(scene: dict) -> str:
    """稳定 ID 之外再核对操作、条件及判定。排版、展示顺序不影响继承。"""
    fields = dict(scene["fields"])
    if fields.get("规则编号"):
        fields["业务规则"] = [fields["规则编号"], fields["业务规则"]] if fields.get("业务规则") else fields["规则编号"]
    keys = ("目标", "前置", "数据", "步骤", "通过标准", "失败即缺陷", "待确认", "业务规则", "影响版本")
    values = [scene["status"], *(fields.get(k, "") for k in keys)]
    values.extend((k, fields[k]) for k in ("实际入口", "数据准备", "检查点", "关联用例") if fields.get(k))
    return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()


# --------------------------------------------------------------------------
# Markdown 基础解析
# --------------------------------------------------------------------------
def _split_row(line: str) -> list[str]:
    text = line.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|"):
        text = text[:-1]
    return [cell.strip() for cell in text.split("|")]


def _visible_lines(markdown: str) -> list[str]:
    """去掉围栏代码块，避免把示例表格当成真实表格。"""
    lines: list[str] = []
    fence: str | None = None
    for line in markdown.splitlines():
        stripped = line.lstrip()
        if fence is None:
            if stripped.startswith("```") or stripped.startswith("~~~"):
                fence = stripped[:3]
                lines.append("")
                continue
            lines.append(line)
        else:
            if stripped.startswith(fence):
                fence = None
            lines.append("")
    return lines


def _split_sections(lines: list[str]) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in lines:
        match = SECTION_RE.match(line)
        if match:
            current = match.group(1)
            sections[current] = []
            continue
        if current is not None:
            sections[current].append(line)
    return sections


def _split_subsections(lines: list[str]) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    current: str | None = None
    for line in lines:
        match = SUBSECTION_RE.match(line)
        if match:
            current = match.group(1)
            result[current] = []
            continue
        if current is not None:
            result[current].append(line)
    return result


def _parse_tables(lines: list[str]) -> list[dict[str, Any]]:
    tables: list[dict[str, Any]] = []
    index = 0
    while index + 1 < len(lines):
        header_line = lines[index].strip()
        separator_line = lines[index + 1].strip()
        if not header_line.startswith("|") or not separator_line.startswith("|"):
            index += 1
            continue
        headers = _split_row(header_line)
        separators = _split_row(separator_line)
        if len(headers) != len(separators) or not all(TABLE_SEP_RE.fullmatch(cell) for cell in separators):
            index += 1
            continue
        rows: list[list[str]] = []
        index += 2
        while index < len(lines) and lines[index].strip().startswith("|"):
            rows.append(_split_row(lines[index]))
            index += 1
        tables.append({"headers": headers, "rows": rows})
    return tables


def exclusion_clues(text):
    sections = _split_sections(text.splitlines())
    result = [x for x in _parse_bullets(sections.get("摘要", [])) if x.startswith(("不测", "暂缓"))]
    for table in _parse_tables(sections.get("排除项和未决问题", [])):
        col = next((i for i, k in enumerate(table["headers"]) if k.startswith("类型")), None)
        if col is None:
            continue
        for row in table["rows"]:
            if len(row) > col and row[col].startswith(("排除", "暂缓", "待确认", "知识缺口")):
                result.append(" | ".join(row))
    return list(dict.fromkeys(result))


def _parse_bullets(lines: list[str]) -> list[str]:
    bullets = []
    for line in lines:
        match = re.match(r"^\s*[-*]\s+(?:\[[ xX]\]\s*)?(.+?)\s*$", line)
        if match:
            bullets.append(match.group(1).strip())
    return bullets


def _parse_ordered(lines: list[str]) -> list[str]:
    items = []
    for line in lines:
        match = re.match(r"^\s*\d+[.、]\s+(.+?)\s*$", line)
        if match:
            items.append(match.group(1).strip())
    return items


def _first_table(lines: list[str], where: str) -> dict[str, Any]:
    tables = _parse_tables(lines)
    if not tables:
        raise PlanFormatError(f"{where} 缺少表格")
    return tables[0]


def _table_payload(table: dict[str, Any]) -> dict[str, Any]:
    return {"headers": table["headers"], "rows": table["rows"]}


# --------------------------------------------------------------------------
# 计划结构解析
# --------------------------------------------------------------------------
def _split_steps(value: str) -> list[str]:
    parts = re.split(r"<br\s*/?>", value, flags=re.IGNORECASE)
    steps = []
    for part in parts:
        cleaned = re.sub(r"^\s*\d+[.、)]\s*", "", part.strip())
        if cleaned:
            steps.append(cleaned)
    return steps


def _parse_card_heading(heading: str) -> dict[str, str]:
    match = CARD_TITLE_RE.match(heading)
    if not match:
        return {"id": "", "title": heading, "priority": "", "status": ""}
    scene_id, title, suffix = match.group(1), match.group(2).strip(), match.group(3) or ""
    priority, _, status = (part.strip() for part in suffix.partition("·"))
    return {"id": scene_id, "title": title, "priority": priority, "status": status}


def _parse_scene(card_lines: list[str], wave_key: str) -> dict[str, Any]:
    heading = ""
    body: list[str] = []
    for line in card_lines:
        match = CARD_RE.match(line)
        if match:
            heading = match.group(1)
            continue
        body.append(line)

    scene = _parse_card_heading(heading)
    scene["wave"] = wave_key
    table = _first_table(body, f"场景 {scene['id'] or heading} 的执行卡")
    fields: dict[str, Any] = {}
    for row in table["rows"]:
        key = row[0].strip()
        value = "|".join(row[1:]).strip()
        if not key:
            continue
        if key == "步骤":
            fields["步骤"] = _split_steps(value)
        else:
            fields[key] = value
    scene["fields"] = fields
    scene["automation"] = fields.get("自动化候选") or fields.get("自动化") or fields.get("测试方式", "")
    return scene


def _parse_waves(lines: list[str]) -> list[dict[str, Any]]:
    waves: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    buffer: list[str] = []
    card_buffer: list[str] | None = None

    def flush_card() -> None:
        nonlocal card_buffer
        if card_buffer is not None and current is not None:
            current["scene_lines"].append(card_buffer)
            card_buffer = None

    for line in lines:
        if SUBSECTION_RE.match(line):
            flush_card()
            title = SUBSECTION_RE.match(line).group(1)
            current = {"title": title, "key": "", "meta": "", "scene_lines": []}
            waves.append(current)
            buffer = []
            continue
        if CARD_RE.match(line):
            flush_card()
            card_buffer = [line]
            continue
        if card_buffer is not None:
            card_buffer.append(line)
        elif current is not None:
            buffer.append(line)

    flush_card()

    parsed: list[dict[str, Any]] = []
    for wave in waves:
        title = wave["title"]
        match = re.match(r"^波次\s*([A-Za-z0-9]+)\s*(.*)$", title)
        key = match.group(1) if match else ""
        rest = match.group(2).strip(" ·") if match else title
        meta = ""
        meta_match = re.search(r"[（(]([^）)]*)[)）]\s*$", rest)
        if meta_match:
            meta = meta_match.group(1)
            rest = rest[: meta_match.start()].strip()
        scenes = [_parse_scene(card, key) for card in wave["scene_lines"]]
        parsed.append({"key": key, "title": rest or title, "meta": meta, "scenes": scenes})
    return [wave for wave in parsed if wave["scenes"]]


def parse_plan(markdown: str) -> dict[str, Any]:
    """解析执行版测试计划 Markdown，返回看板数据。"""
    lines = _visible_lines(markdown)
    sections = _split_sections(lines)

    missing = [name for name in REQUIRED_SECTIONS if name not in sections]
    if missing:
        raise PlanFormatError(f"计划缺少章节：{'、'.join(missing)}")

    summary_subs = _split_subsections(sections["摘要"])
    conclusion = " ".join(line.strip() for line in summary_subs.get("一句话结论", []) if line.strip())

    scope = {"test": "", "notTest": "", "exception": ""}
    for bullet in _parse_bullets(summary_subs.get("测什么 / 不测什么", [])):
        if bullet.startswith("测："):
            scope["test"] = bullet[2:].strip()
        elif bullet.startswith("不测："):
            scope["notTest"] = bullet[3:].strip()
        elif bullet.startswith("明确例外："):
            scope["exception"] = bullet[5:].strip()

    wave_table = _table_payload(_first_table(summary_subs.get("执行波次", []), "摘要/执行波次"))
    risk_table = _table_payload(_first_table(summary_subs.get("主要风险", []), "摘要/主要风险"))
    pending_table = _table_payload(_first_table(summary_subs.get("待确认（阻塞项）", []), "摘要/待确认"))
    effort_table = _table_payload(_first_table(summary_subs.get("工作量建议", []), "摘要/工作量建议"))
    precheck = _parse_bullets(summary_subs.get("执行前检查", []))

    total_hours = ""
    for row in effort_table["rows"]:
        if row and ("合计" in row[0] or "总计" in row[0]):
            digits = re.findall(r"\d+(?:\.\d+)?", " ".join(row[1:]))
            total_hours = digits[0] if digits else ""
            break

    waves = _parse_waves(sections["执行卡"])
    scenes = [scene for wave in waves for scene in wave["scenes"]]
    if any(not scene["id"] for scene in scenes):
        raise PlanFormatError("执行卡缺少稳定场景编号 S数字")
    for scene in scenes:
        scene["signature"] = scenario_signature(scene)
    if len({scene["id"] for scene in scenes}) != len(scenes):
        raise PlanFormatError("执行卡编号重复，无法分别保存个人记录")
    brief = []
    for heading in ("改了什么", "举个例子", "先怎么测", "需求评审"):
        body = summary_subs.get(heading, [])
        text = "\n".join(line.strip() for line in body if line.strip() and not line.strip().startswith("|"))
        tables = _parse_tables(body)
        if text or tables:
            brief.append({"heading": heading, "text": text, "tables": tables})
    covered = sum(1 for scene in scenes if scene["status"] == "covered")
    confirm = sum(1 for scene in scenes if scene["status"] == "needs_confirmation")

    matrix = _table_payload(_first_table(sections["需求与场景矩阵"], "需求与场景矩阵"))
    seven = _table_payload(_first_table(_split_sections(lines).get("七维覆盖自查", []), "七维覆盖自查"))
    exclusions_lines = _split_sections(lines).get("排除项和未决问题", [])
    exclusions = _table_payload(_first_table(exclusions_lines, "排除项和未决问题"))
    regression = _parse_ordered(_split_sections(lines).get("回归范围", []))
    revisions_lines = _split_sections(lines).get("修订记录", [])
    revisions = _parse_tables(revisions_lines)
    revisions = _table_payload(revisions[0]) if revisions else {"headers": [], "rows": []}

    title_match = re.search(r"^#\s+(.+)$", markdown, re.MULTILINE)
    title = title_match.group(1).strip() if title_match else "测试计划"
    revision = ""
    revision_match = re.search(r"[（(](修订\s*\d+)[)）]", title)
    if revision_match:
        revision = revision_match.group(1)

    return {
        "title": title,
        "revision": revision,
        "sourceName": "",
        "conclusion": conclusion,
        "stage": " ".join(summary_subs.get("当前阶段", [])).strip() or "待核实",
        "brief": brief,
        "scope": scope,
        "precheck": precheck,
        "waves": waves,
        "scenes": scenes,
        "waveTable": wave_table,
        "risks": risk_table,
        "pending": pending_table,
        "effort": effort_table,
        "matrix": matrix,
        "seven": seven,
        "exclusions": exclusions,
        "regression": regression,
        "revisions": revisions,
        "stats": {
            "scenes": len(scenes),
            "covered": covered,
            "confirm": confirm,
            "waves": len(waves),
            "pending": len(pending_table["rows"]),
            "hours": total_hours,
        },
    }


# --------------------------------------------------------------------------
# 渲染
# --------------------------------------------------------------------------
def render_html(plan: dict[str, Any], template: str) -> str:
    """把计划数据注入看板模板。"""
    if "__PLAN_DATA__" not in template:
        raise PlanFormatError("看板模板缺少 __PLAN_DATA__ 占位符")
    payload = json.dumps(plan, ensure_ascii=False)
    payload = payload.replace("</", "<\\/")
    return template.replace("__PLAN_DATA__", payload)


def task_description(markdown: str) -> str:
    """只摘取任务正文，排除负责人、排期、执行记录及字段表。"""
    sections = _split_sections(_visible_lines(markdown))
    body = next((lines for title, lines in sections.items() if title.startswith("任务内容")), [])
    lines = []
    for line in body:
        text = line.strip().replace("**", "")
        if re.match(r"^(关联需求|负责人|处理人|预估工时|任务状态)\s*[:：]", text):
            continue
        lines.append(text)
    description = "\n".join(lines).strip()
    if not description:
        raise PlanFormatError("未找到 TAPD 任务内容，请检查任务稿标题")
    return description


def build(
    plan_path: Path,
    out_path: Path,
    template_path: Path = DEFAULT_TEMPLATE,
    tapd_path: Path | None = None,
    previous: Path | None = None,
) -> Path:
    source_path = plan_path.resolve()
    destination_path = out_path.resolve()
    if source_path == destination_path:
        raise PlanFormatError("计划文件与看板输出文件不能是同一路径")
    if out_path.exists() or out_path.is_symlink():
        raise PlanFormatError(f"看板输出文件已存在，未覆盖：{out_path}；请使用新的修订文件名")

    plan = payload(plan_path, previous, tapd_path)
    html = render_html(plan, template_path.read_text(encoding="utf-8"))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("x", encoding="utf-8") as output:
        output.write(html)
    return out_path


def payload(plan_path, previous=None, tapd_path=None, number=None):
    revision_match = re.search(r"_修订(\d+)$", plan_path.stem)
    if previous is None and revision_match:
        stem = plan_path.stem[: revision_match.start()]
        versions = [(0, plan_path.with_name(stem + ".md"))]
        for candidate in plan_path.parent.glob("*_修订*.md"):
            match = re.fullmatch(re.escape(stem) + r"_修订(\d+)", candidate.stem)
            if match:
                versions.append((int(match.group(1)), candidate))
        previous = next(
            (f for n, f in sorted(versions, reverse=True) if n < int(revision_match.group(1)) and f.is_file()), None
        )
    markdown = plan_path.read_text(encoding="utf-8-sig")
    plan = parse_plan(markdown)
    plan["sourceName"] = plan_path.name
    id_match = re.search(r"需求(\d+)", plan_path.name)
    if number and id_match and number != id_match.group(1):
        raise PlanFormatError("计划编号与归档目标不一致")
    plan["requirementId"] = number or (id_match.group(1) if id_match else plan_path.stem)
    plan["edition"] = hashlib.sha256(markdown.encode()).hexdigest()
    if previous:
        if not number and (not id_match or not re.match(r"需求" + id_match.group(1) + r"(?!\d)", previous.name)):
            raise PlanFormatError("上版计划与当前需求编号不一致")
        old = parse_plan(previous.read_text(encoding="utf-8"))
        before = {s["id"]: s["signature"] for s in old["scenes"]}
        after = {s["id"]: s["signature"] for s in plan["scenes"]}
        plan["previousEdition"] = hashlib.sha256(previous.read_text(encoding="utf-8").encode()).hexdigest()
        previous_auto = {s["id"]: s["automation"] for s in old["scenes"]}
        plan["changes"] = {
            "自动化复核": [
                s["id"] for s in plan["scenes"] if s["id"] in before and s["automation"] != previous_auto[s["id"]]
            ],
            "新增": [k for k in after if k not in before],
            "需重测": [k for k in after if k in before and before[k] != after[k]],
            "移出范围": [k for k in before if k not in after],
        }
    if tapd_path:
        task_id = re.search(r"需求(\d+)", tapd_path.name)
        if task_id and task_id.group(1) != plan["requirementId"]:
            raise PlanFormatError("计划与 TAPD 任务需求编号不一致")

        def revision(path: Path) -> int:
            match = re.search(r"_修订(\d+)$", path.stem)
            return int(match.group(1)) if match else 0

        if revision(plan_path) != revision(tapd_path):
            raise PlanFormatError("计划与 TAPD 任务修订号不一致")
        plan["task"] = task_description(tapd_path.read_text(encoding="utf-8-sig"))
    return plan


class RefreshFault(str):
    """程序故障，序列化时仍兼容已有提示文本。"""


def refresh_code(warnings):
    if any(isinstance(w, RefreshFault) for w in warnings):
        return 2
    return int(bool(warnings))


def refresh(root, number, *, recover=None, index=None):
    import traceback

    index = {} if index is None else index
    if __package__:
        from .test_portfolio import publish_portfolio
    else:
        from test_portfolio import publish_portfolio
    warnings = []
    try:
        with space.writer(root):
            archive = dossier(root, number, personal=False, index=index)
            folder = space.locate(root, number)
            if folder and archive["最新计划"]:
                source = Path(archive["最新计划"])
                versions = sorted(folder.glob("历史版本/*/测试计划.md"))
                task = folder / "TAPD任务.md"
                plan = payload(source, versions[-1] if versions else None, task if task.exists() else None, number)
                plan["ledger"] = archive.get("测试档案", {})
                plan["progress"] = archive["阶段记录"][-1:] or []
                plan["knowledge"] = archive.get("知识沉淀", {})
                html = render_html(plan, DEFAULT_TEMPLATE.read_text(encoding="utf8"))
                space.publish(folder, "需求工作台.html", html.encode(), recover=recover)
            elif recover:
                raise ValueError("无对应需求计划，无法恢复工作台")
    except (OSError, ValueError) as exc:
        warnings.append(f"需求工作台待刷新：{exc}")
    except Exception as exc:
        traceback.print_exc()
        warnings.append(RefreshFault(f"需求工作台内部异常 {type(exc).__name__}，请检查错误堆栈，勿重复写入"))
    try:
        with space.writer(root):
            publish_portfolio(root, index=index)
    except (OSError, ValueError) as exc:
        warnings.append(f"个人工作台待刷新：{exc}")
    except Exception as exc:
        traceback.print_exc()
        warnings.append(RefreshFault(f"个人工作台内部异常 {type(exc).__name__}，请检查错误堆栈，勿重复写入"))
    for message in warnings:
        print(message, file=sys.stderr)
    return warnings


def publish_plan(root, number, title, source, task=None, *, notices=None, iteration=None):
    with space.writer(root):
        payload(source, None, task, number)
        target = space.iteration(iteration) if iteration else None
        folder = space.locate(root, number, title, target=target)
        for filename in (("测试计划.md", "TAPD任务.md") if task else ("测试计划.md",)):
            space.check_current(folder, filename)
        if task:
            space.publish(folder, "TAPD任务.md", task.read_bytes())
        space.publish(folder, "测试计划.md", source.read_bytes())
        if target:
            space.schedule(folder, target)
    warnings = refresh(root, number)
    if notices is not None:
        notices.extend(warnings)
    if warnings:
        print("计划已保存，请核对工作台刷新提示", file=sys.stderr)
    return folder / ("测试计划.md" if warnings else "需求工作台.html")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="把执行版测试计划 Markdown 渲染成 HTML 看板")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--plan", type=Path, help="计划 Markdown 路径")
    mode.add_argument("--resume", help="按需求 ID 恢复项目档案")
    parser.add_argument("--record", type=Path, help="随 --resume 追加脱敏测试轮次 JSON")
    parser.add_argument("--lookup", action="store_true", help="随 --explore 使用知识检索 API 扩展线索")
    parser.add_argument("--explore", help="按需求文字生成关联检索方向并对照已有计划，配合 --resume")
    parser.add_argument("--summary", action="store_true", help="仅显示最近一轮、累计缺口和发布建议")
    parser.add_argument("--publish", help="按需求编号发布计划和固定工作台")
    parser.add_argument("--title", help="首次建档的需求名称")
    parser.add_argument("--stage", choices=STAGES)
    parser.add_argument("--note", help="有依据的阶段变化及遗留风险")
    parser.add_argument("--previous", type=Path, help="上版计划，用于差异分析和记录继承")
    parser.add_argument("--out", type=Path, help="输出 HTML 路径")
    parser.add_argument("--template", type=Path, default=DEFAULT_TEMPLATE, help="看板模板路径")
    parser.add_argument("--tapd", type=Path, help="同版 TAPD 任务稿，仅提取任务内容及完成标准")
    parser.add_argument("--refresh", action="store_true", help="单独重建两级工作台，不追加业务记录，单独刷新失败返回 2")
    parser.add_argument("--check", action="store_true", help="只读核对需求交付文件及两级工作台指纹，检查发现异常返回 1")
    parser.add_argument("--recover", help="指定已核实的需求工作台当前指纹，先备份再刷新")
    parser.add_argument("--iteration", help="首次归档或调整排期，本期、下期、YYYY-MM-DD")
    args = parser.parse_args(argv)
    if args.iteration is not None and (
        not args.iteration
        or not (args.resume or args.publish)
        or any((args.check, args.refresh, args.stage, args.note, args.record, args.summary))
    ):
        parser.error("--iteration 仅随 --publish 或单独 --resume 使用")
    if args.lookup and not args.explore:
        parser.error("--lookup 需要 --explore")
    if args.explore is not None:
        if (
            not args.resume
            or not args.explore.strip()
            or any(
                (
                    args.refresh,
                    args.check,
                    args.record,
                    args.summary,
                    args.iteration,
                    args.stage,
                    args.note,
                    args.recover,
                    args.out,
                    args.publish,
                    args.previous,
                    args.tapd,
                    args.title,
                )
            )
        ):
            parser.error("--explore 仅配合 --resume 与非空需求文字")
    if args.recover and not args.refresh:
        parser.error("--recover 需要 --refresh")
    if args.refresh or args.check:
        if not args.resume or (args.refresh and args.check) or args.stage or args.note or args.record or args.summary:
            parser.error("--check 或 --refresh 只与 --resume 需求编号配合使用")

    try:
        if args.resume:
            if (
                args.out
                or args.previous
                or args.tapd
                or args.publish
                or args.title
                or args.template != DEFAULT_TEMPLATE
            ):
                parser.error("--resume 不能与计划输出选项一起使用")
            if args.explore:
                sys.path.insert(0, str(PROJECT_ROOT))
                from modules.trae_test.utils.case_design import impact_queries

                archive = dossier(PROJECT_ROOT / "workspace", args.resume, personal=False)
                result = dict(
                    需求=args.resume,
                    复核原稿=archive["最新计划"],
                    调查方向=impact_queries(args.explore),
                    核查="对照原稿排除项与场景，逐项查证，不据关键词判覆盖",
                )
                if args.lookup:
                    from modules.trae_test.utils.case_design import investigate
                    from modules.trae_test.utils.knowledge_retriever import KnowledgeRetriever

                    try:
                        result.update(investigate(args.explore, KnowledgeRetriever(read_only=True)))
                    except (OSError, ValueError) as exc:
                        result["检索异常"] = (
                            f"{type(exc).__name__}：知识库不可用，请核对注册表和文件。未执行修复，继续核对需求和历史材料。"
                        )
                if archive["最新计划"]:
                    old = Path(archive["最新计划"]).read_text(encoding="utf-8-sig")
                    result["原稿排除线索"] = exclusion_clues(old)
                    result["明确例外复核"] = [
                        x
                        for x in _parse_bullets(_split_sections(old.splitlines()).get("摘要", []))
                        if x.startswith("明确例外")
                    ]
                print(json.dumps(result, ensure_ascii=False))
                return 1 if "检索异常" in result else 0
            if args.iteration:
                root = PROJECT_ROOT / "workspace"
                target = space.iteration(args.iteration)
                with space.writer(root):
                    folder = space.locate(root, args.resume)
                    if not folder:
                        legacy = dossier(root, args.resume, personal=False)
                        if not legacy["最新计划"]:
                            raise ValueError("未找到固定需求目录或历史测试计划")
                        folder = space.locate(
                            root,
                            args.resume,
                            space.plan_title(Path(legacy["最新计划"]), args.resume),
                            target=space.iteration(Path(legacy["最新计划"]).parent.name),
                        )
                    space.schedule(folder, target)
                warnings = refresh(root, args.resume)
                print(
                    json.dumps(dict(记录已保存=True, 计划迭代=str(target), 工作台待刷新=warnings), ensure_ascii=False)
                )
                return refresh_code(warnings)
            if args.refresh or args.check:
                root = PROJECT_ROOT / "workspace"
                folder = space.locate(root, args.resume)
                if not folder:
                    raise PlanFormatError("未找到固定需求目录")
                if args.check:
                    rows = space.check_files(root, folder)
                    print(json.dumps(rows, ensure_ascii=False))
                    return space.check_exit(rows)
                warnings = refresh(root, args.resume, recover=args.recover)
                print(json.dumps({"工作台待刷新": warnings}, ensure_ascii=False))
                return 2 if warnings else 0
            batch = None
            if args.record:
                if (
                    args.stage
                    or args.note
                    or not args.record.resolve().is_relative_to((PROJECT_ROOT / ".runtime").resolve())
                ):
                    parser.error("--record 只接收 .runtime 内的脱敏轮次，不能同时写阶段")
                batch = json.loads(args.record.read_text(encoding="utf-8-sig"))
                if not isinstance(batch, dict):
                    parser.error("轮次必须为对象")
            result = dossier(PROJECT_ROOT / "workspace", args.resume, args.stage or "", args.note or "", batch=batch)
            if args.summary:
                result = {
                    **result.get("测试档案", {"状态": "没有计划，无法判定"}),
                    **{k: result[k] for k in ("记录已保存", "工作台待刷新") if k in result},
                }
                result.pop("历史", None)
                for item in result.get("累计", {}).values():
                    item.pop("场景", None)
            code = refresh_code(result.get("工作台待刷新", []))
            if "记录已保存" in result:
                result.update(exit_code=code, 需要重新执行测试=False)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return code
        if args.publish:
            if (
                args.out
                or args.previous
                or args.record
                or args.summary
                or args.stage
                or args.note
                or args.template != DEFAULT_TEMPLATE
            ):
                parser.error("--publish 只接受 --plan、--title、--tapd")
            notices = []
            path = publish_plan(
                PROJECT_ROOT / "workspace",
                args.publish,
                args.title or "需求",
                args.plan,
                args.tapd,
                notices=notices,
                iteration=args.iteration,
            )
            if notices:
                print(
                    json.dumps(
                        dict(计划已保存=True, 路径=str(path), 工作台待刷新=notices, exit_code=refresh_code(notices)),
                        ensure_ascii=False,
                    )
                )
            else:
                print(path)
            return refresh_code(notices)
        if not args.out or args.stage or args.note or args.record or args.summary:
            parser.error("生成看板需 --out；阶段记录请用 --resume")
        out = build(args.plan, args.out, args.template, args.tapd, args.previous)
    except (OSError, ValueError) as exc:
        print(f"[plan_to_html] 失败：{exc}", file=sys.stderr)
        return 2
    print(f"[plan_to_html] 已生成：{out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
