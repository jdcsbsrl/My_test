"""提交内容安全审核。发现中不包含匹配到的原始值。"""

import re

from ..audit_models import AuditResult

_PLACEHOLDERS = re.compile(
    r"^(?:|xxx+|\*+|null|none|example|changeme|placeholder|your[_ -].*|\$\{[a-z_][a-z0-9_]*\}|<[^<>]+>)$",
    re.IGNORECASE,
)
_SECRET_LITERAL = re.compile(r"""(?ix)\b(?:[a-z0-9_]*(?:password|passwd|pwd|secret|api_key|access_token))\b
    ['"]?\s*[:=]\s*(['"])([^'"\r\n]+)\1""")
_SHELL_VARIABLE = re.compile(r"\$(?:[A-Za-z_][A-Za-z0-9_]*|[0-9]|\{(?:[A-Za-z_][A-Za-z0-9_]*|[0-9]+)\})")
_SHELL_ASSIGNMENT_PREFIX = re.compile(
    r"\s*(?:(?:[A-Za-z_][\w-]*\)\s*)|(?:(?:local|export)\s+))?" r'(?:[A-Za-z_]\w*="[^"\r\n]*";\s*)*'
)


def _workflow_run_lines(content: str) -> set[int]:
    """Locate indented lines of GitHub Actions run block scalars."""
    lines = set()
    block_indent = None
    for number, line in enumerate(content.splitlines()):
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        if block_indent is not None and indent > block_indent:
            lines.add(number)
            continue
        block_indent = None
        header = re.match(r"^( *)(?:- +)?run:\s*\|[+-]?\s*(?:#.*)?$", line)
        if header:
            block_indent = line.index("run:")
    return lines


def _is_workflow_shell_reference(content: str, match: re.Match[str], run_lines: set[int]) -> bool:
    """Recognize a double-quoted shell variable in a simple assignment."""
    if match.group(1) != '"' or not _SHELL_VARIABLE.fullmatch(match.group(2)):
        return False
    line_number = content.count("\n", 0, match.start())
    if line_number not in run_lines:
        return False
    start = content.rfind("\n", 0, match.start()) + 1
    end = content.find("\n", match.end())
    if end == -1:
        end = len(content)
    return bool(
        _SHELL_ASSIGNMENT_PREFIX.fullmatch(content[start : match.start()])
        and re.fullmatch(r"\s*(?:;;)?\s*", content[match.end() : end])
    )


_ENV_LITERAL = re.compile(
    r"(?im)^\s*(?:export\s+)?[a-z0-9_]*(?:password|passwd|pwd|secret|api_key|access_token)"
    r"\s*=\s*([^\s#'\"]+)\s*(?:#.*)?$"
)
_DB_CREDENTIAL = re.compile(r"""(?ix)\b(?:[a-z0-9_]*(?:db|database|postgres|pg)[a-z0-9_]*[_-]
    (?:host|hostname|user|username|port|address))\b['"]?\s*[:=]\s*(['"])([^'"\r\n]+)\1""")
_DB_URI = re.compile(r"(?i)\b(?:postgres(?:ql)?|mysql|mariadb|mssql)(?:\+[\w]+)?://[^\s'\"<>]+")
_DB_ENV_CREDENTIAL = re.compile(
    r"(?im)^\s*(?:export\s+)?[a-z0-9_]*(?:db|database|postgres|pg)[a-z0-9_]*"
    r"[_-](?:host|hostname|user|username|password|pwd|address|port)\s*=\s*([^\s#'\"]+)\s*(?:#.*)?$"
)
_PG_ENV_CREDENTIAL = re.compile(
    r"(?im)^\s*(?:export\s+)?(?:PGHOST|PGUSER|PGPASSWORD|PGDATABASE|PGPORT)" r"\s*=\s*([^\s#'\"]+)\s*(?:#.*)?$"
)
_IP_ADDRESS = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
_DB_CONTEXT = re.compile(
    r"(?i)\b(?:postgres(?:ql)?|psycopg\w*|sqlalchemy|database(?:_url)?|"
    r"\w*db_(?:host|user|password|name|port|pool|helper)|pg(?:host|user|password|database)|"
    r"jdbc|create_engine|alter default privileges|select\s+.+?\s+from|"
    r"insert\s+into|create\s+table|alter\s+table)\b|数据库|数据库连接|数据库账号"
)
_CONTEXT_CONNECTION_LITERAL = re.compile(
    r"""(?ix)\b(?:host|hostname|username|user|address)\b['"]?\s*[:=]\s*(['"])([^'"\r\n]+)\1"""
)
_YAML_SECRET = re.compile(
    r"(?im)^\s*(?:[a-z0-9_]*(?:password|passwd|pwd|secret|api_key|access_token))" r"\s*:\s*([^\s#'\"]+)\s*(?:#.*)?$"
)
_YAML_CONNECTION = re.compile(r"(?im)^\s*(?:host|hostname|username|user|address|port)\s*:\s*([^\s#'\"]+)\s*(?:#.*)?$")


class SubmissionSecurityAuditor:
    """审核单个提交文件，数据库相关内容需要人工复核。"""

    def audit(self, content: str, path: str = "") -> AuditResult:
        result = AuditResult()
        location = path
        name = path.replace("\\", "/").rsplit("/", 1)[-1].lower()
        if name in {"secret.txt", ".pgpass", "pgpass.conf"}:
            result.add_error("SUBMISSION_CREDENTIAL_FILE", "禁止提交凭据文件", location)
        patterns = [
            (_SECRET_LITERAL, "SUBMISSION_SECRET_LITERAL"),
            (_DB_CREDENTIAL, "SUBMISSION_DB_CONNECTION_LITERAL"),
        ]
        normalized_path = path.replace("\\", "/").lower()
        workflow_lines = (
            _workflow_run_lines(content)
            if normalized_path.startswith(".github/workflows/") and name.endswith((".yml", ".yaml"))
            else set()
        )
        if name.startswith(".env") or name.endswith((".env", ".yaml", ".yml", ".conf", ".ini", ".md")):
            patterns.extend(
                [
                    (_ENV_LITERAL, "SUBMISSION_SECRET_LITERAL"),
                    (_DB_ENV_CREDENTIAL, "SUBMISSION_DB_CONNECTION_LITERAL"),
                    (_PG_ENV_CREDENTIAL, "SUBMISSION_DB_CONNECTION_LITERAL"),
                ]
            )
        for pattern, rule in patterns:
            for match in pattern.finditer(content):
                value = match.group(match.lastindex)
                if pattern is _SECRET_LITERAL and _is_workflow_shell_reference(content, match, workflow_lines):
                    continue
                if not _PLACEHOLDERS.fullmatch(value.strip()):
                    result.add_error(rule, "检测到可能的凭据或连接信息，请移除后重审", location)
                    break
        if _DB_URI.search(content):
            result.add_error("SUBMISSION_DB_URI", "禁止提交数据库连接串", location)
        if name.endswith((".yaml", ".yml", ".conf", ".ini")):
            for match in _YAML_SECRET.finditer(content):
                if not _PLACEHOLDERS.fullmatch(match.group(1).strip()):
                    result.add_error("SUBMISSION_SECRET_LITERAL", "疑似配置凭据，请移除后重审", location)
                    break
        db_context = bool(
            _DB_CONTEXT.search(content) or _DB_CONTEXT.search(path) or name.endswith((".sql", ".dump", ".backup"))
        )
        if db_context and _IP_ADDRESS.search(content):
            result.add_error("SUBMISSION_DB_ADDRESS", "疑似数据库相关地址，请移除后重审", location)
        if db_context:
            for match in _CONTEXT_CONNECTION_LITERAL.finditer(content):
                if not _PLACEHOLDERS.fullmatch(match.group(2).strip()):
                    result.add_error("SUBMISSION_DB_CONNECTION_LITERAL", "疑似数据库地址或账号，请移除后重审", location)
                    break
            if name.endswith((".yaml", ".yml", ".conf", ".ini")):
                for match in _YAML_CONNECTION.finditer(content):
                    if not _PLACEHOLDERS.fullmatch(match.group(1).strip()):
                        result.add_error(
                            "SUBMISSION_DB_CONNECTION_LITERAL", "疑似数据库连接配置，请移除后重审", location
                        )
                        break
        if db_context or name.endswith((".sql", ".dump", ".backup")):
            from ..audit_models import AuditIssue

            result.issues.append(
                AuditIssue(
                    severity="manual_review",
                    rule_id="SUBMISSION_DB_REVIEW",
                    category="security",
                    message="数据库相关内容需要用户审核",
                    location=location,
                )
            )
        return result
