from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from modules.auto_test.account_manager import resolve, scope, encrypted_payload
from modules.auto_test.core.secret_provider import get_secret, runtime_environment


def _origin_from_api_base(api_base_url: str) -> str:
    p = urlparse(api_base_url)
    return f"{p.scheme}://{p.netloc}"


@dataclass(repr=False)
class Credentials:
    username: str
    password: str


@dataclass(repr=False)
class AuthConfig:
    clientid: str
    encrypt_key: str
    isencrypt: str
    content_language: str
    origin: str
    user_agent: str


class SecretManager:
    _instance: "SecretManager | None" = None

    def __new__(cls) -> "SecretManager":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self) -> None:
        if self._initialized:
            return
        self._initialized = True
        self._secrets_cache: dict[object, Any] = {}

    def get_credentials(self, key: str = "default", *, env=None) -> Credentials:
        env, role, implicit = scope(env or runtime_environment(), key)
        cache_key = (env, role, implicit)
        if cache_key not in self._secrets_cache:
            account = resolve(env, key)
            if not account:
                raise ValueError(f"Credentials not found for {env}/{role}")
            if (account.env, account.role) != (env, role):
                raise ValueError("凭据身份与缓存角色不一致")
            self._secrets_cache[cache_key] = Credentials(account.username, account.password)
        return self._secrets_cache[cache_key]

    def get_auth_config(self, *, api_base_url: str | None = None, env: str | None = None, role=None) -> AuthConfig:
        from modules.auto_test.core.config_manager import get_config

        env, role, _ = scope(env or runtime_environment(), role)
        cfg_base = api_base_url or get_config(env).api_base_url
        cache_key = ("auth", cfg_base, env, role)
        if cache_key in self._secrets_cache:
            return self._secrets_cache[cache_key]
        clientid = get_secret("CLIENTID", environment=env)
        encrypt_key = get_secret("ENCRYPT_KEY", environment=env)
        import os

        def setting(key, default):
            return os.getenv(f"{env.upper()}_{key}") or os.getenv(f"TEST_{env.upper()}_{key}") or default

        isencrypt = setting("ISENCRYPT", "true")
        content_language = setting("CONTENT_LANGUAGE", "zh_CN")
        origin = setting("ORIGIN", _origin_from_api_base(cfg_base))
        user_agent = setting("USER_AGENT", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36")
        if not clientid or not encrypt_key:
            raise ValueError(f"Missing {env.upper()}_CLIENTID or {env.upper()}_ENCRYPT_KEY")

        auth_config = AuthConfig(
            clientid=clientid,
            encrypt_key=encrypt_key,
            isencrypt=isencrypt,
            content_language=content_language,
            origin=origin,
            user_agent=user_agent,
        )
        self._secrets_cache[cache_key] = auth_config
        return auth_config

    def get_api_login_password_payload(self, *, env=None, role=None) -> str:
        env = env or runtime_environment()
        payload = encrypted_payload(env, role)
        if payload:
            return payload
        raise ValueError("直接 API 登录需要启用加密并配置对应角色的 ENCRYPTED_LOGIN_PASSWORD")

    def get_proxy(self) -> str | None:
        if "proxy" in self._secrets_cache:
            return self._secrets_cache["proxy"]

        proxy = get_secret("PROXY")
        self._secrets_cache["proxy"] = proxy
        return proxy

    def get_api_key(self, key_name: str = "default") -> str | None:
        env_key = f"API_KEY_{key_name.upper()}"
        return get_secret(env_key, fallbacks=(env_key,))

    def clear_cache(self) -> None:
        self._secrets_cache.clear()

    @classmethod
    def reset(cls) -> None:
        if cls._instance is not None:
            cls._instance.clear_cache()
        cls._instance = None


def get_secret_manager() -> SecretManager:
    return SecretManager()
