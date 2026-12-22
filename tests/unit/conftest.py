"""本地单元测试使用独立的空知识库，不依赖开发机上的注册表。"""

import pytest

from modules.trae_test.utils.path_utils import PathManager


@pytest.fixture(scope="session", autouse=True)
def isolated_knowledge_base(tmp_path_factory):
    root = tmp_path_factory.mktemp("unit_kb")
    metadata = root / "metadata"
    metadata.mkdir()
    (metadata / "file_registry.json").write_text('{"files": {}, "tags": {}}', encoding="utf8")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(PathManager, "_kb_base_dir", str(root))
        yield


@pytest.fixture(autouse=True)
def isolated_authentication(monkeypatch):
    import os
    from modules.auto_test.account_manager import current_context, current_config
    from modules.auto_test.core.login_service import LoginService
    from modules.auto_test.core.secret_manager import SecretManager
    from modules.auto_test.core.config_manager import ConfigManager

    for key in list(os.environ):
        if key in {"ERP_ACCOUNT_ROLE", "WEEKLY_REPORT_ROLE", "SALES_VOLUME_ROLE"} or (
            key.startswith(("TEST_", "UAT_"))
            and key.endswith(("USERNAME", "PASSWORD", "CLIENTID", "ENCRYPT_KEY", "TOKEN", "ISENCRYPT"))
        ):
            monkeypatch.delenv(key)
    monkeypatch.setenv("TEST_ENV", "test")
    config_token = current_config.set(None)
    ctx_token = current_context.set(None)

    def clean():
        LoginService.reset()
        SecretManager.reset()
        ConfigManager.reset()

    clean()
    try:
        yield
    finally:
        clean()
        current_config.reset(config_token)
        current_context.reset(ctx_token)
