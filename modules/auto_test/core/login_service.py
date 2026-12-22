import time
from weakref import WeakSet
from typing import Any, NamedTuple

import requests

from modules.auto_test.account_manager import scope, execution_context
from modules.auto_test.core.secret_provider import runtime_environment
from modules.auto_test.core.config_manager import get_config
from modules.auto_test.core.api_client import APIClient
from modules.auto_test.core.logger import get_logger
from modules.auto_test.facades.auth_facade import AuthFacade

logger = get_logger()


class SessionIdentity(NamedTuple):
    environment: str
    role: str
    implicit: bool


class LoginService:
    @property
    def identity(self) -> SessionIdentity:
        return SessionIdentity(*self._identity)

    _live = WeakSet()

    def __init__(self, env=None, *, role=None):
        self._token = None
        self._token_obtain_time = None
        self._token_expires_in = 7200
        self._last_login_response = None
        self._bind(scope(env or runtime_environment(), role))
        self._live.add(self)

    def _bind(self, identity):
        config = get_config(identity[0])
        client = APIClient(config.api_base_url, config=config)
        client._test_erp_environment_config = config
        try:
            bound = None if identity[2] else identity[1]
            with execution_context(config, identity[0], bound, "api"):
                auth = AuthFacade(client, role=bound)
        except Exception:
            client.close()
            raise
        previous = getattr(self, "_client", None)
        if previous is not None:
            previous.close()
        self._client = client
        self._auth = auth
        self._identity = identity

    def _ensure_scope(self, env=None):
        previous, role, implicit = self._identity
        if not env or env.strip().lower() == previous:
            return
        target = scope(env, None if implicit else role, values={})
        if self._identity != target:
            self.clear_token()
            self._bind(target)

    def login(self, force: bool = False, env: str | None = None) -> dict[str, Any]:
        self._ensure_scope(env)
        if not force and self._token is not None and self._is_token_valid():
            logger.info("Token still valid, returning cached token")
            return self._build_response()

        self.clear_token()
        logger.info("Attempting login to obtain token...")
        try:
            env_name, role, implicit = self._identity
            with execution_context(
                self._client._test_erp_environment_config, env_name, None if implicit else role, "api"
            ):
                self._auth.apply_default_api_headers(env=env_name)
                response = self._auth.login()
            logger.info("Login response status: %s", response.status_code)
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict):
                raise ValueError("登录响应格式无效")
            self._last_login_response = data

            if data.get("code") == 200:
                d = data.get("data") or {}
                self._token = d.get("token") or d.get("access_token")
                if not self._token:
                    return self._build_response(success=False, error="登录响应缺少令牌")
                self._token_obtain_time = time.time()
                logger.info("Login successful, token obtained")
                return self._build_response(success=True)
            error_msg = data.get("msg", "Unknown error")
            logger.error("Login failed")
            return self._build_response(success=False, error=error_msg)

        except requests.RequestException as e:
            logger.error("Login request failed: %s", type(e).__name__)
            return self._build_response(success=False, error=str(e))

    def _is_token_valid(self) -> bool:
        if self._token is None or self._token_obtain_time is None:
            return False
        elapsed = time.time() - self._token_obtain_time
        return elapsed < self._token_expires_in

    def _build_response(self, success: bool = True, error: str | None = None) -> dict[str, Any]:
        return {
            "success": success,
            "token": self._token if success else None,
            "error": error,
            "token_obtain_time": self._token_obtain_time,
            "is_token_valid": self._is_token_valid(),
        }

    def get_token(self, force_refresh: bool = False) -> str | None:
        result = self.login(force=force_refresh)
        if result["success"]:
            return str(result["token"])
        return None

    def get_login_response(self) -> dict[str, Any] | None:
        self._ensure_scope()
        return self._last_login_response

    def is_logged_in(self) -> bool:
        self._ensure_scope()
        return self._token is not None and self._is_token_valid()

    def clear_token(self) -> None:
        self._token = None
        self._token_obtain_time = None
        self._last_login_response = None
        self._client.clear_auth()
        self._client.session.cookies.clear()
        logger.info("Token cleared")

    def get_token_info(self) -> dict[str, Any]:
        self._ensure_scope()
        return {
            "has_token": self._token is not None,
            "token_valid": self._is_token_valid(),
            "token_obtain_time": self._token_obtain_time,
            "elapsed_seconds": time.time() - self._token_obtain_time if self._token_obtain_time else None,
        }

    def close(self):
        self.clear_token()
        self._client.close()
        self._live.discard(self)

    @classmethod
    def reset(cls) -> None:
        for service in list(cls._live):
            service.close()


def get_login_service(env=None, *, role=None) -> LoginService:
    """Return an independent service. Retain it to reuse its authenticated session."""
    return LoginService(env, role=role)
