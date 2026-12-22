import json
import os
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from modules.auto_test import account_manager as accounts
from modules.auto_test.core.secret_manager import SecretManager
from modules.auto_test.core.secret_provider import get_secret
from tools.account_manager import check

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    for key in list(os.environ):
        if (
            key.startswith(("TEST_", "UAT_"))
            and key.endswith(("USERNAME", "PASSWORD", "TOKEN", "CLIENTID", "ENCRYPT_KEY"))
            or key in ("ERP_ACCOUNT_ROLE", "WEEKLY_REPORT_ROLE", "SALES_VOLUME_ROLE")
        ):
            monkeypatch.delenv(key)
    SecretManager.reset()
    yield
    SecretManager.reset()


def pair(p, user):
    return {p + "_USERNAME": user, p + "_PASSWORD": "sample-" + user}


@pytest.mark.parametrize("env", ["test", "uat"])
@pytest.mark.parametrize(
    ("role", "alias"), [("leader", "manager"), ("leader", "team_leader"), ("member", "sales"), ("admin", "admin")]
)
def test_aliases(env, role, alias):
    for source, target in ((role, alias), (alias, role)):
        account = accounts.resolve(env, target, values=pair(env.upper() + "_" + source.upper(), "synthetic"))
        assert account.role == role and account.username == "synthetic"
        assert "synthetic" not in repr(account)


def test_default_and_missing_roles():
    values = {**pair("TEST", "old"), **pair("TEST_ADMIN", "new"), **pair("UAT", "uat")}
    assert accounts.resolve("test", values=values).username == "new"
    assert accounts.resolve("uat", values=values).username == "uat"
    assert accounts.resolve("uat", "admin", values=values) is None
    assert accounts.resolve("test", "leader", values=values) is None
    with pytest.raises(ValueError):
        accounts.resolve("prod", values=values)
    with pytest.raises(ValueError):
        accounts.resolve("test", "unknown", values=values)


def test_reject_mixed_sources_and_conflicts():
    mixed = accounts.merged_config(pair("TEST_LEADER", "local"), {"TEST_LEADER_USERNAME": "ci"})
    with pytest.raises(ValueError, match="成对"):
        accounts.resolve("test", "manager", values=mixed)
    conflict = {**pair("TEST_SALES", "one"), **pair("TEST_MEMBER", "two")}
    with pytest.raises(ValueError, match="冲突"):
        accounts.resolve("test", "member", values=conflict)
    rows = check("test", ["sales"], conflict)
    assert rows[0]["状态"] == "异常"
    assert all(value not in json.dumps(rows) for key, value in conflict.items() if key.endswith("_PASSWORD"))


def test_account_scope_cache_and_payload(monkeypatch):
    for prefix in ("TEST_ADMIN", "TEST_LEADER", "UAT_LEADER", "TEST_MEMBER"):
        for key, value in pair(prefix, prefix).items():
            monkeypatch.setenv(key, value)
    monkeypatch.setenv("TEST_ENCRYPTED_LOGIN_PASSWORD", "legacy")
    monkeypatch.setenv("TEST_TOKEN", "old")
    monkeypatch.setenv("USERNAME", "system")
    monkeypatch.setenv("PASSWORD", "system")
    monkeypatch.setenv("TEST_CLIENTID", "client")
    manager = SecretManager()
    assert manager.get_credentials().username == "TEST_ADMIN"
    assert manager.get_credentials("manager").username == "TEST_LEADER"
    assert manager.get_credentials("leader", env="uat").username == "UAT_LEADER"
    monkeypatch.setenv("ERP_ACCOUNT_ROLE", "sales")
    assert get_secret("USERNAME") == "TEST_MEMBER"
    with pytest.raises(ValueError, match="ENCRYPTED_LOGIN_PASSWORD"):
        manager.get_api_login_password_payload()
    assert not get_secret("TOKEN")
    assert not get_secret("USERNAME", environment="uat")
    assert not get_secret("CLIENTID", environment="uat")
    monkeypatch.setenv("UAT_MEMBER_USERNAME", "incomplete")
    with pytest.raises(ValueError):
        get_secret("PASSWORD", environment="uat")
    monkeypatch.setenv("WEEKLY_REPORT_ROLE", "manager")
    with pytest.raises(ValueError, match="冲突"):
        get_secret("USERNAME")


def test_probe():
    def response(name):
        return SimpleNamespace(status_code=200, json=lambda: {"code": 200, "data": {"user": {"userName": name}}})

    accounts.require_identity(lambda _: response("expected"), "expected")
    with pytest.raises(RuntimeError, match="不一致"):
        accounts.require_identity(lambda _: response("other"), "expected")
    with pytest.raises(RuntimeError, match="无法核验"):
        accounts.require_identity(lambda _: response(""), "expected")


def test_role_session_does_not_use_default_token(monkeypatch):
    from modules.auto_test.core import regression_session as rs

    monkeypatch.setenv("TEST_TOKEN", "admin-token")
    monkeypatch.setenv("TEST_CLIENTID", "client")
    monkeypatch.setenv("ERP_ACCOUNT_ROLE", "manager")
    monkeypatch.setattr(rs, "check_authorization", lambda: None)
    monkeypatch.setattr(rs, "get_environment", lambda _: object())

    def browser(_, role=None):
        assert role == "leader"
        raise RuntimeError("browser requested")

    monkeypatch.setattr(rs, "_browser_authentication", browser)
    with pytest.raises(RuntimeError, match="browser requested"):
        with rs.regression_session("test"):
            pytest.fail("wrong account")


def test_verified_ui_rejects_other_identity(monkeypatch):
    from modules.auto_test.pages.login_page import LoginPage

    monkeypatch.setenv("ERP_ACCOUNT_ROLE", "manager")
    page = object.__new__(LoginPage)
    handlers = []
    monkeypatch.setenv("TEST_LEADER_USERNAME", "expected")
    monkeypatch.setenv("TEST_LEADER_PASSWORD", "sample")
    page.config = SimpleNamespace(env="test", api_base_url="https://example.invalid/api")
    page.page = SimpleNamespace(on=lambda _, cb: handlers.append(cb), remove_listener=lambda _, cb: handlers.remove(cb))

    def login(*args):
        handlers[0](
            SimpleNamespace(
                url="https://example.invalid/api/auth/login",
                status=200,
                json=lambda: {"data": {"userName": "other"}},
                request=SimpleNamespace(all_headers=lambda: {}),
            )
        )
        return True

    page._login_without_recording_credentials = login
    with pytest.raises(RuntimeError, match="不符"):
        page.login("expected", "sample")
    assert not handlers


def test_cached_login_is_discarded_on_scope_change(monkeypatch):
    from modules.auto_test.core.login_service import LoginService

    LoginService.reset()
    service = LoginService()
    service._token = "old"
    service._last_login_response = {"token": "old"}
    old = service._client
    monkeypatch.setenv("ERP_ACCOUNT_ROLE", "leader")
    assert service.get_login_response() == {"token": "old"}
    assert service._client is old and service._token == "old"
    assert LoginService().identity.role == "leader"
    old = service._client
    monkeypatch.setenv("UAT_WEB_BASE_URL", "http://127.0.0.1:18766")
    monkeypatch.setenv("UAT_WEB_API_BASE_URL", "http://127.0.0.1:18766")
    monkeypatch.setenv("UAT_ALLOWED_ORIGINS", "http://127.0.0.1:18766")
    service._ensure_scope("uat")
    assert service._token is None and service.identity.implicit
    assert service._client is not old and service._auth._config.env == "uat"
    from modules.auto_test.core.config_manager import ConfigManager

    assert ConfigManager._instance is service._client._driver._config is service._auth._config
    assert service._client.base_url == "http://127.0.0.1:18766"
    service._ensure_scope("test")
    assert service._client._driver._config.env == "test"
    LoginService.reset()


def test_check_cli_is_offline_and_redacted(tmp_path, monkeypatch, capsys):
    from tools import account_manager as cli
    import sys

    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["account_manager", "--check", "--env", "uat", "--role", "leader"])
    path = tmp_path / ".env"
    path.write_text(
        "UAT_LEADER_USERNAME=fake-person\nUAT_LEADER_PASSWORD=sample-private\nERP_PROD_USERNAME=excluded\n",
        encoding="utf8",
    )
    assert "ERP_PROD_USERNAME" not in cli.local_config(path)
    assert cli.main() == 1
    out = capsys.readouterr().out
    assert "fake-person" not in out and "sample-private" not in out
    assert json.loads(out)["身份核验"] == "离线未登录"
    monkeypatch.setenv("UAT_LEADER_PASSWORD", "partial")
    assert cli.main() == 2
    assert "partial" not in capsys.readouterr().out


def test_cli_role_restores_environment(monkeypatch):
    import sys
    from tools import run_regression

    selected = []

    def run(args, parser):
        selected.append((os.getenv("TEST_ENV"), os.getenv("ERP_ACCOUNT_ROLE")))
        return 0

    monkeypatch.setattr(run_regression, "_run", run)
    monkeypatch.setattr(sys, "argv", ["cli", "--env", "uat", "--role", "member"])
    assert run_regression.main() == 0
    assert selected == [("uat", "member")] and os.getenv("TEST_ENV") == "test" and not os.getenv("ERP_ACCOUNT_ROLE")


def test_api_identity_mismatch_stops_session(monkeypatch):
    from modules.auto_test.core import regression_session as rs
    import requests

    for key, value in pair("UAT_MEMBER", "configured").items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("ERP_ACCOUNT_ROLE", "sales")
    monkeypatch.setenv("UAT_MEMBER_TOKEN", "session")
    monkeypatch.setenv("UAT_MEMBER_CLIENTID", "client")
    monkeypatch.setattr(rs, "check_authorization", lambda: None)
    monkeypatch.setattr(rs, "get_environment", lambda _: SimpleNamespace(api_base_url="https://example.invalid/api"))
    session = requests.Session()
    session.get = lambda *a, **kw: SimpleNamespace(status_code=200, json=lambda: {"user": {"userName": "other"}})

    def noop(*args):
        return None

    client = SimpleNamespace(session=session, set_header=noop, set_auth_token=noop, clear_auth=noop, close=noop)
    monkeypatch.setattr(rs, "APIClient", lambda _, **kwargs: client)
    with pytest.raises(RuntimeError, match="不一致"):
        with rs.regression_session("uat"):
            pytest.fail("wrong identity")
    assert not hasattr(client, "_test_erp_environment_config")


def test_role_definitions_in_ci():
    import re
    import yaml

    workflow = (accounts.ROOT / ".github/workflows/ci-cd.yml").read_text(encoding="utf8")
    jobs = yaml.safe_load(workflow)["jobs"]
    assert any(job.get("env", {}).get("ERP_ACCOUNT_ROLE") == "leader" for job in jobs.values())
    for variable in ("role", "WEEKLY_REPORT_ROLE"):
        assert re.search(
            r'(?m)^\s*export\s+ERP_ACCOUNT_ROLE="?\$(?:' + variable + r"|\{" + variable + r'\})"?\s*$', workflow
        )
    assert "tests/e2e/test_account_offline.py" in workflow


@pytest.mark.parametrize("user,pwd", [("admin-example", "wrong"), ("", "demo"), ("admin-example", "")])
def test_negative_login_ci_contract(monkeypatch, user, pwd):
    from modules.auto_test.pages.login_page import LoginPage

    monkeypatch.setenv("ERP_ACCOUNT_ROLE", "admin")
    monkeypatch.setenv("TEST_ADMIN_USERNAME", "admin-example")
    monkeypatch.setenv("TEST_ADMIN_PASSWORD", "demo")
    page = object.__new__(LoginPage)
    page.config = SimpleNamespace(env="test", api_base_url="https://example.invalid")
    page.page = SimpleNamespace(on=lambda *a: None, remove_listener=lambda *a: None)
    attempts = []
    page._login_without_recording_credentials = lambda *a: attempts.append(a[:2]) or False
    assert page.login(user, pwd) is False
    assert attempts == [(user, pwd)]


def test_member_cannot_submit_admin(monkeypatch):
    from modules.auto_test.pages.login_page import LoginPage

    monkeypatch.setenv("ERP_ACCOUNT_ROLE", "member")
    monkeypatch.setenv("TEST_MEMBER_USERNAME", "member-example")
    monkeypatch.setenv("TEST_MEMBER_PASSWORD", "demo")
    page = object.__new__(LoginPage)
    page.config = SimpleNamespace(env="test", api_base_url="https://example.invalid")
    page.page = SimpleNamespace(on=lambda *a: None, remove_listener=lambda *a: None)
    page._login_without_recording_credentials = lambda *a: pytest.fail("must reject before submission")
    with pytest.raises(RuntimeError, match="角色"):
        page.login("admin-example", "demo")


def test_failed_init_is_retryable(monkeypatch):
    from modules.auto_test.core.login_service import LoginService

    LoginService.reset()
    with monkeypatch.context() as patch:

        def fail(*args):
            raise ValueError("invalid")

        patch.setattr(LoginService, "_bind", fail)
        with pytest.raises(ValueError):
            LoginService()
    assert not list(LoginService._live)
    LoginService.reset()
    assert LoginService()._client._driver._config.env == "test"
    LoginService.reset()


@pytest.mark.parametrize("default,target", [("test", "uat"), ("uat", "test")])
def test_regression_session_environment(monkeypatch, default, target):
    from modules.auto_test.core.config_manager import ConfigManager
    from modules.auto_test.core.regression_session import regression_session

    monkeypatch.setenv("TEST_ENV", default)
    for env, port in (("TEST", 18765), ("UAT", 18766)):
        for key in ("WEB_BASE_URL", "WEB_API_BASE_URL", "ALLOWED_ORIGINS"):
            monkeypatch.setenv(env + "_" + key, f"http://127.0.0.1:{port}")
        monkeypatch.setenv(env + "_TOKEN", "demo")
        monkeypatch.setenv(env + "_CLIENTID", "demo")
    with regression_session(target) as client:
        assert client._driver._config is ConfigManager._instance is client._test_erp_environment_config
        assert client._driver._config.env == target and client.base_url == os.getenv(
            target.upper() + "_WEB_API_BASE_URL"
        )
    assert os.getenv("TEST_ENV") == default


def test_cli_optional_roles_and_static_parameters(tmp_path, monkeypatch, capsys):
    from tools import account_manager as cli
    import sys

    monkeypatch.setattr(cli, "ROOT", tmp_path)
    for role in ("ADMIN", "LEADER", "MEMBER"):
        for key, value in pair("TEST_" + role, role).items():
            monkeypatch.setenv(key, value)
    args = ["cli", "--check", "--env", "test"]
    monkeypatch.setattr(sys, "argv", args)
    assert cli.main() == 1
    assert json.loads(capsys.readouterr().out)["API认证"][0]["缺少变量"] == ["TEST_CLIENTID", "TEST_ENCRYPT_KEY"]
    monkeypatch.setenv("TEST_CLIENTID", "demo")
    monkeypatch.setenv("TEST_ENCRYPT_KEY", "demo")
    for role in ("ADMIN", "LEADER", "MEMBER"):
        monkeypatch.setenv("TEST_" + role + "_ENCRYPTED_LOGIN_PASSWORD", "demo")
    assert cli.main() == 0
    capsys.readouterr()
    monkeypatch.setattr(sys, "argv", [*args, "--all-roles"])
    assert cli.main() == 1
    missing = {r["选择"] for r in json.loads(capsys.readouterr().out)["配置"] if r["状态"] == "未配置"}
    assert missing == {"assistant", "procurement"}


def test_ci_negative_methods_use_existing_assertions(monkeypatch):
    monkeypatch.setenv("ERP_ACCOUNT_ROLE", "admin")
    monkeypatch.setenv("TEST_ADMIN_USERNAME", "sample-admin")
    monkeypatch.setenv("TEST_ADMIN_PASSWORD", "sample-password")
    from modules.auto_test.tests import test_login_regression as regression

    monkeypatch.setattr(regression, "USERNAME", "sample-admin")
    monkeypatch.setattr(regression, "PASSWORD", "sample-password")
    monkeypatch.setattr(regression.LoginPage, "_login_without_recording_credentials", lambda *args: False)
    page = SimpleNamespace(on=lambda *a: None, remove_listener=lambda *a: None, context=SimpleNamespace())
    suite = regression.TestLoginRegression()
    suite.test_login_failure_wrong_password(page)
    suite.test_login_failure_empty_username(page)
    suite.test_login_failure_empty_password(page)


def test_held_service_stays_on_constructor_env(monkeypatch):
    from modules.auto_test.core.login_service import get_login_service
    import time

    for key in ("WEB_BASE_URL", "WEB_API_BASE_URL", "ALLOWED_ORIGINS"):
        monkeypatch.setenv("UAT_" + key, "http://127.0.0.1:18766")
    uat = get_login_service("uat")
    uat._token = "uat-only"
    uat._token_obtain_time = time.time()
    uat._last_login_response = {"code": 200}
    test = get_login_service("test")
    assert uat is not test
    assert uat.get_login_response() == {"code": 200}
    assert uat.get_token() == "uat-only" and uat.login()["success"]
    assert uat._client._driver._config.env == "uat"
    assert not test.is_logged_in()
    assert os.environ["TEST_ENV"] == "test"


def test_independent_roles(monkeypatch):
    from modules.auto_test.core.login_service import LoginService
    import time

    sessions = [LoginService("test", role=role) for role in ("admin", "manager", "sales")]
    for i, s in enumerate(sessions):
        s._token = str(i)
        s._token_obtain_time = time.time()
    sessions[1].clear_token()
    assert sessions[0].get_token() == "0" and sessions[2].get_token() == "2"
    assert not sessions[1].is_logged_in()
    assert [s._auth._role for s in sessions] == ["admin", "leader", "member"]


def test_three_api_roles_nested(monkeypatch):
    from modules.auto_test.core.regression_session import regression_session
    from modules.auto_test.core.api_client import APIClient
    from modules.auto_test.facades.auth_facade import AuthFacade
    import requests

    monkeypatch.setenv("ERP_ACCOUNT_ROLE", "admin")
    expected = {}
    for role in ("ADMIN", "LEADER", "MEMBER"):
        for key, val in pair("TEST_" + role, role).items():
            monkeypatch.setenv(key, val)
        monkeypatch.setenv("TEST_" + role + "_TOKEN", "token-" + role)
        monkeypatch.setenv("TEST_" + role + "_CLIENTID", "client-" + role)
        expected["Bearer token-" + role] = role

    def profile(session, *args, **kwargs):
        role = expected[session.headers["Authorization"]]
        assert session.headers["clientid"] == "client-" + role
        return SimpleNamespace(status_code=200, json=lambda: {"user": {"userName": role}})

    monkeypatch.setattr(requests.Session, "get", profile)
    with regression_session("test", role="admin") as admin:
        with regression_session("test", role="manager") as leader:
            with regression_session("test", role="sales") as member:
                assert isinstance(member, APIClient)
                assert AuthFacade(member)._role == "member"
                with pytest.raises(ValueError):
                    AuthFacade(member, role="admin")
            assert "Authorization" not in member.session.headers
            assert leader.session.headers["Authorization"] == "Bearer token-LEADER"
        assert admin.session.headers["Authorization"] == "Bearer token-ADMIN"


@pytest.mark.parametrize("fail", [True, False])
def test_direct_api_selection_no_failure_fallback(monkeypatch, fail):
    from modules.auto_test.core import regression_session as rs
    from modules.auto_test.core.api_client import APIClient

    for key, value in pair("TEST_MEMBER", "expected").items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("TEST_CLIENTID", "client")
    monkeypatch.setenv("TEST_ENCRYPT_KEY", "key")
    monkeypatch.setenv("TEST_MEMBER_ENCRYPTED_LOGIN_PASSWORD", "encoded")
    monkeypatch.setattr(rs, "_browser_authentication", lambda *a, **kw: pytest.fail("unexpected retry"))
    monkeypatch.setattr("modules.auto_test.facades.auth_facade.attach_request_info", lambda *a: None)

    def post(self, path, json, headers):
        assert json == {"password": "encoded"}
        return SimpleNamespace(
            json=lambda: {"code": 200, "data": {"token": "fake", "userName": "other" if fail else "expected"}}
        )

    monkeypatch.setattr(APIClient, "post", post)
    if fail:
        with pytest.raises(RuntimeError, match="身份"):
            with rs.regression_session("test", role="sales"):
                pytest.fail("unverified")
    else:
        with rs.regression_session("test", role="member") as client:
            assert client.session.headers["Authorization"] == "Bearer fake"


def test_external_env_file(monkeypatch, tmp_path, capsys):
    from tools import account_manager as cli
    import sys

    path = tmp_path / "other" / ".env"
    monkeypatch.setattr(sys, "argv", ["cli", "--check", "--env", "uat", "--role", "member", "--env-file", str(path)])
    assert cli.main() == 2
    assert not json.loads(capsys.readouterr().out)["配置来源"]["文件存在"]
    path.parent.mkdir()
    path.write_text(
        "UAT_MEMBER_USERNAME=demo-person\nUAT_MEMBER_PASSWORD=private-demo\nUAT_MEMBER_ENCRYPTED_LOGIN_PASSWORD=mock\nUAT_CLIENTID=test\nUAT_ENCRYPT_KEY=demo\n",
        encoding="utf8",
    )
    assert cli.main() == 0
    data = json.loads(capsys.readouterr().out)
    assert data["配置来源"]["路径"] == str(path) and data["配置"][0]["来源"] == "文件"
    monkeypatch.setenv("UAT_MEMBER_USERNAME", "other-person")
    monkeypatch.setenv("UAT_MEMBER_PASSWORD", "other-pass")
    assert cli.main() == 2
    output = capsys.readouterr().out
    assert "private-demo" not in output and "other-person" not in output and "other-pass" not in output
    assert json.loads(output)["配置"][0]["来源"] == "环境变量"


def test_role_browser_fallback_uses_its_own_session(monkeypatch):
    from modules.auto_test.core import regression_session as rs
    import requests

    monkeypatch.setenv("TEST_CLIENTID", "mock-id")
    monkeypatch.setenv("TEST_ENCRYPT_KEY", "mock-key")
    for key, value in pair("TEST_LEADER", "lead-demo").items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("ERP_ACCOUNT_ROLE", "member")
    calls = []

    def login(config, role=None):
        calls.append((config.env, role))
        return dict(token="leader-token", clientid="browser-client", cookies=[])

    monkeypatch.setattr(rs, "_browser_authentication", login)
    monkeypatch.setattr(
        requests.Session,
        "get",
        lambda *a, **kw: SimpleNamespace(status_code=200, json=lambda: {"user": {"userName": "lead-demo"}}),
    )
    with rs.regression_session("test", role="manager") as client:
        assert client.session.headers["clientid"] == "browser-client"
    assert calls == [("test", "leader")]
    assert "Authorization" not in client.session.headers and os.environ["ERP_ACCOUNT_ROLE"] == "member"


def test_nested_default_environment(monkeypatch):
    from modules.auto_test.account_manager import execution_context, scope
    from modules.auto_test.core.api_client import APIClient
    from modules.auto_test.core.config_manager import get_config
    from modules.auto_test.core.secret_provider import runtime_environment
    from modules.auto_test.facades.auth_facade import AuthFacade

    for suffix in ("WEB_BASE_URL", "WEB_API_BASE_URL", "ALLOWED_ORIGINS"):
        monkeypatch.setenv("UAT_" + suffix, "http://127.0.0.1:18766")
    test = get_config("test")
    uat = get_config("uat")
    assert get_config().env == "test"
    with execution_context(uat, "uat", "leader", "token"):
        assert runtime_environment() == "uat"
        with pytest.raises(RuntimeError):
            with execution_context(test, "test", "member", "browser"):
                assert get_config() is test and scope("test")[1] == "member"
                raise RuntimeError()
        assert get_config() is uat and scope("uat")[1] == "leader"
        client = APIClient()
        try:
            assert client._driver._config is uat
            assert AuthFacade(client)._config is uat
        finally:
            client.close()
    assert get_config().env == "test" and runtime_environment() == "test"


@pytest.mark.parametrize("prefix", ["TEST_MEMBER", "TEST_SALES"])
def test_split_source_diagnostic(monkeypatch, tmp_path, capsys, prefix):
    from tools import account_manager as cli
    import sys

    path = tmp_path / ".env"
    path.write_text("TEST_MEMBER_USERNAME=mock-name\n", encoding="utf8")
    monkeypatch.setenv(prefix + "_PASSWORD", "mock-pass")
    monkeypatch.setattr(sys, "argv", ["cli", "--check", "--env", "test", "--role", "member", "--env-file", str(path)])
    assert cli.main() == 2
    raw = capsys.readouterr().out
    assert "mock-name" not in raw and "mock-pass" not in raw
    assert set(json.loads(raw)["配置来源"]["运行时覆盖冲突"]) == {"TEST_MEMBER_USERNAME", prefix + "_PASSWORD"}


@pytest.mark.parametrize("env", ["test", "uat"])
@pytest.mark.parametrize("role", ["leader", "member", "admin"])
def test_nested_credential_chain(monkeypatch, env, role):
    from modules.auto_test.core.login_service import LoginService
    from modules.auto_test.core.config_manager import get_config

    for suffix in ("WEB_BASE_URL", "WEB_API_BASE_URL", "ALLOWED_ORIGINS"):
        monkeypatch.setenv("UAT_" + suffix, "http://127.0.0.1:18766")
    for name in ("admin", "leader", "member"):
        prefix = env.upper() + "_" + name.upper()
        for k, v in pair(prefix, env + name).items():
            monkeypatch.setenv(k, v)
        monkeypatch.setenv(prefix + "_TOKEN", "fake-" + name)
    monkeypatch.setenv("ERP_ACCOUNT_ROLE", "admin")
    cfg = get_config(env)
    manager = SecretManager()
    with accounts.execution_context(cfg, env, role, "token"):
        assert (
            accounts.resolve(env).username == get_secret("USERNAME") == manager.get_credentials().username == env + role
        )
        assert get_secret("TOKEN") == "fake-" + role
        assert accounts.resolve(env, "admin").username == env + "admin"
        assert accounts.resolve(env, values=pair(env.upper() + "_ADMIN", "offline"), role="admin").username == "offline"
        svc = LoginService()
        svc._last_login_response = {"code": 200}
        with pytest.raises(RuntimeError):
            with accounts.execution_context(cfg, env, "leader", "browser"):
                assert manager.get_credentials().username == env + "leader"
                raise RuntimeError()
        assert get_secret("USERNAME") == env + role
    try:
        assert svc.get_login_response() == {"code": 200}
        assert (
            svc.identity.environment == env
            and svc.identity.role == role
            and not svc.identity.implicit
            and svc._auth._role == role
        )
        assert manager.get_credentials(role, env=env).username == env + role
        assert manager.get_credentials(env=env).username == env + "admin"
    finally:
        svc.close()


@pytest.mark.parametrize("key", ["TOKEN", "ENCRYPTED_LOGIN_PASSWORD"])
def test_group_shadowed(key):
    local = pair("TEST_MEMBER", "file")
    process = {"TEST_MEMBER_" + key: "fake"}
    _, conflicts = accounts.credential_conflicts(["TEST_MEMBER"], local, process)
    assert conflicts == set(local) | set(process)
    assert accounts.resolve("test", "member", values=accounts.merged_config(local, process)) is None


def test_legacy_is_not_alias():
    local = pair("TEST", "legacy")
    process = pair("TEST_ADMIN", "preferred")
    assert not accounts.credential_conflicts(["TEST_ADMIN", "TEST"], local, process)[1]
    assert accounts.resolve("test", values=accounts.merged_config(local, process)).username == "preferred"


def test_api_missing_payload_safe(monkeypatch, capsys):
    from tools import auto_login

    for k, v in pair("TEST_MEMBER", "person-demo").items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("TEST_CLIENTID", "id-demo")
    monkeypatch.setenv("TEST_ENCRYPT_KEY", "key-demo")
    monkeypatch.setattr(auto_login, "get_login_service", lambda *a, **kw: pytest.fail("unexpected login"))
    result = auto_login.login_to_env("test", role="member")
    assert not result["success"] and "TEST_MEMBER_ENCRYPTED_LOGIN_PASSWORD" in result["error"]
    assert "demo" not in capsys.readouterr().out + str(result)


def test_cache_refuses_mismatched_account(monkeypatch):
    from modules.auto_test.core import secret_manager

    manager = SecretManager()
    monkeypatch.setattr(secret_manager, "resolve", lambda *a: SimpleNamespace(env="test", role="admin"))
    with pytest.raises(ValueError, match="缓存角色"):
        manager.get_credentials("member")
    assert ("test", "member", False) not in manager._secrets_cache


@pytest.mark.parametrize("env", ["test", "uat"])
@pytest.mark.parametrize("role,alias", [("member", "sales"), ("leader", "team_leader"), ("leader", "manager")])
@pytest.mark.parametrize("field", ["TOKEN", "ENCRYPTED_LOGIN_PASSWORD"])
@pytest.mark.parametrize("reverse", [False, True], ids=["canonical-account", "alias-account"])
@pytest.mark.parametrize("source", ["file", "process", "both"])
def test_alias_auth_selection(monkeypatch, env, role, alias, field, reverse, source):
    canonical = env.upper() + "_" + role.upper()
    alternate = env.upper() + "_" + alias.upper()
    selected, other = (alternate, canonical) if reverse else (canonical, alternate)
    login = pair(selected, "demo")
    extra = {other + "_" + field: "private-marker"}
    local, process = {"file": (extra, login), "process": (login, extra), "both": ({**login, **extra}, {})}[source]
    merged = accounts.merged_config(local, process)
    for k, v in merged.items():
        monkeypatch.setenv(k, v)
    assert accounts.resolve(env, alias).prefix == selected
    assert accounts.scoped_value(env, field, role) is None
    notes = []
    _, issues = accounts.credential_conflicts(accounts.prefixes(env, role), local, process, notes=notes)
    assert issues == set(extra)
    assert selected + "_" + field in str(notes) and other + "_" + field in str(notes)
    assert "private-marker" not in str(notes)
    monkeypatch.setenv(selected + "_" + field, "selected-marker")
    assert accounts.scoped_value(env, field, role) == "selected-marker"


@pytest.mark.parametrize("mode,code", [("ignored", 2), ("duplicate", 1), ("different", 2), ("valid", 0)])
def test_alias_cli_status(monkeypatch, tmp_path, capsys, mode, code):
    import sys
    from tools import account_manager as cli

    local = {**pair("TEST_MEMBER", "demo"), "TEST_CLIENTID": "cid", "TEST_ENCRYPT_KEY": "secret"}
    if mode == "valid":
        local["TEST_MEMBER_ENCRYPTED_LOGIN_PASSWORD"] = "fake"
    if mode != "ignored":
        local["TEST_MEMBER_TOKEN"] = "private-marker"
    if mode != "valid":
        monkeypatch.setenv("TEST_SALES_TOKEN", "other-marker" if mode == "different" else "private-marker")
    if mode == "duplicate":
        for key, value in pair("TEST_SALES", "demo").items():
            monkeypatch.setenv(key, value)
    path = tmp_path / ".env"
    path.write_text("\n".join(f"{k}={v}" for k, v in local.items()), encoding="utf8")
    monkeypatch.setattr(sys, "argv", ["cli", "--check", "--env", "test", "--role", "sales", "--env-file", str(path)])
    assert cli.main() == code
    raw = capsys.readouterr().out
    assert "marker" not in raw and "demo" not in raw
    row = json.loads(raw)["配置"][0]
    assert row["账号前缀"] == "TEST_MEMBER"
    if code == 2:
        assert "TEST_SALES_TOKEN" in str(row["提示"]) and row["状态"] == "异常"


@pytest.mark.parametrize("env", ["TEST", "UAT"])
@pytest.mark.parametrize("field", ["TOKEN", "ENCRYPTED_LOGIN_PASSWORD"])
@pytest.mark.parametrize("equal", [True, False])
def test_auth_only_diagnostics(env, field, equal):
    options = [env + "_MEMBER", env + "_SALES"]
    data = {p + "_" + field: ("private" if equal else p) for p in options}
    conflicts, notes = accounts.alias_diagnostics(options, data)
    assert bool(conflicts) != equal
    assert len(notes) == 1 and ("重复配置" if equal else "不一致") in notes[0]
    assert "private" not in notes[0]


@pytest.mark.parametrize("env", ["TEST", "UAT"])
def test_default_admin_and_legacy(env):
    values = pair(env, "old")
    assert accounts.resolve(env, values=values).prefix == env
    values.update(pair(env + "_ADMIN", "current"))
    assert accounts.resolve(env, values=values).username == "current"
    values.pop(env + "_ADMIN_PASSWORD")
    with pytest.raises(ValueError):
        accounts.resolve(env, values=values)


@pytest.mark.parametrize("mode,code", [("browser", 0), ("api", 1), ("full", 2)])
def test_cli_modes(mode, code, monkeypatch, tmp_path, capsys):
    from tools import account_manager as cli
    import sys

    path = tmp_path / ".env"
    path.write_text(
        "UAT_MEMBER_USERNAME=mock-user\nUAT_MEMBER_PASSWORD=mock-pass\nUAT_SALES_TOKEN=mock-token\n", encoding="utf8"
    )
    monkeypatch.setattr(
        sys, "argv", ["cli", "--check", "--mode", mode, "--env", "uat", "--role", "member", "--env-file", str(path)]
    )
    assert cli.main() == code
    raw = capsys.readouterr().out
    assert "mock-" not in raw
    result = json.loads(raw)
    assert "组员" in result["摘要"][0]
    assert bool(result["API认证"]) == (mode != "browser")
    if mode == "browser":
        # A process token takes ownership of the entire group and hides both file credentials.
        monkeypatch.setenv("UAT_MEMBER_TOKEN", "blocked")
        assert cli.main() == 2
    else:
        assert "UAT_MEMBER_ENCRYPTED_LOGIN_PASSWORD" in result["配置"][0]["直接API待补充"]


@pytest.mark.parametrize("key", accounts.ROLE_KEYS)
@pytest.mark.parametrize("source", ["file", "process"])
def test_runtime_cli_agreement(tmp_path, monkeypatch, capsys, key, source):
    from tools import account_manager as cli
    import sys

    path = tmp_path / ".env"
    data = pair("TEST_ADMIN", "private-admin")
    if source == "file":
        data[key] = "sales"
    else:
        monkeypatch.setenv(key, "sales")
    path.write_text("\n".join(f"{k}={v}" for k, v in data.items()), encoding="utf-8-sig")
    monkeypatch.setattr(
        sys, "argv", ["cli", "--env", "test", "--role", "default", "--mode", "browser", "--env-file", str(path)]
    )
    before = dict(os.environ)
    assert cli.main() == 1
    assert dict(os.environ) == before
    raw = capsys.readouterr().out
    assert all(v not in raw for k, v in data.items() if k.endswith(("_USERNAME", "_PASSWORD")))
    row = json.loads(raw)["配置"][0]
    with patch.dict(os.environ):
        accounts.load_local(path)
        assert accounts.scope("test")[1] == row["角色"] == "member"
        assert accounts.resolve("test") is None and row["账号前缀"] is None
        assert accounts.resolve("test", "admin").prefix == "TEST_ADMIN"


@pytest.mark.parametrize(
    "invalid",
    [
        "roles: {}",
        "roles: {admin: []}\ndefaults: {test: admin}",
        "roles: {admin: []}\ndefaults: {test: missing, uat: admin}",
        "roles: {admin: [], Admin: []}\ndefaults: {test: admin, uat: admin}",
        "roles: {admin: [], admin: []}\ndefaults: {test: admin, uat: admin}",
        "roles: {admin: sales}\ndefaults: {test: admin, uat: admin}",
        "roles: {admin: [Admin]}\ndefaults: {test: admin, uat: admin}",
        "roles: !!python/tuple [admin]",
        "roles: [",
    ],
)
def test_bad_policy_is_rejected(tmp_path, invalid):
    path = tmp_path / "accounts.yaml"
    path.write_text(invalid, encoding="utf8")
    with pytest.raises(accounts.PolicyError):
        accounts.read_policy(path)


def test_policy_normalization(tmp_path):
    p = tmp_path / "accounts.yaml"
    p.write_text(
        "roles: {Admin: [Boss]}\ndefaults: {test: ADMIN, uat: admin}\ndisplay_names: {Admin: 管理员}", encoding="utf8"
    )
    roles, aliases, defaults, labels = accounts.read_policy(p)
    assert roles == {"admin": ["boss"]} and aliases["boss"] == defaults["test"] == "admin"
    assert labels["admin"] == "管理员"


def test_multiline_and_private_secrets(tmp_path, monkeypatch, capsys):
    from tools import account_manager as cli
    import sys

    path = tmp_path / ".env"
    data = {
        **pair("UAT_ADMIN", "private-person"),
        "UAT_ADMIN_TOKEN": "private-token",
        "UAT_ADMIN_ENCRYPTED_LOGIN_PASSWORD": "private-payload",
        "TEST_UAT_CLIENTID": "private-client",
        "TEST_UAT_ENCRYPT_KEY": "private-key",
    }
    data["UAT_ADMIN_PASSWORD"] = "private-first\nprivate-second${LITERAL}"
    path.write_text("\n".join(f'{k}="{v}"' for k, v in data.items()), encoding="utf8")
    assert cli.local_config(path) == data
    assert accounts.encrypted_payload("uat", values=data) == data["UAT_ADMIN_ENCRYPTED_LOGIN_PASSWORD"]
    assert accounts.scoped_value("uat", "TOKEN", values=data) == data["UAT_ADMIN_TOKEN"]
    assert accounts.encrypted_payload("uat", values={**data, "UAT_ISENCRYPT": "false"}) is None
    monkeypatch.setattr(sys, "argv", ["cli", "--check", "--env", "uat", "--role", "admin", "--env-file", str(path)])
    assert cli.main() == 1
    out, err = capsys.readouterr()
    assert "private-" not in out + err and "TEST_UAT_CLIENTID" in out
    path.write_text('TEST_ADMIN_PASSWORD="private-invalid', encoding="utf8")
    assert cli.main() == 2
    out, err = capsys.readouterr()
    assert "private-" not in out + err and "第 1 行" in out


def test_conflicting_declarations_are_safe(tmp_path, monkeypatch, capsys):
    import sys
    from tools import account_manager as cli

    path = tmp_path / ".env"
    path.write_text("ERP_ACCOUNT_ROLE=leader\nSALES_VOLUME_ROLE=member", encoding="utf8")
    monkeypatch.setattr(sys, "argv", ["cli", "--env-file", str(path), "--role", "default"])
    assert cli.main() == 2
    assert "运行角色与专项测试角色冲突" in capsys.readouterr().out


@pytest.mark.parametrize("first", ["ok", "wrong", "error", "missing", "invalid", "unavailable"])
def test_profile_route_fallback(first):
    calls = []

    def get(path):
        calls.append(path)
        if len(calls) == 1:
            if first == "error":
                raise OSError()
            if first == "invalid":
                raise ValueError()
            if first == "unavailable":
                return SimpleNamespace(status_code=500)
            if first == "missing":
                return SimpleNamespace(status_code=200, json=lambda: {})
        name = "other" if first == "wrong" and len(calls) == 1 else "expected"
        return SimpleNamespace(status_code=200, json=lambda: {"data": {"userName": name}})

    if first == "wrong":
        with pytest.raises(RuntimeError, match="不一致"):
            accounts.require_identity(get, "expected")
    else:
        accounts.require_identity(get, " expected ")
    assert calls == ["/oms-admin/getInfo"] + ([] if first in ("wrong", "ok") else ["/oms-admin/system/user/getInfo"])


def test_conflict_causes_separate_from_credentials():
    names = ["TEST_MEMBER"]
    local = pair(names[0], "synthetic")
    process = {"TEST_MEMBER_TOKEN": "private-token"}
    causes = set()
    _, errors = accounts.credential_conflicts(names, local, process, mode="browser", causes=causes)
    assert errors == set(local) and causes == set(process)
    _, errors = accounts.credential_conflicts(names, local, {**local, "TEST_MEMBER_PASSWORD": "changed"})
    assert errors == {"TEST_MEMBER_PASSWORD"}


def test_legacy_payload_is_not_login_authorization():
    values = {"TEST_PASSWORD": "plain", "TEST_ENCRYPTED_LOGIN_PASSWORD": "legacy"}
    assert accounts.encrypted_payload("test", values=values) == "legacy"
    with pytest.raises(ValueError, match="未成对"):
        accounts.resolve("test", values=values)
    values["TEST_ADMIN_USERNAME"] = "partial"
    with pytest.raises(ValueError, match="未成对"):
        accounts.encrypted_payload("test", values=values)
