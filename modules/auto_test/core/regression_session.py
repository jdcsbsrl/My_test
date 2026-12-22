"""Environment-scoped authentication for a single CLI regression run."""

from contextlib import contextmanager
from urllib.parse import urlsplit

from modules.auto_test.account_manager import (
    require_identity,
    resolve,
    scope,
    scoped_value,
    api_setting,
    encrypted_payload,
)
from .api_client import APIClient
from .config_manager import get_environment
from .execution_auth import check_authorization
from .secret_provider import get_secret


def _browser_authentication(config, role=None) -> dict:
    from modules.auto_test.drivers.browser_driver import BrowserDriver
    from modules.auto_test.pages.login_page import LoginPage

    if role:
        account = resolve(config.env, role)
        if not account:
            raise RuntimeError("目标角色未配置完整账号")
        username, password = account.username, account.password
    else:
        username = get_secret("USERNAME", environment=config.env)
        password = get_secret("PASSWORD", environment=config.env)
    if not username or not password:
        raise RuntimeError("Environment login credentials are missing")
    driver = BrowserDriver(config=config)
    captured = {}
    origin = urlsplit(config.api_base_url)

    def capture(response):
        target = urlsplit(response.url)
        if (target.scheme, target.netloc) != (origin.scheme, origin.netloc):
            return
        if not target.path.endswith("/auth/login") or response.status != 200:
            return
        try:
            body = response.json()
            data = body.get("data") or {}
            token = data.get("token") or data.get("access_token")
            clientid = response.request.all_headers().get("clientid")
            if body.get("code") == 200 and token and clientid:
                captured.update(token=token, clientid=clientid)
        except (ValueError, AttributeError):
            return

    try:
        browser = driver.start_browser(browser="chromium", headless=True, slow_mo=0)
        # No tracing, storage-state files, or credential screenshots for this session.
        context = browser.new_context()
        page = context.new_page()
        page.on("response", capture)
        if (
            not LoginPage(page, config=config, **({"role": role} if role else {})).login(username, password)
            or not captured
        ):
            raise RuntimeError("Browser authentication did not return a usable session")
        captured["cookies"] = context.cookies(config.api_base_url)
        return captured
    finally:
        driver.shutdown_browser()


@contextmanager
def regression_session(env_name: str, *, force_login: bool = False, role=None):
    """Keep browser-derived credentials in memory and close HTTP resources on failure."""
    if env_name not in {"test", "uat"}:
        raise ValueError("Only test/uat are allowed")
    check_authorization()
    config = get_environment(env_name)
    _, name, implicit = scope(env_name, role)
    role = None if implicit else name
    token = scoped_value(env_name, "TOKEN", role)
    clientid = scoped_value(env_name, "CLIENTID", role)
    credentials = {"token": token, "clientid": clientid, "cookies": []}
    direct = False
    if force_login or not token or not clientid:
        direct = bool(
            not force_login
            and api_setting(env_name, "CLIENTID")
            and api_setting(env_name, "ENCRYPT_KEY")
            and encrypted_payload(env_name, role)
        )
        if not direct:
            credentials = _browser_authentication(config, role=role) if role else _browser_authentication(config)
    client = APIClient(config.api_base_url, config=config)
    try:
        client._test_erp_environment_config = config
        client._erp_session_role = role
        if hasattr(client, "set_body_logging"):
            client.set_body_logging(False)
        if direct:
            from modules.auto_test.facades.auth_facade import AuthFacade

            auth = AuthFacade(client, role=role)
            credentials.update(token=auth.get_token(), clientid=api_setting(env_name, "CLIENTID"))
        client.set_auth_token(credentials["token"])
        client.set_header("clientid", credentials["clientid"])
        for cookie in credentials["cookies"]:
            client.session.cookies.set(
                cookie["name"], cookie["value"], domain=cookie["domain"], path=cookie.get("path", "/")
            )
        if role and not direct:
            account = resolve(env_name, role)
            if not account:
                raise RuntimeError("缺少指定角色的身份核验账号")
            require_identity(
                lambda path: client.session.get(
                    config.api_base_url.rstrip("/") + path, timeout=10, allow_redirects=False
                ),
                account.username,
            )
        from modules.auto_test.account_manager import execution_context

        method = "api" if direct else "token" if token and clientid and not force_login else "browser"
        with execution_context(config, env_name, role, method):
            yield client
    finally:
        client.clear_auth()
        client.session.headers.pop("clientid", None)
        client.session.cookies.clear()
        delattr(client, "_test_erp_environment_config")
        delattr(client, "_erp_session_role")
        credentials.clear()
        client.close()
