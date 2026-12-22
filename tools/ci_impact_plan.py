"""Print an offline CI impact plan from a JSON document on standard input."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from modules.auto_test.core.ci_impact_selection import load_impact_json, plan_ci_impact  # noqa: E402


def git_changed_paths(root: Path, base: str) -> list[str]:
    """Read tracked differences against a local tree plus untracked, non-ignored files."""
    if not isinstance(base, str) or not base.strip():
        raise ValueError("A local Git base is required")

    def git(*args: str) -> bytes:
        try:
            return subprocess.run(
                ["git", *args],
                cwd=root,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=True,
                env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"},
            ).stdout
        except (OSError, subprocess.CalledProcessError) as exc:
            raise ValueError("Cannot read the requested local Git change range") from exc

    tree = git("rev-parse", "--verify", "--end-of-options", f"{base}^{{tree}}").decode("ascii").strip()
    tracked = git("diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--name-only", "-z", tree, "--")
    staged = git("diff", "--cached", "--no-ext-diff", "--no-textconv", "--no-renames", "--name-only", "-z", tree, "--")
    untracked = git("ls-files", "--others", "--exclude-standard", "-z")
    return sorted({os.fsdecode(path) for path in (tracked + staged + untracked).split(b"\0") if path})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--git-base", help="Read local tracked and untracked changes against this Git tree or ref")
    args = parser.parse_args(argv)
    try:
        document = load_impact_json(sys.stdin.read())
        if (
            not isinstance(document, dict)
            or not isinstance(document.get("cases"), list)
            or not isinstance(document.get("dependencies"), dict)
        ):
            raise ValueError("Expected cases and dependencies")
        if args.git_base is not None:
            if "changes" in document:
                raise ValueError("Provide changes or --git-base, not both")
            changes = git_changed_paths(PROJECT_ROOT, args.git_base)
        else:
            changes = document.get("changes")
            if not isinstance(changes, list):
                raise ValueError("Expected changes or --git-base")
        result = plan_ci_impact(document["cases"], document["dependencies"], changes)
    except (ValueError, TypeError) as error:
        print(f"Invalid impact input: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
