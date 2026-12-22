"""Local ERP identity resolution. Only load_local applies dotenv to the process. No network or credential logging."""

import os
from contextvars import ContextVar
from contextlib import contextmanager
from dataclasses import dataclass, field
import re
from pathlib import Path
import yaml

ROOT = Path(__file__).resolve().parents[2]
ROLE_KEYS = ("ERP_ACCOUNT_ROLE", "WEEKLY_REPORT_ROLE", "SALES_VOLUME_ROLE")


class PolicyError(ValueError):
    """Safe configuration error without YAML source text."""


class PolicyLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        result = super().construct_mapping(node, deep)
        if len(result) != len(node.value):
            raise PolicyError(f"第 {node.start_mark.line+1} 行附近有重复键")
        return result


def read_policy(path):
    try:
        loader = PolicyLoader(path.read_text(encoding="utf-8-sig"))
        try:
            raw = loader.get_single_data()
        finally:
            loader.dispose()
    except (OSError, UnicodeError, yaml.YAMLError):
        raise PolicyError("无法读取角色配置，请检查文件及 YAML 格式") from None
    if not isinstance(raw, dict) or not isinstance(raw.get("roles"), dict) or not raw["roles"]:
        raise PolicyError("roles 必须是非空映射")

    def normalize(name):
        if not isinstance(name, str) or not re.fullmatch("[a-zA-Z][a-zA-Z0-9_]*", name.strip()):
            raise PolicyError("角色名及别名须以字母开头，仅允许英文字母、数字和下划线")
        return name.strip().lower()

    roles, aliases, labels = {}, {}, {}
    for key, names in raw["roles"].items():
        role = normalize(key)
        if not isinstance(names, list):
            raise PolicyError(f"roles.{role} 的别名必须为列表")
        roles[role] = [normalize(n) for n in names]
        for name in (role, *roles[role]):
            if name in aliases or name == "default":
                raise PolicyError("角色或别名重复，或使用保留名称 default")
            aliases[name] = role
    defaults = raw.get("defaults")
    if not isinstance(defaults, dict) or set(defaults) != {"test", "uat"}:
        raise PolicyError("defaults 必须包含且仅包含 test 和 uat")
    defaults = {k: normalize(v) for k, v in defaults.items()}
    for env, role in defaults.items():
        if role not in roles:
            raise PolicyError(f"defaults.{env} 未指向已定义的规范角色")
    display = raw.get("display_names", {})
    if not isinstance(display, dict):
        raise PolicyError("display_names 必须为映射")
    for key, label in display.items():
        role = normalize(key)
        if role not in roles or role in labels or not isinstance(label, str) or not label.strip():
            raise PolicyError("display_names 需要唯一的已定义角色和非空名称")
        labels[role] = label.strip()
    return roles, aliases, defaults, labels


ROLES, ALIASES, DEFAULTS, DISPLAY_NAMES = read_policy(ROOT / "configs/accounts.yaml")


@dataclass(frozen=True, repr=False)
class Account:
    env: str
    role: str
    prefix: str
    username: str
    password: str = field(hash=False)

    def __repr__(self):
        return f"Account({self.env}, {self.role})"


@dataclass(frozen=True)
class ExecutionContext:
    environment: str
    role: str | None
    auth_method: str


current_context = ContextVar("erp_execution_context", default=None)
current_config = ContextVar("erp_session_config", default=None)


@contextmanager
def execution_context(config, env, role, method):
    token = current_context.set(ExecutionContext(env, role, method))
    config_token = current_config.set(config)
    try:
        yield
    finally:
        current_config.reset(config_token)
        current_context.reset(token)


def scope(env, role=None, *, values=None):
    ctx = current_context.get()
    if (
        values is None
        and ctx
        and ctx.environment == env.strip().lower()
        and (role or "default").strip().lower() == "default"
    ):
        if ctx.role:
            return scope(env, ctx.role, values={})
        return ctx.environment, DEFAULTS[ctx.environment], True
    values = os.environ if values is None else values
    env = env.strip().lower()
    if env not in ("test", "uat"):
        raise ValueError("ERP 账号仅支持 test/uat")
    role = (role or "default").strip().lower()
    if role == "default":
        declared = {ALIASES.get(v.strip().lower(), v.strip().lower()) for key in ROLE_KEYS if (v := values.get(key))}
        if len(declared) > 1:
            raise ValueError("运行角色与专项测试角色冲突")
        role = next(iter(declared), "default")
    if role == "default":
        return env, DEFAULTS[env], True
    if role not in ALIASES:
        raise ValueError("未知 ERP 角色，禁止回退")
    return env, ALIASES[role], False


def prefixes(env, role):
    return [env.upper() + "_" + name.upper() for name in (role, *ROLES[role])]


def resolve(env, role=None, *, values=None):
    env, role, implicit = scope(env, role, values=values)
    return resolve_scoped(env, role, implicit, os.environ if values is None else values)


def resolve_scoped(env, role, implicit, values):
    def pair(prefix):
        return tuple((values.get(prefix + "_" + key) or "").strip() for key in ("USERNAME", "PASSWORD"))

    options = prefixes(env, role) if role != "default" else []
    configured = [(p, parts) for p in options if any(parts := pair(p))]
    if not configured and implicit:
        legacy = pair(env.upper())
        if any(legacy):
            configured = [(env.upper(), legacy)]
    if not configured:
        return None
    prefix, (user, password) = configured[0]
    if not all(all(parts) for _, parts in configured):
        raise ValueError(f"{env}/{role} 账号密码未成对配置")
    if len({parts for _, parts in configured}) != 1:
        raise ValueError(f"{env}/{role} 角色别名凭据冲突")
    return Account(env, role, prefix, user, password)


def credential(env, name, role=None):
    account = resolve(env, role)
    if not account:
        return None
    return account.username if name == "USERNAME" else account.password


def scoped_value(env, key, role=None, *, values=None):
    env, role, implicit = scope(env, role, values=values)
    values = os.environ if values is None else values
    # Legacy payload lookup does not require the caller to have loaded a username yet.
    # Actual login still requires a complete account via resolve().
    if implicit and not any(
        (values.get(p + "_" + field) or "").strip() for p in prefixes(env, role) for field in ("USERNAME", "PASSWORD")
    ):
        return values.get(env.upper() + "_" + key) or None
    account = resolve_scoped(env, role, implicit, values)
    if account:
        return values.get(account.prefix + "_" + key) or None
    vals = {values.get(p + "_" + key) for p in prefixes(env, role)} - {None, ""}
    if len(vals) > 1:
        raise ValueError(f"{env}/{role} 认证参数冲突")
    return next(iter(vals), None)


def verify_identity(body, expected):
    """Match the authenticated login ID, independent of business permission assertions."""
    if not isinstance(body, dict) or body.get("code", 200) not in (200, "200", 0, "0"):
        return False
    data = body.get("data") or body
    if not isinstance(data, dict):
        return False
    user = data.get("user") or data.get("userInfo") or data
    if not isinstance(user, dict):
        return False
    actual = user.get("userName") or user.get("username") or user.get("loginName")
    if not actual:
        return False
    if str(actual).strip() != expected.strip():
        raise RuntimeError("实际登录身份与指定账号不一致，已停止当前会话")
    return True


def require_identity(get, expected):
    """Try only the project's existing authenticated, read-only profile routes."""
    for path in ("/oms-admin/getInfo", "/oms-admin/system/user/getInfo"):
        try:
            response = get(path)
            if getattr(response, "status_code", getattr(response, "status", None)) != 200:
                continue
            body = response.json()
        except (OSError, ValueError):
            continue
        if verify_identity(body, expected):
            return
    raise RuntimeError("无法核验登录身份，当前角色未验证")


def role_selected():
    ctx = current_context.get()
    return bool(ctx.role) if ctx else not scope(os.getenv("TEST_ENV", "test"))[2]


def credential_keys(prefix):
    return [prefix + "_" + key for key in ("USERNAME", "PASSWORD", "ENCRYPTED_LOGIN_PASSWORD", "TOKEN")]


def alias_diagnostics(options, values):
    """Compare effective role aliases without treating the legacy default as an alias."""
    groups = {}
    for prefix in options:
        env, _, alias = prefix.partition("_")
        if alias.lower() in ALIASES:
            groups.setdefault((env.lower(), ALIASES[alias.lower()]), []).append(prefix)
    conflicts = set()
    notes = []
    for (env, role), names in groups.items():
        active = {p: [k for k in credential_keys(p) if (values.get(k) or "").strip()] for p in names}
        active = {p: keys for p, keys in active.items() if keys}
        if len(active) < 2:
            continue
        try:
            account = resolve(env, role, values=values)
        except ValueError:
            conflicts.update(k for keys in active.values() for k in keys)
            notes.append("角色别名账号不完整或不一致，请核对同一角色的账号和密码")
            continue
        if not account:
            for field in ("TOKEN", "ENCRYPTED_LOGIN_PASSWORD"):
                keys = [p + "_" + field for p in active if p + "_" + field in active[p]]
                if len({values[k] for k in keys}) > 1:
                    conflicts.update(keys)
                    notes.append(f"同一角色的 {field} 配置不一致")
                elif len(keys) > 1:
                    notes.append("、".join(keys) + " 重复配置，请保留一份")
            continue
        selected = account.prefix
        for other, keys in active.items():
            if other == selected:
                continue
            unused = False
            for key in credential_keys(other)[2:]:
                target = selected + key[len(other) :]
                if key in keys and values.get(target) != values[key]:
                    unused = True
                    if target in active.get(selected, []):
                        conflicts.add(target)
                    conflicts.add(key)
                    notes.append(f"{key} 未生效，当前账号使用 {selected}，请核实身份后统一配置到 {target}")
            if not unused:
                notes.append(f"{other} 与 {selected} 存在重复配置，当前使用 {selected}")
    return conflicts, notes


def credential_conflicts(options, local, process, *, notes=None, mode="full", causes=None):
    ignored = {"full": (), "api": ("_TOKEN",), "browser": ("_TOKEN", "_ENCRYPTED_LOGIN_PASSWORD")}[mode]
    names = [key for p in options for key in credential_keys(p)]
    sources = {
        name: [k for k in names if (values.get(k) or "").strip()]
        for name, values in (("文件", local), ("环境变量", process))
    }
    left = sources["文件"]
    conflicts = set()
    # Legacy defaults are fallback credentials, not aliases of named accounts.
    merged = merged_config(local, process)
    for p in options:
        file_keys = credential_keys(p)
        hidden = [
            k for k in file_keys if not k.endswith(ignored) and k in left and (k not in merged or merged[k] != local[k])
        ]
        if hidden:
            conflicts.update(hidden)
            if any(k not in merged for k in hidden):
                conflicts.update(k for k in file_keys if k in process and not k.endswith(ignored) and k not in left)
                if causes is not None:
                    causes.update(k for k in file_keys if k in process and k.endswith(ignored))
    alias_errors, alias_notes = alias_diagnostics(
        options, {k: merged[k] for k in names if k in merged and not k.endswith(ignored)}
    )
    conflicts.update(alias_errors)
    if notes is not None:
        notes.extend(alias_notes)
    return sources, conflicts


def merged_config(local, process, *, override=False):
    """A higher-priority source owns a whole credential group, even when incomplete."""
    low, high = (process, local) if override else (local, process)
    result = {**low, **high}
    for env in ("TEST", "UAT"):
        for prefix in [env, *prefixes_for_env(env)]:
            keys = credential_keys(prefix)
            if any(k in high for k in keys):
                for key in keys:
                    if key not in high:
                        result.pop(key, None)
    return result


class DotenvError(ValueError):
    pass


def read_local(path):
    """Parse complete quoted values without interpolation or printing source lines."""
    from dotenv.parser import parse_stream

    if not path.is_file():
        return {}
    values = {}
    with path.open(encoding="utf-8-sig") as stream:
        for item in parse_stream(stream):
            if item.error:
                raise DotenvError(f".env 第 {item.original.line} 行附近格式错误")
            if item.key and item.value is not None:
                values[item.key] = item.value
    return values


def load_local(path=None, *, override=False):
    """Apply process-wide settings only during startup, before concurrent sessions."""
    local = read_local(path or ROOT / ".env")
    merged = merged_config(local, os.environ, override=override)
    for key in local:
        if key in merged:
            os.environ[key] = merged[key]
    if override:
        for env in ("TEST", "UAT"):
            for prefix in [env, *prefixes_for_env(env)]:
                for key in credential_keys(prefix):
                    if key not in merged:
                        os.environ.pop(key, None)


def prefixes_for_env(env):
    return [env + "_" + name.upper() for name in ALIASES]


def api_setting_source(env, key, values=None):
    values = os.environ if values is None else values
    env = env.upper()
    if env not in ("TEST", "UAT") or key not in ("CLIENTID", "ENCRYPT_KEY"):
        raise ValueError("不支持的 ERP 认证配置")
    # Historical TEST_TEST_* and TEST_UAT_* keys stay within the same environment.
    for prefix in (env, "TEST_" + env):
        value = (values.get(f"{prefix}_{key}") or "").strip()
        if value:
            return f"{prefix}_{key}"
    return None


def api_setting(env, key, values=None):
    values = os.environ if values is None else values
    name = api_setting_source(env, key, values)
    return values[name].strip() if name else None


def encryption_enabled(env, values):
    flag = values.get(env.upper() + "_ISENCRYPT") or values.get("TEST_" + env.upper() + "_ISENCRYPT") or "true"
    return flag.strip().lower() == "true"


def payload_gaps(env, value, values):
    return not (value and value.strip()), not encryption_enabled(env, values)


def encrypted_payload(env, role=None, *, values=None):
    value = scoped_value(env, "ENCRYPTED_LOGIN_PASSWORD", role, values=values)
    return None if any(payload_gaps(env, value, os.environ if values is None else values)) else value
