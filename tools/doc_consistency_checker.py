"""Validate the cross-file contract between AGENTS.md and project practices."""

from __future__ import annotations

import argparse
import subprocess
import json
import re
import posixpath
from pathlib import Path

CORE_DOCS = (
    "docs/TRAE_TEST_WORKFLOW.md",
    "docs/AUTO_TEST_WORKFLOW.md",
    "docs/LOCAL_KNOWLEDGE_BASE_GUIDE.md",
    "docs/KNOWLEDGE_BASE_UPDATE_WORKFLOW.md",
    "docs/KNOWLEDGE_BASE_RETRIEVER.md",
    "docs/ARCHITECTURE.md",
    "docs/CODING_RULES.md",
    "docs/PROJECT_ARTIFACT_PLACEMENT.md",
    "docs/AGENT_RULES.md",
    "docs/VIRTUAL_ENV.md",
)

FRONTMATTER_REQUIRED_FIELDS = ("title", "purpose", "version", "updated", "authority")

REQUIRED_ROUTES = {
    "需求分析与测试计划": ".agents/skills/erp-requirement-test-plan/SKILL.md",
    "测试用例生成": "docs/TRAE_TEST_WORKFLOW.md",
    "自动化测试执行": "docs/AUTO_TEST_WORKFLOW.md",
    "知识库检索": "docs/KNOWLEDGE_BASE_RETRIEVER.md",
    "知识库更新": "docs/KNOWLEDGE_BASE_UPDATE_WORKFLOW.md",
    "文件与产物管理": "docs/PROJECT_ARTIFACT_PLACEMENT.md",
    "代码审核": "docs/AGENT_RULES.md",
    "文档维护": "tools/doc_consistency_checker.py",
}

REMOVED_REFERENCES = (
    "tools/clean_workspace.py",
    ".trae/rules/agent_rules.md",
    ".trae/rules/coding_rules.md",
    ".trae/rules/project_rules.md",
)

DOCUMENT_ROOTS = ("AGENTS.md", "README.md", "docs", "configs/README.md")

STALE_REFERENCES = (
    ("tools/multi_agent_runner.py", "旧多 Agent 入口不应出现在正式文档中"),
    ("modules.auto_test.api.api_client", "旧 API 模块路径已不存在"),
    ("modules/auto_test/api/api_client.py", "旧 API 模块路径已不存在"),
    ("tools/verify_test_env.py", "环境验证脚本已不存在"),
    ("tools/customer_openapi_field_compare.py", "客户 OpenAPI 比较脚本已不存在"),
    ("configs/test_env.yaml", "test_env 当前没有独立的已提交 YAML"),
    ("export_to_json(", "测试用例不再通过旧 JSON 导出接口交接"),
    ("import_results(", "测试结果不再通过旧 JSON 导回接口交接"),
    ("run_tests(", "自动化执行不再通过旧 ApiClient.run_tests 接口"),
    ("workspace/test_erp/", "旧工作区输出路径已废弃"),
)


def markdown_links(text):
    """跳过代码块、行内代码和注释；保留真实链接，移除锚点。"""
    visible = []
    fence = ""
    for line in text.splitlines():
        if fence:
            if re.fullmatch(r" {0,3}" + re.escape(fence[0]) + "{" + str(len(fence)) + r",}\s*", line):
                fence = ""
            continue
        marker = re.match(r" {0,3}([\x60]{3,}|~{3,})", line)
        if marker:
            fence = marker.group(1)
        elif not line.startswith(("    ", "\t")):
            visible.append(line)
    body = re.sub(r"<!--.*?-->", "", "\n".join(visible), flags=re.S)
    body = re.sub(r"(\x60+).*?\1", "", body)
    for raw in re.findall(r"\[[^\]]+\]\(([^)]+)\)", body):
        target = raw.strip().strip("<>").split("#", 1)[0].split("?", 1)[0]
        if target and not re.match(r"^(?:[a-zA-Z][a-zA-Z0-9+.-]*:|//)", target):
            yield target


class DocConsistencyChecker:
    """Check links, routes, entry points, stale references and frontmatter."""

    def __init__(self, project_root: Path | str | None = None):
        self.project_root = Path(project_root or Path(__file__).resolve().parents[1])
        self.issues: list[dict[str, str]] = []
        self.warnings: list[dict[str, str]] = []

    def _issue(self, rule: str, message: str, location: str = "") -> None:
        self.issues.append({"type": rule, "message": message, "location": location})

    def _warning(self, rule: str, message: str, location: str = "") -> None:
        self.warnings.append({"type": rule, "message": message, "location": location})

    def _iter_document_paths(self):
        """Return project documents whose local references must remain valid."""
        seen = set()
        for relative_root in DOCUMENT_ROOTS:
            root = self.project_root / relative_root
            candidates = sorted(root.glob("*.md")) if root.is_dir() else [root]
            for path in candidates:
                if path.is_file() and path not in seen:
                    seen.add(path)
                    yield path

    def _read_agents(self) -> str:
        path = self.project_root / "AGENTS.md"
        if not path.exists():
            self._issue("missing_agents", "AGENTS.md 不存在", "AGENTS.md")
            return ""
        return path.read_text(encoding="utf-8")

    def check_route_closure(self, content: str) -> None:
        for route, target in REQUIRED_ROUTES.items():
            if route not in content:
                self._issue("missing_route", f"缺少任务路由：{route}", "AGENTS.md")
            if not (self.project_root / target).exists():
                self._issue("missing_route_target", f"路由目标不存在：{target}", target)

    def check_cross_file_links(self, content: str, source_path: Path | None = None) -> None:
        source_path = source_path or (self.project_root / "AGENTS.md")
        for raw_link in markdown_links(content):
            link = raw_link.strip().strip("<>").split("#", 1)[0].split("?", 1)[0]
            if not link or link.startswith(("#", "http:", "https:", "mailto:")):
                continue
            normalized = link.replace("\\", "/")
            if normalized.startswith(("assets/knowledge_base/", "workspace/")):
                continue

            target = (
                (self.project_root / normalized)
                if normalized.startswith(("configs/", "data/", "docs/", "fixtures/", "modules/", "tests/", "tools/"))
                else (source_path.parent / normalized)
            )
            if not target.exists():
                self._issue(
                    "missing_entry_point",
                    f"文档链接目标不存在：{link}",
                    f"{source_path.relative_to(self.project_root)} -> {link}",
                )

    def check_frontmatter(self) -> None:
        for relative_path in CORE_DOCS:
            path = self.project_root / relative_path
            if not path.exists():
                self._issue("missing_core_doc", f"核心文档不存在：{relative_path}", relative_path)
                continue
            content = path.read_text(encoding="utf-8").lstrip()
            if not content.startswith("---"):
                self._issue("missing_frontmatter", f"核心文档缺少 YAML frontmatter：{relative_path}", relative_path)
                continue
            lines = content.splitlines()
            try:
                end = lines[1:].index("---") + 1
            except ValueError:
                self._issue("invalid_frontmatter", f"YAML frontmatter 未闭合：{relative_path}", relative_path)
                continue
            fields = {
                line.split(":", 1)[0].strip()
                for line in lines[1:end]
                if ":" in line and not line.lstrip().startswith("#")
            }
            missing = [field for field in FRONTMATTER_REQUIRED_FIELDS if field not in fields]
            if missing:
                self._issue(
                    "incomplete_frontmatter",
                    f"frontmatter 缺少字段 {', '.join(missing)}：{relative_path}",
                    relative_path,
                )
            frontmatter_version = next(
                (
                    line.split(":", 1)[1].strip().lstrip("v")
                    for line in lines[1:end]
                    if line.strip().startswith("version:")
                ),
                "",
            )
            body_lines = lines[end + 1 :]
            if Path(relative_path).name == "PROJECT_ARTIFACT_PLACEMENT.md":
                history = re.findall(r"^\|\s*v(\d+\.\d+(?:\.\d+)?)\s*\|", content, re.M)
                if (history and history[-1].split(".")[:2] != frontmatter_version.split(".")[:2]) or re.search(
                    r"^# .* v\d+\.", content, re.M
                ):
                    self._issue(
                        "version_mismatch", "产物规范应使用无版本标题，历史末行须匹配当前主次版本", relative_path
                    )
            metadata_lines = []
            for line in body_lines:
                if re.match(r"^#{1,6}\s", line):
                    break
                metadata_lines.append(line)
            body_version = re.search(
                r"版本[：:]\s*v?(\d+(?:\.\d+){1,2})",
                "\n".join(metadata_lines),
            )
            if body_version and frontmatter_version and body_version.group(1) != frontmatter_version:
                self._issue(
                    "version_mismatch",
                    f"frontmatter 版本 {frontmatter_version} 与正文版本 {body_version.group(1)} 不一致：{relative_path}",
                    relative_path,
                )

    def check_removed_references(self) -> None:
        for path in self._iter_document_paths():
            content = path.read_text(encoding="utf-8")
            for reference in REMOVED_REFERENCES:
                if reference in content:
                    self._issue(
                        "removed_tool_reference",
                        f"发现已删除入口引用：{reference}",
                        str(path.relative_to(self.project_root)),
                    )

    def check_stale_references(self) -> None:
        """Reject known retired commands, modules and output paths in docs."""
        for path in self._iter_document_paths():
            content = path.read_text(encoding="utf-8")
            for reference, reason in STALE_REFERENCES:
                if reference in content:
                    self._issue(
                        "stale_document_reference",
                        f"{reason}：{reference}",
                        str(path.relative_to(self.project_root)),
                    )

    def check_index(self, *, checkout=False) -> None:
        """只读取 Git 索引。工作树里存在但未暂存的文件不能满足依赖。"""

        def git(*args):
            return subprocess.check_output(["git", *args], cwd=self.project_root).decode("utf-8")

        refs = ".agents/skills/erp-requirement-test-plan/references/"
        design = "modules/trae_test/utils/case_design.py"
        plan = "tools/plan_to_html.py"
        portfolio = "tools/test_portfolio.py"
        dependencies = {
            "requirement_knowledge": [
                "tools/requirement_knowledge.py",
                plan,
                portfolio,
                "tests/unit/test_requirement_knowledge.py",
            ],
            "requirement_space": ["tools/requirement_space.py"],
            "requirement_history": ["tools/requirement_history.py", plan, "tests/unit/test_plan_to_html.py"],
            "case_design": [design, "tests/unit/test_case_design.py"],
            "plan_to_html": [
                plan,
                "tools/requirement_history.py",
                refs + "plan-dashboard.html",
                "tests/unit/test_plan_to_html.py",
            ],
            "test_portfolio": [portfolio, refs + "portfolio.html", "tests/unit/test_portfolio.py"],
            "tapd-task-template.md": [refs + "tapd-task-template.md"],
        }
        try:
            if not checkout and not git("diff", "--cached", "--name-only").strip():
                self.index_status = "skipped_no_staged_changes"
                return
            self.index_status = "checkout" if checkout else "checked"
            compare = ["--cached"]
            if checkout and git("rev-list", "--parents", "-n", "1", "HEAD").strip().count(" "):
                compare = ["HEAD^", "HEAD"]
            changes = git(
                "diff",
                *compare,
                "--numstat",
                "--no-renames",
                "--diff-filter=AM",
                "--",
                "docs/*.md",
                "README.md",
                "AGENTS.md",
                ".agents/skills/*/SKILL.md",
            )
            for line in changes.splitlines():
                added, removed, path = line.split("\t", 2)
                if added.isdigit() and removed.isdigit() and int(added) + int(removed) >= 20 and int(added):
                    current = git("show", ":" + path)
                    patch = git("diff", *compare, "-U0", "--", path)
                    for field in ("version:", "updated:"):
                        if not re.search(r"^\+" + field, patch, re.M) and re.search("^" + field, current, re.M):
                            self._warning("DOC_METADATA", f"较大改动，请复核 {field} 字段", path)
            tracked = set(git("ls-files", "-z").split("\0"))
            workflow = ".github/workflows/ci-cd.yml"
            try:
                imports = git(
                    "grep",
                    "--cached",
                    "-IlzE",
                    r"^[[:space:]]*(from|import)[[:space:]]+modules[.]auto_test([.]account_manager|[[:space:]]+import[[:space:]]+account_manager)",
                    "--",
                    "*.py",
                )
            except subprocess.CalledProcessError as exc:
                if exc.returncode != 1:
                    raise
                imports = ""
            sources = sorted(path for path in imports.split(chr(0)) if path.endswith(".py") and path in tracked)
            if sources or "modules/auto_test/account_manager.py" in tracked:
                provider = sources[0] if sources else "modules/auto_test/account_manager.py"
                for dep in (
                    "configs/accounts.yaml",
                    "modules/auto_test/account_manager.py",
                    "tools/account_manager.py",
                    "tests/unit/test_account_manager.py",
                    "tests/e2e/test_account_offline.py",
                    "tests/unit/conftest.py",
                ):
                    if dep not in tracked:
                        self._issue("INDEX_DEPENDENCY", f"暂存区缺少 {dep}", provider)
            fixture = "tests/unit/conftest.py"
            if (
                not checkout
                and fixture in git("diff", "--cached", "--name-only", "--", fixture).splitlines()
                and fixture in git("diff", "--name-only", "--", fixture).splitlines()
            ):
                self._warning("INDEX_PARTIAL_FIXTURE", "单测夹具尚有未暂存修改，请对照工作树确认隔离规则", fixture)
            retriever = "modules/trae_test/utils/knowledge_retriever.py"
            if retriever in tracked and fixture not in tracked:
                self._issue("INDEX_DEPENDENCY", f"暂存区缺少 {fixture}", retriever)
            offline = "tests/e2e/test_portfolio_offline.py"
            if workflow in tracked and offline in git("show", ":" + workflow) and offline not in tracked:
                self._issue("INDEX_DEPENDENCY", f"暂存区缺少 {offline}", workflow)
            for source in (
                "AGENTS.md",
                "README.md",
                "modules/trae_test/utils/case_generation_service.py",
                "modules/trae_test/utils/rag_generation.py",
                "tools/case_generator_cli.py",
                "tools/report_generator.py",
                "tools/requirement_history.py",
                "modules/trae_test/utils/excel_generator.py",
                ".agents/skills/erp-requirement-test-plan/SKILL.md",
                plan,
                portfolio,
                "tests/unit/test_case_design.py",
                "tests/unit/test_plan_to_html.py",
                "tests/unit/test_portfolio.py",
            ):
                if source not in tracked:
                    continue
                text = git("show", ":" + source)
                if source.endswith(".md"):
                    for link in markdown_links(text):
                        link = link.strip("<>").replace("\\", "/")
                        if ":" in link or not link.endswith((".py", ".md", ".html")):
                            continue
                        if not link.startswith(("docs/", "tools/", "modules/", "tests/", ".agents/")):
                            link = posixpath.join(posixpath.dirname(source), link)
                        target = posixpath.normpath(link)
                        if (
                            target.startswith(("docs/", "tools/", "modules/", "tests/", ".agents/skills/"))
                            and target not in tracked
                        ):
                            self._issue("INDEX_LINK", f"索引未包含引用目标 {target}", source)
                for marker, paths in dependencies.items():
                    if marker in text or source in paths:
                        for path in paths:
                            if path not in tracked:
                                self._issue("INDEX_DEPENDENCY", f"暂存区缺少 {path}", source)
            for key in (
                "tools/plan_to_html.py",
                "tools/test_portfolio.py",
                "tools/requirement_history.py",
                "tools/requirement_space.py",
                "tools/requirement_knowledge.py",
                "tools/case_generator_cli.py",
                "tools/report_generator.py",
            ):
                if "AGENTS.md" in tracked and key not in tracked:
                    self._issue("INDEX_DEPENDENCY", f"暂存区缺少 {key}", "运行入口")
        except (OSError, UnicodeError, subprocess.CalledProcessError) as exc:
            self._issue("INDEX_UNAVAILABLE", str(exc))

    def run(self) -> dict[str, object]:
        content = self._read_agents()
        self.check_route_closure(content)
        for path in self._iter_document_paths():
            self.check_cross_file_links(path.read_text(encoding="utf-8"), path)
        self.check_frontmatter()
        self.check_removed_references()
        self.check_stale_references()
        return {
            "passed": not self.issues,
            "issues": self.issues,
            "warnings": self.warnings,
            "exit_code": self.exit_code(),
        }

    def exit_code(self) -> int:
        if self.issues:
            return 2
        if self.warnings:
            return 1
        return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="检查 AGENTS.md 与专项文档、代码入口的一致性")
    parser.add_argument("--root", type=Path, default=None, help="项目根目录")
    parser.add_argument("--json", action="store_true", help="仅输出机器可读 JSON")
    parser.add_argument("--check-index", action="store_true", help="额外核对用例和工作台提交依赖")
    parser.add_argument("--checkout", action="store_true", help="CI 检查完整索引，即使没有待提交差异")
    parser.add_argument("--blocking-only", action="store_true", help="警告保留在输出，仅错误阻断")
    args = parser.parse_args()
    checker = DocConsistencyChecker(args.root)
    if args.check_index:
        checker.check_index(checkout=args.checkout)
    result = checker.run()
    if args.check_index:
        status = getattr(checker, "index_status", "unavailable")
        result["index_check"] = {"status": status, "checked": status in ("checked", "checkout")}
        if status == "skipped_no_staged_changes":
            result["index_check"]["message"] = "暂无暂存变更，未检查本批提交依赖"
            if not args.json:
                print(result["index_check"]["message"])
    result["audit_exit_code"] = result["exit_code"]
    result["blocking"] = result["audit_exit_code"] == 2
    if args.blocking_only and not result["blocking"]:
        result["exit_code"] = 0
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        print(f"passed={result['passed']} issues={len(result['issues'])} warnings={len(result['warnings'])}")
        for issue in result["issues"]:
            print(f"ERROR {issue['type']}: {issue['message']} [{issue['location']}]")
        for warning in result["warnings"]:
            print(f"WARNING {warning['type']}: {warning['message']} [{warning['location']}]")
    return int(result["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
