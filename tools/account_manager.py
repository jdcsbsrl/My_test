"""Offline configuration check. Never print credentials or contact ERP."""

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
try:
    from modules.auto_test import account_manager as accounts
except ValueError as exc:
    if __name__ != "__main__":
        raise
    print(json.dumps({"错误": f"configs/accounts.yaml 配置错误：{exc}"}, ensure_ascii=False))
    raise SystemExit(2) from None


def check(env, roles, values):
    rows = []
    seen = {}
    for requested in roles:
        row = dict(
            环境=env,
            选择=requested,
            状态="异常",
            提示=[],
            账号前缀=None,
            浏览器账号="需核对",
            缺少变量=[],
            直接API待补充=[],
        )
        rows.append(row)
        try:
            _, role, implicit = accounts.scope(env, requested, values=values)
            row.update(角色=role, 隐式默认=implicit)
            account = accounts.resolve_scoped(env, role, implicit, values)
        except ValueError as exc:
            row["提示"].append(str(exc))
            continue
        row["状态"] = "已配置" if account else "未配置"
        if not account:
            continue
        row.update(账号前缀=account.prefix, 浏览器账号="齐全")
        if account.prefix != accounts.prefixes(env, role)[0]:
            row["提示"].append("使用兼容变量")
        if account.username in seen and seen[account.username] != role:
            row["提示"].append("与其他角色共用账号，需核实")
        seen[account.username] = role
        if implicit and account.prefix != env.upper() and values.get(env.upper() + "_USERNAME"):
            row["提示"].append("旧默认账号已被角色配置替代")
    return rows


def account_fields(values):
    return {k: v for k, v in values.items() if k.startswith(("TEST_", "UAT_")) or k in accounts.ROLE_KEYS}


def local_config(path):
    return account_fields(accounts.read_local(path))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="兼容原有命令，默认只读检查")
    parser.add_argument("--env", choices=["test", "uat"])
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--role",
        action="append",
        type=str.lower,
        choices=("default", *accounts.ALIASES),
        help="默认检查 default、admin、leader、member",
    )
    group.add_argument("--all-roles", action="store_true", help="额外检查所有已声明角色，包括助理、采购")
    parser.add_argument("--env-file", type=Path, help="只读指定的私有配置，默认使用当前工作树 .env")
    parser.add_argument(
        "--mode", choices=("browser", "api", "full"), default="full", help="浏览器账号、直接 API 登录或完整检查（默认）"
    )
    args = parser.parse_args()
    path = (args.env_file or ROOT / ".env").expanduser().absolute()
    source = {"路径": str(path), "文件存在": path.is_file()}
    try:
        if args.env_file and not path.is_file():
            raise FileNotFoundError
        local = local_config(path)
    except accounts.DotenvError as exc:
        print(json.dumps({"配置来源": source, "错误": str(exc)}, ensure_ascii=False))
        return 2
    except (OSError, UnicodeError) as exc:
        print(json.dumps({"配置来源": source, "错误": type(exc).__name__}, ensure_ascii=False))
        return 2
    process = account_fields(os.environ)
    values = accounts.merged_config(local, process)
    roles = args.role or (
        ["default", *accounts.ROLES]
        if args.all_roles
        else ["default", *[r for r in ("admin", "leader", "member") if r in accounts.ROLES]]
    )
    envs = [args.env] if args.env else ["test", "uat"]
    rows = [row for env in envs for row in check(env, roles, values)]
    declarations = {k: ("环境变量" if k in process else "文件") for k in accounts.ROLE_KEYS if values.get(k)}
    source["角色声明"] = declarations
    api = []
    grouped = set()
    for env in envs if args.mode != "browser" else []:
        missing = []
        compatibility = []
        for key in ("CLIENTID", "ENCRYPT_KEY"):
            target = env.upper() + "_" + key
            actual = accounts.api_setting_source(env, key, values)
            if not actual:
                missing.append(target)
            elif actual != target:
                compatibility.append(f"使用兼容变量 {actual}，建议迁移至 {target}")
            if actual and actual in process and local.get(actual) and local[actual] != process[actual]:
                grouped.add(actual)
        api.append(
            dict(
                环境=env,
                缺少变量=missing,
                提示=compatibility,
                状态="静态参数不全，可另行验证浏览器登录" if missing else "已配置",
            )
        )
    for row in rows:
        env = row["环境"]
        row["环境默认角色"] = accounts.DEFAULTS[env]
        row["角色来源"] = "显式指定" if row["选择"] != "default" else ("角色声明" if declarations else "环境默认")
        if "角色" not in row:
            continue
        role = row["角色"]
        options = accounts.prefixes(env, role)
        if row["隐式默认"]:
            options.append(env.upper())
        causes = set()
        row["来源变量"], problems = accounts.credential_conflicts(
            options, local, process, notes=row["提示"], mode=args.mode, causes=causes
        )
        row["覆盖原因变量"] = sorted(causes)
        row["冲突变量"] = sorted(problems)
        grouped.update(problems)
        if problems:
            row["状态"] = "异常"
            row["提示"].append("请核对冲突变量，使用同一前缀配置凭据")
        chosen = row["账号前缀"]
        row["来源"] = ("环境变量" if chosen + "_USERNAME" in process else "文件") if chosen else "未解析"
        prefix = chosen or next(
            (p for p in options if any(values.get(p + "_" + k) for k in ("USERNAME", "PASSWORD"))), options[0]
        )
        row["缺少变量"] = [
            prefix + "_" + k for k in ("USERNAME", "PASSWORD") if not (values.get(prefix + "_" + k) or "").strip()
        ]
        if args.mode != "browser":
            api_gaps = next(r["缺少变量"] for r in api if r["环境"] == env).copy()
            payload = prefix + "_ENCRYPTED_LOGIN_PASSWORD"
            missing_payload, disabled = accounts.payload_gaps(env, values.get(payload), values)
            if missing_payload:
                api_gaps.append(payload)
            if disabled:
                api_gaps.append(env.upper() + "_ISENCRYPT=true")
            row["直接API待补充"] = api_gaps
    conflicts = sorted(grouped)
    source["运行时覆盖冲突"] = conflicts
    labels = accounts.DISPLAY_NAMES
    summary = []
    for row in rows:
        role = row["选择"]
        actual = row.get("角色", "未解析")
        title = row["环境"].upper() + " " + labels.get(actual, actual)
        if role == "default":
            default = row["环境默认角色"]
            title += f"（当前运行，环境默认{labels.get(default,default)}）"
        message = title + " 浏览器账号" + row["浏览器账号"]
        if row["缺少变量"]:
            message += "，缺少" + "、".join(row["缺少变量"])
        if args.mode != "browser":
            message += "，直接 API " + (
                "需补配置" if row["直接API待补充"] else "参数齐全" if row["账号前缀"] else "需核对账号"
            )
        if row["状态"] == "异常":
            message += "，存在配置冲突"
        summary.append(message)
    print(
        json.dumps(
            {
                "检查模式": args.mode,
                "摘要": summary,
                "配置来源": source,
                "身份核验": "离线未登录",
                "配置": rows,
                "API认证": api,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    if conflicts:
        return 2
    if any(row["缺少变量"] or row["提示"] for row in api) and not any(r["状态"] == "异常" for r in rows):
        return 1
    if any(r["状态"] == "异常" for r in rows):
        return 2
    return int(any(r["状态"] != "已配置" or r["提示"] or r.get("直接API待补充") for r in rows))


if __name__ == "__main__":
    sys.exit(main())
