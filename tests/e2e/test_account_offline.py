"""Verify identity capture using a fully intercepted browser session."""

from types import SimpleNamespace
import pytest
from playwright.sync_api import sync_playwright
from modules.auto_test.pages.login_page import LoginPage


@pytest.mark.parametrize("identity", ["expected", "wrong"])
def test_immediate_login_response(monkeypatch, identity):
    monkeypatch.setenv("ERP_ACCOUNT_ROLE", "leader")
    monkeypatch.setenv("TEST_LEADER_USERNAME", "expected")
    monkeypatch.setenv("TEST_LEADER_PASSWORD", "demo")
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            context = browser.new_context(service_workers="block", offline=True)
            page = context.new_page()

            def mock(route):
                if route.request.url.endswith("/auth/login"):
                    route.fulfill(json={"code": 200, "data": {"userName": identity}})
                elif route.request.url == "https://offline.invalid/":
                    route.fulfill(content_type="text/html", body="<html></html>")
                else:
                    route.abort()

            context.route("**/*", mock)
            page.goto("https://offline.invalid/")
            login = object.__new__(LoginPage)
            login.config = SimpleNamespace(api_base_url="https://offline.invalid")
            login.page = page
            login._login_without_recording_credentials = lambda *args: page.evaluate(
                "async()=> (await fetch('/auth/login')).ok"
            )
            if identity == "expected":
                assert login.login("expected", "demo")
            else:
                with pytest.raises(RuntimeError, match="不符"):
                    login.login("expected", "demo")
        finally:
            browser.close()


def test_isolated_role_sessions(monkeypatch):
    monkeypatch.setenv("ERP_ACCOUNT_ROLE", "member")
    config = SimpleNamespace(env="test", base_url="https://offline.invalid", api_base_url="https://offline.invalid")
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            pages = {}
            for role in ("member", "leader", "admin"):
                username = "sample-" + role
                monkeypatch.setenv("TEST_" + role.upper() + "_USERNAME", username)
                monkeypatch.setenv("TEST_" + role.upper() + "_PASSWORD", "demo")
                context = browser.new_context(offline=True, service_workers="block")
                page = context.new_page()
                page.set_default_timeout(3000)
                pages[role] = page

                def mock(route):
                    if route.request.url.endswith("/auth/login"):
                        route.fulfill(json={"code": 200, "data": {"userName": username}})
                    else:
                        route.fulfill(content_type="text/html", body="<html></html>")

                context.route("**/*", mock)
                page.goto(config.base_url)
                login = LoginPage(page, config=config, role=role)
                login._login_without_recording_credentials = lambda *args: page.evaluate(
                    "async()=> (await fetch('/auth/login')).ok"
                )
                assert login.login(username, "demo")
            monkeypatch.setattr(
                LoginPage,
                "_login_without_recording_credentials",
                lambda *args: pytest.fail("unexpected cross-role login"),
            )
            with pytest.raises(RuntimeError, match="上下文"):
                LoginPage(pages["member"], config=config, role="admin").login("sample-admin", "demo")
            with pytest.raises(RuntimeError, match="角色"):
                LoginPage(pages["member"], config=config).login("sample-admin", "demo")
        finally:
            browser.close()
