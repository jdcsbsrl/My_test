import sys

import pytest

from modules.trae_test.orchestrator.audit_agent_enhanced import AuditAgent
from tools import audit_staged_security as gate


def test_credentials_are_blocked_without_echoing_values():
    value = "synthetic-test-value"
    content = "pass" + 'word = "' + value + '"'
    result = AuditAgent().audit_submission(content, "settings.py")
    assert not result.passed
    assert value not in str(result.to_dict())


def test_database_changes_require_review():
    result = AuditAgent().audit_submission("import " + "psycopg2", "client.py")
    assert any(issue.severity == "manual_review" for issue in result.issues)


def test_database_host_and_uri_are_blocked():
    agent = AuditAgent()
    sample_input = "TEST_DB_" + "HOST" + ' = "' + "private.example" + '"'
    assert not agent.audit_submission(sample_input, "settings.py").passed
    uri = "postgres" + "ql://" + "private.example/example"
    assert not agent.audit_submission(uri, "settings.py").passed


def test_unrelated_change_passes():
    result = AuditAgent().audit_submission("def add(a, b): return a + b", "maths.py")
    assert result.passed
    assert not result.issues


@pytest.mark.parametrize(
    "statement,path,blocked",
    [
        ('export {key}="$INPUT_PASSWORD"', ".github/workflows/ci.yml", False),
        ('manager) OTHER="$OTHER"; {key}="${{INPUT_PASSWORD}}" ;;', ".github/workflows/ci.yml", False),
        ('local {key}="literal-value"', ".github/workflows/ci.yml", True),
        ("local {key}='$INPUT_PASSWORD'", ".github/workflows/ci.yml", True),
        ('local {key}="${{INPUT_PASSWORD:-literal}}"', ".github/workflows/ci.yml", True),
        ("echo '" + '{key}="$INPUT_PASSWORD"' + "'", ".github/workflows/ci.yml", True),
        ('local {key}="$INPUT_PASSWORD"', "settings.py", True),
    ],
)
def test_workflow_shell_references_are_distinguished_from_literals(statement, path, blocked):
    key = "TEST_" + "PASSWORD"
    content = "      - run: |\n          " + statement.format(key=key) + "\n"
    result = AuditAgent().audit_submission(content, path)
    assert (not result.passed) is blocked


def test_workflow_reference_outside_run_block_remains_blocked():
    key = "TEST_" + "PASSWORD"
    content = "      - run: |\n          echo ok\n        env:\n          " + key + ': "$INPUT_PASSWORD"\n'
    assert not AuditAgent().audit_submission(content, ".github/workflows/ci.yml").passed


def test_approval_is_bound_to_exact_staged_content(tmp_path, monkeypatch):
    approval = tmp_path / "review.sha256"
    staged = {"diff": b"first", "content": b"import psycopg2"}

    def fake_git(*args):
        if args[:2] == ("diff", "--cached"):
            if "--diff-filter=D" in args:
                return b""
            return staged["diff"] if "--binary" in args else b"client.py\0"
        if args[:2] == ("rev-parse", "--git-path"):
            return str(approval).encode()
        if args[0] == "show":
            return staged["content"]
        raise AssertionError(args)

    monkeypatch.setattr(gate, "git", fake_git)
    monkeypatch.setattr(sys, "argv", ["audit"])
    assert gate.main() == 1
    monkeypatch.setattr(sys, "argv", ["audit", "--approve-reviewed"])
    assert gate.main() == 0
    monkeypatch.setattr(sys, "argv", ["audit"])
    assert gate.main() == 0
    staged["diff"] = b"changed"
    assert gate.main() == 1


def test_approval_cannot_override_credentials(tmp_path, monkeypatch):
    def fake_git(*args):
        if args[:2] == ("diff", "--cached"):
            if "--diff-filter=D" in args:
                return b""
            return b"diff" if "--binary" in args else b"settings.py\0"
        if args[:2] == ("rev-parse", "--git-path"):
            return str(tmp_path / "review.sha256").encode()
        if args[0] == "show":
            return ("pass" + 'word = "synthetic-test-value"').encode()
        raise AssertionError(args)

    monkeypatch.setattr(gate, "git", fake_git)
    monkeypatch.setattr(sys, "argv", ["audit", "--approve-reviewed"])
    assert gate.main() == 2
    assert not (tmp_path / "review.sha256").exists()
