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
    assert isinstance(config.PROJECT_DIR, Path)
    assert config.PROJECT_DIR.is_absolute()
    assert isinstance(config.DB_PATH, Path)
    assert config.ALLOWED_MODELS == {"flash_lite", "flash", "pro"}
    assert config.DEFAULT_MODEL in config.ALLOWED_MODELS

def test_project_dir_env_override(monkeypatch):
    import importlib
    test_custom = "/custom/agy/project"
    monkeypatch.setenv("PROJECT_DIR", test_custom)
    importlib.reload(config)
    try:
        assert config.PROJECT_DIR == Path(test_custom).resolve()
    finally:
        monkeypatch.delenv("PROJECT_DIR", raising=False)
        importlib.reload(config)

def test_project_dir_fallback_when_unset_or_empty(monkeypatch):
    import importlib
    import os
    import pytest

    # Determine expected fallback
    expected_root = Path("/srv/agy-workspaces") if Path("/srv/agy-workspaces").is_dir() else (config.USER_HOME_DIR / "agy-workspaces")
    expected_default = (expected_root / "default").resolve()

    # 1. Test when PROJECT_DIR is empty string
    monkeypatch.setenv("PROJECT_DIR", "")
    importlib.reload(config)
    try:
        assert config.PROJECT_DIR == expected_default
    finally:
        monkeypatch.delenv("PROJECT_DIR", raising=False)

    # 2. Test when PROJECT_DIR is whitespace only
    monkeypatch.setenv("PROJECT_DIR", "   ")
    importlib.reload(config)
    try:
        assert config.PROJECT_DIR == expected_default
    finally:
        monkeypatch.delenv("PROJECT_DIR", raising=False)
        importlib.reload(config)

def test_deprecated_shims():
    import pytest
    with pytest.deprecated_call():
        legacy_ws = config.DEFAULT_WORKSPACE_ROOT
        assert isinstance(legacy_ws, Path)

    with pytest.deprecated_call():
        legacy_no_proj = config.NO_PROJECT_ID
        assert legacy_no_proj == "outside-of-project"

    with pytest.raises(AttributeError):
        _ = config.NON_EXISTENT_ATTRIBUTE_NAME
