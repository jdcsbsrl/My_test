"""审核 Git 暂存内容。人工批准绑定暂存差异指纹，仅保存在本地 Git 目录。"""

from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from modules.trae_test.orchestrator.audit_agent_enhanced import AuditAgent


def git(*args: str) -> bytes:
    return subprocess.run(["git", *args], check=True, capture_output=True).stdout


def staged_fingerprint() -> str:
    diff = git("diff", "--cached", "--binary", "--no-ext-diff", "--no-textconv", "--no-renames")
    return hashlib.sha256(diff).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--approve-reviewed", action="store_true", help="仅供用户完成暂存内容人工审核后运行")
    args = parser.parse_args()
    try:
        paths = git("diff", "--cached", "--name-only", "--no-renames", "-z").decode("utf-8").split("\0")
        deleted = set(
            git("diff", "--cached", "--name-only", "--no-renames", "--diff-filter=D", "-z").decode("utf-8").split("\0")
        )
        approval = Path(git("rev-parse", "--git-path", "codex-submission-review.sha256").decode().strip())
        fingerprint = staged_fingerprint()
        agent = AuditAgent()
        blocked = False
        review = False
        for path in filter(None, paths):
            if path in deleted:
                continue  # 允许删除已误入版本控制的凭据文件
            data = git("show", f":{path}")
            try:
                content = data.decode("utf-8")
                if "\0" in content:
                    raise UnicodeError
            except UnicodeError:
                print(f"[REVIEW] {path}: binary or non-UTF-8 content")
                review = True
                continue
            result = agent.audit_submission(content, path)
            for issue in result.issues:
                print(f"[{issue.rule_id}] {path}: {issue.message}")
                blocked |= issue.severity == "error"
                review |= issue.severity == "manual_review"
        if blocked:
            print("[BLOCKED] Remove credentials before committing.")
            return 2
        if staged_fingerprint() != fingerprint:
            print("[BLOCKED] Staged content changed during review.")
            return 2
        if args.approve_reviewed:
            if not review:
                print("[OK] No manual review required.")
                return 0
            approval.write_text(fingerprint, encoding="ascii")
            print("[OK] User review recorded locally for this staged content.")
            return 0
        if review and (not approval.exists() or approval.read_text(encoding="ascii").strip() != fingerprint):
            print("[BLOCKED] User review required. After review, run with --approve-reviewed.")
            return 1
        print("[OK] Staged security audit passed.")
        return 0
    except (OSError, UnicodeError, subprocess.CalledProcessError):
        print("[BLOCKED] Unable to audit staged content.")
        return 2


if __name__ == "__main__":
    sys.exit(main())
