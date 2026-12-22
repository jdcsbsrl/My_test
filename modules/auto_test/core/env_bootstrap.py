"""Load ``.env`` from the repository root and validate variables for targeted flows."""

from __future__ import annotations

import os
from pathlib import Path

from modules.auto_test.account_manager import load_local


def repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def load_dotenv_from_repo_root(*, override: bool = False, required: bool = True) -> Path | None:
    """Load ``<repo>/.env`` into ``os.environ``.

    If ``required`` is False and the file is missing, returns ``None`` (OS env / CI vars still apply).
    """
    path = repo_root() / ".env"
    if not path.is_file():
        if required:
            raise FileNotFoundError(
                f"未找到项目根目录下的 `.env` 文件：{path}\n"
                "请复制 `.env.example` 为 `.env`，按目标环境填写对应角色的账号密码；"
                "或在 CI/本机环境中直接导出同名变量。"
            )
        return None
    load_local(path, override=override)
    return path


def require_plaintext_login_credentials() -> None:
    from modules.auto_test.account_manager import resolve

    env = os.getenv("TEST_ENV", "test")
    if not resolve(env):
        raise RuntimeError(f"请配置目标角色凭据（{env.upper()}_USERNAME / {env.upper()}_PASSWORD 或对应角色变量）")
