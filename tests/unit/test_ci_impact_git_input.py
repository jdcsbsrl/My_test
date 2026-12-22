"""Local Git input adapter for offline CI impact planning."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from tools.ci_impact_plan import git_changed_paths
from modules.auto_test.core.ci_impact_selection import plan_ci_impact


def git(root, *args, input=None):
    return subprocess.run(["git", *args], cwd=root, input=input, capture_output=True, check=True).stdout


def test_git_changes_include_staged_unstaged_and_untracked(tmp_path):
    git(tmp_path, "init", "-q")
    tree = git(tmp_path, "mktree", input=b"").decode().strip()
    (tmp_path / "staged.py").write_text("first", encoding="utf-8")
    git(tmp_path, "add", "staged.py")
    (tmp_path / "staged.py").unlink()
    (tmp_path / "未跟踪 file.py").write_text("local", encoding="utf-8")
    (tmp_path / ".git" / "info" / "exclude").write_text("ignored.py\n", encoding="utf-8")
    (tmp_path / "ignored.py").write_text("ignored", encoding="utf-8")
    assert git_changed_paths(tmp_path, tree) == ["staged.py", "未跟踪 file.py"]


def test_invalid_base_fails_closed(tmp_path):
    git(tmp_path, "init", "-q")
    for base in ("", "missing-ref", "--help"):
        with pytest.raises(ValueError):
            git_changed_paths(tmp_path, base)


def test_cli_rejects_mixed_change_sources():
    script = Path(__file__).resolve().parents[2] / "tools" / "ci_impact_plan.py"
    result = subprocess.run(
        [sys.executable, str(script), "--git-base", "HEAD"],
        input=json.dumps({"cases": [], "dependencies": {}, "changes": []}),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert "not both" in result.stderr


def test_unmodeled_change_requires_review_even_for_known_leaf_cases():
    cases = [
        {"case_id": "P0", "script_id": "tests/a.py", "content": {"优先级": "P0"}},
        {"case_id": "P2", "script_id": "tests/b.py", "content": {"优先级": "P2"}},
    ]
    result = plan_ci_impact(cases, {"tests/a.py": [], "tests/b.py": []}, ["conftest.py"])
    assert result["selected"] == {"P0": "required_p0"}
    assert result["excluded"] == {}
    assert result["offline_review"] == ["P0", "P2"]
    assert result["unmodeled_changes"] == ["conftest.py"]


@pytest.mark.parametrize(
    "document",
    [
        '{"cases":[],"dependencies":{"a.py":["b.py"],"a.py":[],"b.py":[]},"changes":["b.py"]}',
        '{"cases":[],"dependencies":{},"changes":[],"changes":[]}',
        '{"cases":[{"case_id":"A","case_id":"B"}],"dependencies":{},"changes":[]}',
    ],
)
def test_cli_rejects_duplicate_json_keys(document):
    script = Path(__file__).resolve().parents[2] / "tools" / "ci_impact_plan.py"
    result = subprocess.run([sys.executable, str(script)], input=document, capture_output=True, text=True)
    assert result.returncode == 2
    assert "duplicate" in result.stderr.lower()
    assert not result.stdout


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_impact_json_rejects_non_json_constants(constant):
    from modules.auto_test.core.ci_impact_selection import load_impact_json

    with pytest.raises(ValueError, match="Invalid JSON constant"):
        load_impact_json('{"value":' + constant + "}")
