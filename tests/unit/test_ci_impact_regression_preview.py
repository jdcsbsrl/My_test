"""Regression CLI integration for advisory CI impact previews."""

import json
import sys

import pytest

from tools import run_regression as cli


@pytest.fixture
def impact_input(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "PROJECT_ROOT", tmp_path)
    document = {
        "cases": [
            {"case_id": "critical", "script_id": "tests/a.py", "content": {"优先级": "P0"}},
            {"case_id": "affected", "script_id": "tests/b.py", "content": {"优先级": "P1"}},
        ],
        "dependencies": {"tests/a.py": [], "tests/b.py": ["src/model.py"], "src/model.py": []},
        "changes": ["src/model.py"],
    }
    path = tmp_path / "impact.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return path, document


def run(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["run_regression.py", *args])
    return cli.main()


def test_preview_never_executes_or_opens_registry(impact_input, monkeypatch, capsys):
    from modules.trae_test.utils import case_registry

    def forbidden(*args, **kwargs):
        pytest.fail("Preview must not execute or open the registry")

    monkeypatch.setattr(cli, "run_regression_tests", forbidden)
    monkeypatch.setattr(case_registry, "CaseRegistry", forbidden)
    assert run(monkeypatch, "--ci-impact-input", "impact.json") == 0
    result = json.loads(capsys.readouterr().out)
    assert result["selection_applied"] is False
    assert result["actual_execution_case_ids"] == []
    assert result["impact"]["selected"] == {"affected": "dependency_changed", "critical": "required_p0"}


@pytest.mark.parametrize(
    "args",
    [
        ("--execute",),
        ("--case-id", "A"),
        ("--requirement-id", "123456", "--plan"),
        ("--retest", "failed"),
        ("--simulation-root", "local"),
    ],
)
def test_preview_rejects_execution_and_other_selectors(impact_input, monkeypatch, args):
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, "--ci-impact-input", "impact.json", *args)
    assert exc.value.code == 2


def test_preview_rejects_paths_outside_repository(impact_input, monkeypatch):
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, "--ci-impact-input", "../impact.json")
    assert exc.value.code == 2


def test_git_base_and_explicit_changes_cannot_be_mixed(impact_input, monkeypatch):
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, "--ci-impact-input", "impact.json", "--ci-impact-base", "HEAD")
    assert exc.value.code == 2


def test_git_base_preview_uses_existing_git_adapter(impact_input, monkeypatch, capsys):
    from tools import ci_impact_plan

    path, document = impact_input
    document.pop("changes")
    path.write_text(json.dumps(document), encoding="utf-8")
    calls = []
    monkeypatch.setattr(
        ci_impact_plan, "git_changed_paths", lambda root, base: calls.append((root, base)) or ["src/model.py"]
    )
    assert run(monkeypatch, "--ci-impact-input", "impact.json", "--ci-impact-base", "HEAD") == 0
    assert calls == [(path.parent, "HEAD")]
    assert json.loads(capsys.readouterr().out)["impact"]["selected"]["affected"] == "dependency_changed"


def test_base_requires_input(monkeypatch):
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, "--ci-impact-base", "HEAD")
    assert exc.value.code == 2


def test_preview_rejects_duplicate_json_keys(impact_input, monkeypatch, capsys):
    path, _ = impact_input
    path.write_text(
        '{"cases":[],"dependencies":{"a.py":["b.py"],"a.py":[],"b.py":[]},"changes":["b.py"]}',
        encoding="utf-8",
    )
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, "--ci-impact-input", "impact.json")
    assert exc.value.code == 2
    assert "duplicate" in capsys.readouterr().err.lower()


@pytest.mark.parametrize("args", [("--role", "leader"), ("--scope", "module"), ("--scope", "release")])
def test_preview_rejects_explicit_role_and_scope(impact_input, monkeypatch, args):
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, "--ci-impact-input", "impact.json", *args)
    assert exc.value.code == 2


def test_preview_explicitly_reports_unapplied_filters(impact_input, monkeypatch, capsys):
    assert run(monkeypatch, "--ci-impact-input", "impact.json") == 0
    result = json.loads(capsys.readouterr().out)
    assert result["role_applied"] is False
    assert result["scope_applied"] is False
    assert result["selection_applied"] is False
    assert "requested_scope" not in result
