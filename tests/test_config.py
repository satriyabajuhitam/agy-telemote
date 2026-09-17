from pathlib import Path
from src import config

def test_is_user_allowed_with_configured_users(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123456789, 987654321})
    assert config.is_user_allowed(123456789) is True
    assert config.is_user_allowed(987654321) is True
    assert config.is_user_allowed(999999999) is False

def test_is_user_allowed_empty_fails_closed(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", set())
    assert config.is_user_allowed(123456789) is False
    assert config.is_user_allowed(0) is False

def test_config_paths_resolved():
    assert isinstance(config.USER_HOME_DIR, Path)
    assert isinstance(config.DEFAULT_WORKSPACE_ROOT, Path)
    assert isinstance(config.DB_PATH, Path)
    assert config.ALLOWED_MODELS == {"flash_lite", "flash", "pro"}
    assert config.DEFAULT_MODEL in config.ALLOWED_MODELS
