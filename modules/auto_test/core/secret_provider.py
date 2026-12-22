"""Centralized, environment-scoped access to test secrets.

Secrets are read from the process environment (with the repository-local
dotenv file loaded by the configuration layer).  This module deliberately
does not log or persist secret values.
"""

from __future__ import annotations

import os
from collections.abc import Iterable


def runtime_environment(default: str = "test") -> str:
    """Return the normalized non-production runtime environment."""

    from modules.auto_test.account_manager import current_context

    if ctx := current_context.get():
        return ctx.environment
    value = os.getenv("TEST_ENV", default).strip().lower()
    return value or default


def get_secret(
    name: str,
    *,
    environment: str | None = None,
    fallbacks: Iterable[str] = (),
) -> str | None:
    """Read a secret using environment-scoped names before fallbacks.

    ERP accounts and authentication material never use unscoped fallbacks.
    """

    env = (environment or runtime_environment()).strip().upper()
    from modules.auto_test.account_manager import ALIASES, credential, scoped_value, api_setting

    if name in ("USERNAME", "PASSWORD"):
        return credential(env, name)
    if name in ("ENCRYPTED_LOGIN_PASSWORD", "TOKEN"):
        return scoped_value(env, name)
    if name in ("CLIENTID", "ENCRYPT_KEY"):
        return api_setting(env, name)
    for suffix in ("_USERNAME", "_PASSWORD"):
        if name.endswith(suffix) and name[: -len(suffix)].lower() in ALIASES:
            return credential(env, suffix[1:], name[: -len(suffix)])
    candidates: list[str] = []
    if env:
        candidates.append(f"{env}_{name}")
    candidates.append(name)
    candidates.extend(fallbacks)

    seen: set[str] = set()
    for candidate in candidates:
        key = candidate.strip()
        if not key or key in seen:
            continue
        seen.add(key)
        value = os.getenv(key)
        if value is not None and value.strip():
            return value.strip()
    return None
