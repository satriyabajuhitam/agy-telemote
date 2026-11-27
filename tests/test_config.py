from pathlib import Path
import pytest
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
    assert isinstance(config.WORKSPACE_ROOT, Path)
    assert config.WORKSPACE_ROOT.is_absolute()
    assert isinstance(config.PROJECT_DIR, Path)
    assert config.PROJECT_DIR.is_absolute()
    assert isinstance(config.DB_PATH, Path)
    expected_models = {
        "gemini-3.8-flash",
        "claude-sonnet-4-6",
        "claude-opus-4-6-thinking",
        "gpt-oss-120b-medium",
        "flash",
        "flash_lite",
        "pro",
    }
    assert expected_models.issubset(config.ALLOWED_MODELS)
    assert config.DEFAULT_MODEL in config.ALLOWED_MODELS
    assert config.ALLOWED_EFFORTS == {"low", "medium", "high"}
    assert config.DEFAULT_EFFORT in config.ALLOWED_EFFORTS


def test_default_effort_env_override_and_fallback(monkeypatch):
    import importlib

    monkeypatch.setenv("DEFAULT_EFFORT", "high")
    importlib.reload(config)
    try:
        assert config.DEFAULT_EFFORT == "high"
    finally:
        monkeypatch.delenv("DEFAULT_EFFORT", raising=False)
        importlib.reload(config)

    monkeypatch.setenv("DEFAULT_EFFORT", "invalid_effort")
    importlib.reload(config)
    try:
        assert config.DEFAULT_EFFORT == "medium"
    finally:
        monkeypatch.delenv("DEFAULT_EFFORT", raising=False)
        importlib.reload(config)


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

    # Determine expected fallback
    expected_root = (config.USER_HOME_DIR / "agy-workspaces").resolve()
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


def test_path_01_deterministic_home_defaults_without_implicit_srv_probing(monkeypatch):
    """Scenario [PATH-01]: Deterministic home defaults without implicit /srv probing."""
    import importlib

    expected_ws_root = (config.USER_HOME_DIR / "agy-workspaces").resolve()
    expected_project_dir = (config.USER_HOME_DIR / "agy-workspaces" / "default").resolve()

    # 1. Unset WORKSPACE_ROOT and PROJECT_DIR
    monkeypatch.delenv("WORKSPACE_ROOT", raising=False)
    monkeypatch.delenv("PROJECT_DIR", raising=False)
    importlib.reload(config)
    try:
        assert config.WORKSPACE_ROOT == expected_ws_root
        assert config.PROJECT_DIR == expected_project_dir
        if Path("/srv/agy-workspaces").is_dir() and config.USER_HOME_DIR != Path("/srv"):
            assert config.WORKSPACE_ROOT != Path("/srv/agy-workspaces").resolve()
            assert config.PROJECT_DIR != (Path("/srv/agy-workspaces") / "default").resolve()
    finally:
        monkeypatch.delenv("WORKSPACE_ROOT", raising=False)
        monkeypatch.delenv("PROJECT_DIR", raising=False)

    # 2. Empty WORKSPACE_ROOT and PROJECT_DIR
    monkeypatch.setenv("WORKSPACE_ROOT", "")
    monkeypatch.setenv("PROJECT_DIR", "")
    importlib.reload(config)
    try:
        assert config.WORKSPACE_ROOT == expected_ws_root
        assert config.PROJECT_DIR == expected_project_dir
    finally:
        monkeypatch.delenv("WORKSPACE_ROOT", raising=False)
        monkeypatch.delenv("PROJECT_DIR", raising=False)

    # 3. Whitespace-only WORKSPACE_ROOT and PROJECT_DIR
    monkeypatch.setenv("WORKSPACE_ROOT", "   ")
    monkeypatch.setenv("PROJECT_DIR", "\t  \n")
    importlib.reload(config)
    try:
        assert config.WORKSPACE_ROOT == expected_ws_root
        assert config.PROJECT_DIR == expected_project_dir
    finally:
        monkeypatch.delenv("WORKSPACE_ROOT", raising=False)
        monkeypatch.delenv("PROJECT_DIR", raising=False)
        importlib.reload(config)


def test_path_02_explicit_env_overrides_support_custom_srv_and_tilde_paths(monkeypatch):
    """Scenario [PATH-02]: Explicit environment overrides support custom /srv and tilde paths."""
    import importlib

    # 1. Custom /srv WORKSPACE_ROOT with unset PROJECT_DIR
    monkeypatch.setenv("WORKSPACE_ROOT", "/srv/agy-workspaces")
    monkeypatch.delenv("PROJECT_DIR", raising=False)
    importlib.reload(config)
    try:
        assert config.WORKSPACE_ROOT == Path("/srv/agy-workspaces").resolve()
        assert config.PROJECT_DIR == (Path("/srv/agy-workspaces") / "default").resolve()
    finally:
        monkeypatch.delenv("WORKSPACE_ROOT", raising=False)

    # 2. Custom tilde PROJECT_DIR with unset WORKSPACE_ROOT
    monkeypatch.delenv("WORKSPACE_ROOT", raising=False)
    monkeypatch.setenv("PROJECT_DIR", "~/custom-projects/alpha")
    importlib.reload(config)
    try:
        assert config.WORKSPACE_ROOT == (config.USER_HOME_DIR / "agy-workspaces").resolve()
        assert config.PROJECT_DIR == (config.USER_HOME_DIR / "custom-projects" / "alpha").resolve()
    finally:
        monkeypatch.delenv("PROJECT_DIR", raising=False)

    # 3. Custom tilde WORKSPACE_ROOT and custom subfolder PROJECT_DIR
    monkeypatch.setenv("WORKSPACE_ROOT", "~/custom-workspaces")
    monkeypatch.setenv("PROJECT_DIR", "~/custom-workspaces/beta")
    importlib.reload(config)
    try:
        assert config.WORKSPACE_ROOT == (config.USER_HOME_DIR / "custom-workspaces").resolve()
        assert config.PROJECT_DIR == (config.USER_HOME_DIR / "custom-workspaces" / "beta").resolve()
    finally:
        monkeypatch.delenv("WORKSPACE_ROOT", raising=False)
        monkeypatch.delenv("PROJECT_DIR", raising=False)
        importlib.reload(config)


def test_edge_path_02_project_dir_precedence_over_workspace_root(tmp_path, monkeypatch):
    """Scenario [EDGE-PATH-02]: Explicit PROJECT_DIR in active .env takes precedence over WORKSPACE_ROOT / 'default'."""
    import importlib

    custom_env = tmp_path / "custom.env"
    custom_env.write_text("PROJECT_DIR=~/custom-alpha\n")

    monkeypatch.setenv("WORKSPACE_ROOT", "/srv/agy-workspaces")
    monkeypatch.delenv("PROJECT_DIR", raising=False)
    monkeypatch.setenv("AGY_ENV_FILE", str(custom_env))

    importlib.reload(config)
    try:
        expected_proj = (config.USER_HOME_DIR / "custom-alpha").resolve()
        assert config.WORKSPACE_ROOT == Path("/srv/agy-workspaces").resolve()
        assert config.PROJECT_DIR == expected_proj
        assert config.PROJECT_DIR != (Path("/srv/agy-workspaces") / "default").resolve()
    finally:
        import os
        os.environ.pop("PROJECT_DIR", None)
        os.environ.pop("WORKSPACE_ROOT", None)
        os.environ.pop("AGY_ENV_FILE", None)
        importlib.reload(config)


def test_err_path_01_missing_env_and_whitespace_paths_fallback(tmp_path, monkeypatch):
    """Scenario [ERR-PATH-01]: Missing .env and whitespace paths fall back deterministically."""
    import importlib

    non_existent = tmp_path / "no_such_file.env"
    monkeypatch.setenv("AGY_ENV_FILE", str(non_existent))
    monkeypatch.setenv("WORKSPACE_ROOT", "   ")
    monkeypatch.setenv("PROJECT_DIR", "\t\n")

    expected_ws = (config.USER_HOME_DIR / "agy-workspaces").resolve()
    expected_proj = (config.USER_HOME_DIR / "agy-workspaces" / "default").resolve()

    importlib.reload(config)
    try:
        assert config.WORKSPACE_ROOT == expected_ws
        assert config.PROJECT_DIR == expected_proj
    finally:
        monkeypatch.delenv("AGY_ENV_FILE", raising=False)
        monkeypatch.delenv("WORKSPACE_ROOT", raising=False)
        monkeypatch.delenv("PROJECT_DIR", raising=False)
        importlib.reload(config)


def test_err_path_02_empty_or_unset_home(monkeypatch):
    """Scenario [ERR-PATH-02]: Empty or unset HOME falls back to Path.home() without crashing."""
    import importlib

    # 1. Empty HOME
    monkeypatch.setenv("HOME", "")
    monkeypatch.delenv("WORKSPACE_ROOT", raising=False)
    monkeypatch.delenv("PROJECT_DIR", raising=False)
    importlib.reload(config)
    try:
        assert config.USER_HOME_DIR == Path.home()
        assert config.WORKSPACE_ROOT == (config.USER_HOME_DIR / "agy-workspaces").resolve()
        assert config.PROJECT_DIR == (config.WORKSPACE_ROOT / "default").resolve()
    finally:
        monkeypatch.delenv("HOME", raising=False)
        importlib.reload(config)

    # 2. Unset HOME
    monkeypatch.delenv("HOME", raising=False)
    monkeypatch.delenv("WORKSPACE_ROOT", raising=False)
    monkeypatch.delenv("PROJECT_DIR", raising=False)
    importlib.reload(config)
    try:
        assert config.USER_HOME_DIR == Path.home()
        assert config.WORKSPACE_ROOT == (config.USER_HOME_DIR / "agy-workspaces").resolve()
        assert config.PROJECT_DIR == (config.WORKSPACE_ROOT / "default").resolve()
    finally:
        importlib.reload(config)


@pytest.mark.parametrize(
    ("env_var", "bad_val"),
    [
        ("WORKSPACE_ROOT", "~nonexistentuser/workspaces"),
        ("WORKSPACE_ROOT", "/tmp/bad\x00path"),
        ("PROJECT_DIR", "~nonexistentuser/workspaces"),
        ("PROJECT_DIR", "/tmp/bad\x00path"),
        ("WORKSPACE_ROOT", "~/bad\x00path"),
        ("PROJECT_DIR", "~/bad\x00path"),
    ],
)
def test_err_path_02_invalid_workspace_or_project_dir_logs_warning_and_falls_back(
    env_var, bad_val, monkeypatch, caplog
):
    """Scenario [ERR-PATH-02]: Invalid path overrides log warning on agy-telemote and fall back deterministically."""
    import importlib
    import logging
    import os

    monkeypatch.delenv("WORKSPACE_ROOT", raising=False)
    monkeypatch.delenv("PROJECT_DIR", raising=False)

    orig_getenv = os.getenv

    def fake_getenv(key: str, default: object = None) -> object:
        if key == env_var:
            return bad_val
        return orig_getenv(key, default)

    if "\x00" in bad_val:
        monkeypatch.setattr(os, "getenv", fake_getenv)
    else:
        monkeypatch.setenv(env_var, bad_val)

    expected_ws_root = (config.USER_HOME_DIR / "agy-workspaces").resolve()
    expected_project_dir = (expected_ws_root / "default").resolve()

    with caplog.at_level(logging.WARNING, logger="agy-telemote"):
        importlib.reload(config)
        try:
            assert config.WORKSPACE_ROOT == expected_ws_root
            assert config.PROJECT_DIR == expected_project_dir
            assert any(env_var in r.message for r in caplog.records)
        finally:
            monkeypatch.delenv(env_var, raising=False)
            importlib.reload(config)


def test_err_path_02_both_invalid_overrides_log_warnings_and_fall_back(monkeypatch, caplog):
    """Scenario [ERR-PATH-02]: Simultaneous invalid WORKSPACE_ROOT and PROJECT_DIR log warnings and fall back deterministically."""
    import importlib
    import logging
    import os

    monkeypatch.delenv("WORKSPACE_ROOT", raising=False)
    monkeypatch.delenv("PROJECT_DIR", raising=False)

    orig_getenv = os.getenv

    def fake_getenv(key: str, default: object = None) -> object:
        if key == "WORKSPACE_ROOT":
            return "/tmp/bad\x00workspace"
        if key == "PROJECT_DIR":
            return "~nonexistentuser/default"
        return orig_getenv(key, default)

    monkeypatch.setattr(os, "getenv", fake_getenv)

    expected_ws_root = (config.USER_HOME_DIR / "agy-workspaces").resolve()
    expected_project_dir = (expected_ws_root / "default").resolve()

    with caplog.at_level(logging.WARNING, logger="agy-telemote"):
        importlib.reload(config)
        try:
            assert config.WORKSPACE_ROOT == expected_ws_root
            assert config.PROJECT_DIR == expected_project_dir
            messages = [r.message for r in caplog.records]
            assert any("WORKSPACE_ROOT" in m for m in messages)
            assert any("PROJECT_DIR" in m for m in messages)
        finally:
            importlib.reload(config)


def test_err_path_02_invalid_home_with_null_byte_falls_back(monkeypatch):
    """Scenario [ERR-PATH-02]: Null byte in HOME falls back to Path.home() without crashing."""
    import importlib
    import os

    orig_getenv = os.getenv

    def fake_getenv(key: str, default: object = None) -> object:
        if key == "HOME":
            return "/tmp/bad\x00home"
        return orig_getenv(key, default)

    monkeypatch.setattr(os, "getenv", fake_getenv)
    monkeypatch.delenv("WORKSPACE_ROOT", raising=False)
    monkeypatch.delenv("PROJECT_DIR", raising=False)

    try:
        importlib.reload(config)
        assert config.USER_HOME_DIR == Path.home()
        assert config.WORKSPACE_ROOT == (config.USER_HOME_DIR / "agy-workspaces").resolve()
        assert config.PROJECT_DIR == (config.WORKSPACE_ROOT / "default").resolve()
    finally:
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


def test_resolve_env_file_explicit_cli_args(tmp_path):
    custom_env = tmp_path / "custom.env"
    custom_env.write_text("FOO=BAR\n")

    # Format 1: --env <path>
    resolved = config.resolve_env_file(cli_args=["--env", str(custom_env)])
    assert resolved == custom_env.resolve()

    # Format 2: --env=<path>
    resolved2 = config.resolve_env_file(cli_args=[f"--env={custom_env}"])
    assert resolved2 == custom_env.resolve()


def test_resolve_env_file_explicit_env_var(tmp_path, monkeypatch):
    custom_env = tmp_path / "from_env_var.env"
    custom_env.write_text("VAR=1\n")
    monkeypatch.setenv("AGY_ENV_FILE", str(custom_env))

    resolved = config.resolve_env_file(cli_args=[])
    assert resolved == custom_env.resolve()


def test_resolve_env_file_user_config_priority(tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    fake_base = tmp_path / "repo"

    user_env = fake_home / ".config" / "agy-telemote" / "coder.env"
    user_env.parent.mkdir(parents=True, exist_ok=True)
    user_env.write_text("SOURCE=user_config\n")

    repo_env = fake_base / "environments" / "coder.env"
    repo_env.parent.mkdir(parents=True, exist_ok=True)
    repo_env.write_text("SOURCE=repo_env\n")

    # Priority 2 (~/.config/agy-telemote/<agent>.env) over Priority 3 (environments/<agent>.env)
    resolved = config.resolve_env_file(
        agent="coder",
        cli_args=[],
        base_dir=fake_base,
        home_dir=fake_home,
    )
    assert resolved == user_env.resolve()


def test_resolve_env_file_environments_dir_fallback(tmp_path):
    fake_home = tmp_path / "home"
    fake_base = tmp_path / "repo"

    repo_env = fake_base / "environments" / "designer.env"
    repo_env.parent.mkdir(parents=True, exist_ok=True)
    repo_env.write_text("SOURCE=repo_env\n")

    resolved = config.resolve_env_file(
        agent="designer",
        cli_args=[],
        base_dir=fake_base,
        home_dir=fake_home,
    )
    assert resolved == repo_env.resolve()


def test_resolve_env_file_standalone_fallback(tmp_path):
    fake_home = tmp_path / "home"
    fake_base = tmp_path / "repo"

    root_env = fake_base / ".env"
    root_env.parent.mkdir(parents=True, exist_ok=True)
    root_env.write_text("SOURCE=root_dotenv\n")

    # Case 1: No AGY_AGENT set
    resolved_no_agent = config.resolve_env_file(
        agent=None,
        cli_args=[],
        base_dir=fake_base,
        home_dir=fake_home,
    )
    assert resolved_no_agent == root_env.resolve()

    # Case 2: AGY_AGENT set to nonexistent agent falls back to .env
    resolved_missing_agent = config.resolve_env_file(
        agent="nonexistent",
        cli_args=[],
        base_dir=fake_base,
        home_dir=fake_home,
    )
    assert resolved_missing_agent == root_env.resolve()


def test_agent_env_file_reload_integration(tmp_path, monkeypatch):
    import importlib
    import os

    orig_home = os.getenv("HOME")
    agent_name = "testbot"
    user_env_file = tmp_path / ".config" / "agy-telemote" / f"{agent_name}.env"
    user_env_file.parent.mkdir(parents=True, exist_ok=True)
    user_env_file.write_text("TELEGRAM_BOT_TOKEN=token_from_testbot_env\nDEFAULT_MODEL=pro\n")

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("AGY_AGENT", agent_name)
    # Ensure explicit env var or cli arg does not override
    monkeypatch.delenv("AGY_ENV_FILE", raising=False)
    # Delenv token so dotenv can set it
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("DEFAULT_MODEL", raising=False)

    try:
        importlib.reload(config)
        assert config.AGY_AGENT == agent_name
        assert config.ENV_FILE == user_env_file.resolve()
        assert config.TELEGRAM_BOT_TOKEN == "token_from_testbot_env"
        assert config.DEFAULT_MODEL == "pro"
    finally:
        monkeypatch.delenv("AGY_AGENT", raising=False)
        monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
        monkeypatch.delenv("DEFAULT_MODEL", raising=False)
        if orig_home is not None:
            monkeypatch.setenv("HOME", orig_home)
        else:
            monkeypatch.delenv("HOME", raising=False)
        importlib.reload(config)


def test_enable_voice_variations(monkeypatch):
    import importlib

    try:
        for truthy in ("true", "True", "1", "yes", "YES"):
            monkeypatch.setenv("ENABLE_VOICE", truthy)
            importlib.reload(config)
            assert config.ENABLE_VOICE is True

        for falsy in ("false", "0", "no", "disabled", "random"):
            monkeypatch.setenv("ENABLE_VOICE", falsy)
            importlib.reload(config)
            assert config.ENABLE_VOICE is False
    finally:
        monkeypatch.delenv("ENABLE_VOICE", raising=False)
        importlib.reload(config)


def test_systemd_template_service_syntax(tmp_path):
    import shutil
    import subprocess
    import sys

    service_file = config.BASE_DIR / "systemd" / "agy-telemote@.service"
    assert service_file.is_file(), "systemd/agy-telemote@.service must exist"

    content = service_file.read_text()
    assert "[Unit]" in content
    assert "Description=Antigravity Telemote Gateway - Agent: %I" in content
    assert "[Service]" in content
    assert "Environment=AGY_AGENT=%I" in content
    env_repo = "EnvironmentFile=-@REPO_DIR@/environments/%I.env"
    env_user = "EnvironmentFile=-%h/.config/agy-telemote/%I.env"
    assert env_repo in content
    assert env_user in content
    # In systemd, later directives override earlier ones, so %h/.config/ must come after @REPO_DIR@/environments/
    assert content.index(env_repo) < content.index(env_user)
    assert "@REPO_DIR@" in content
    assert "@PYTHON_BIN@" in content
    assert "ExecStart=@PYTHON_BIN@ -m src.bot" in content
    assert "%h/agy-telemote" not in content
    assert "[Install]" in content

    if shutil.which("systemd-analyze"):
        # Verify syntax against systemd-analyze on rendered unit
        rendered_unit = tmp_path / "test-verify-service.service"
        rendered_content = content.replace("@REPO_DIR@", str(config.BASE_DIR.resolve())).replace(
            "@PYTHON_BIN@", sys.executable
        )
        rendered_unit.write_text(rendered_content)

        res = subprocess.run(
            ["systemd-analyze", "verify", str(rendered_unit)],
            capture_output=True,
            text=True,
        )
        assert res.returncode == 0, f"systemd-analyze verify failed: {res.stderr}"


def test_environments_gitignore_rules():
    import shutil
    import subprocess
    import pytest

    if not shutil.which("git") or not (config.BASE_DIR / ".git").is_dir():
        pytest.skip("Git or .git folder not available in current environment")

    env_dir = config.BASE_DIR / "environments"
    gitignore_file = env_dir / ".gitignore"
    assert gitignore_file.is_file(), "environments/.gitignore must exist"

    # Test git check-ignore for arbitrary .env file
    res = subprocess.run(
        ["git", "check-ignore", "environments/agent_alpha.env"],
        cwd=config.BASE_DIR,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0
    assert "environments/agent_alpha.env" in res.stdout

    # Test git check-ignore does NOT ignore example.env or .gitkeep
    res_example = subprocess.run(
        ["git", "check-ignore", "environments/example.env"],
        cwd=config.BASE_DIR,
        capture_output=True,
        text=True,
    )
    assert res_example.returncode != 0

    res_gitkeep = subprocess.run(
        ["git", "check-ignore", "environments/.gitkeep"],
        cwd=config.BASE_DIR,
        capture_output=True,
        text=True,
    )
    assert res_gitkeep.returncode != 0


def test_install_script_includes_template_service():
    install_file = config.BASE_DIR / "install.sh"
    assert install_file.is_file()
    content = install_file.read_text()
    assert "systemd/agy-telemote@.service" in content
    assert 'sed -e "s|@REPO_DIR@|${REPO_DIR}|g" -e "s|@PYTHON_BIN@|${PYTHON_BIN}|g"' in content
    assert "~/.config/systemd/user/agy-telemote@.service" in content
    assert "cat > systemd/agy-telemote@.service" not in content


def test_install_script_rendering_output(tmp_path):
    import subprocess

    repo_dir = "/srv/custom/repo"
    python_bin = "/srv/custom/repo/.venv/bin/python"
    dest_file = tmp_path / "agy-telemote@.service"

    cmd = (
        f'sed -e "s|@REPO_DIR@|{repo_dir}|g" -e "s|@PYTHON_BIN@|{python_bin}|g" '
        f"systemd/agy-telemote@.service"
    )
    res = subprocess.run(
        cmd,
        shell=True,
        cwd=config.BASE_DIR,
        capture_output=True,
        text=True,
        check=True,
    )
    dest_file.write_text(res.stdout)

    content = dest_file.read_text()
    assert f"WorkingDirectory={repo_dir}" in content
    assert f"ExecStart={python_bin} -m src.bot" in content
    assert f"EnvironmentFile=-{repo_dir}/environments/%I.env" in content
    assert "EnvironmentFile=-%h/.config/agy-telemote/%I.env" in content
    assert content.index(f"EnvironmentFile=-{repo_dir}/environments/%I.env") < content.index(
        "EnvironmentFile=-%h/.config/agy-telemote/%I.env"
    )
    assert "@REPO_DIR@" not in content
    assert "@PYTHON_BIN@" not in content


@pytest.mark.parametrize(
    "env_val,expected",
    [
        ("unlimited", 2),
        ("not_a_number", 2),
        ("", 2),
        ("   ", 2),
        ("0", 2),
        ("-1", 2),
        ("-100", 2),
        ("5", 5),
        (" 10 ", 10),
    ],
)
def test_max_concurrent_agents_parsing(env_val, expected, monkeypatch):
    import importlib

    monkeypatch.setenv("MAX_CONCURRENT_AGENTS", env_val)
    try:
        importlib.reload(config)
        assert config.MAX_CONCURRENT_AGENTS == expected
    finally:
        monkeypatch.delenv("MAX_CONCURRENT_AGENTS", raising=False)
        importlib.reload(config)


def test_inject_origin_metadata_default_cfg_01(monkeypatch):
    import importlib

    monkeypatch.delenv("INJECT_ORIGIN_METADATA", raising=False)
    importlib.reload(config)
    try:
        assert hasattr(config, "INJECT_ORIGIN_METADATA")
        assert config.INJECT_ORIGIN_METADATA is True
    finally:
        monkeypatch.delenv("INJECT_ORIGIN_METADATA", raising=False)
        importlib.reload(config)


@pytest.mark.parametrize(
    "truthy_val",
    ["true", "True", " TRUE ", "1", " 1 ", "yes", "YES", " Yes "],
)
def test_inject_origin_metadata_truthy_edge_03(truthy_val, monkeypatch):
    import importlib

    monkeypatch.setenv("INJECT_ORIGIN_METADATA", truthy_val)
    try:
        importlib.reload(config)
        assert config.INJECT_ORIGIN_METADATA is True
    finally:
        monkeypatch.delenv("INJECT_ORIGIN_METADATA", raising=False)
        importlib.reload(config)


@pytest.mark.parametrize(
    "falsy_val",
    ["false", "False", " FALSE ", "0", " 0 ", "no", "NO", " No "],
)
def test_inject_origin_metadata_falsy_edge_03(falsy_val, monkeypatch):
    import importlib

    monkeypatch.setenv("INJECT_ORIGIN_METADATA", falsy_val)
    try:
        importlib.reload(config)
        assert config.INJECT_ORIGIN_METADATA is False
    finally:
        monkeypatch.delenv("INJECT_ORIGIN_METADATA", raising=False)
        importlib.reload(config)


@pytest.mark.parametrize(
    "invalid_val",
    ["invalid_state", "disabled", "2", "none", "!@#$"],
)
def test_inject_origin_metadata_invalid_failsafe_err_04(invalid_val, monkeypatch, caplog):
    import importlib
    import logging

    monkeypatch.setenv("INJECT_ORIGIN_METADATA", invalid_val)
    try:
        with caplog.at_level(logging.WARNING, logger="agy-telemote"):
            importlib.reload(config)
            assert config.INJECT_ORIGIN_METADATA is True
            assert any("INJECT_ORIGIN_METADATA" in r.message for r in caplog.records)
            from src import intake

            assert intake.config.INJECT_ORIGIN_METADATA is True
    finally:
        monkeypatch.delenv("INJECT_ORIGIN_METADATA", raising=False)
        importlib.reload(config)


def test_parse_bool_env_non_string_err_04(caplog):
    import logging

    with caplog.at_level(logging.WARNING, logger="agy-telemote"):
        result = config._parse_bool_env(12345, default=True, var_name="TEST_VAR")
        assert result is True
        assert any("TEST_VAR" in r.message for r in caplog.records)


@pytest.mark.parametrize(
    "opt_out_val",
    ["false", "False", " FALSE ", "0", " 0 ", "no", "NO", " No "],
)
def test_inject_origin_metadata_opt_out_cfg_02(opt_out_val, monkeypatch):
    import importlib

    monkeypatch.setenv("INJECT_ORIGIN_METADATA", opt_out_val)
    try:
        importlib.reload(config)
        assert config.INJECT_ORIGIN_METADATA is False

        from src import intake

        assert intake.config.INJECT_ORIGIN_METADATA is False
    finally:
        monkeypatch.delenv("INJECT_ORIGIN_METADATA", raising=False)
        importlib.reload(config)


@pytest.mark.parametrize("_scenario", ["CONF-01"])
def test_conf_01_default_allow_dm_topics_false(_scenario, monkeypatch):
    """Scenario [CONF-01]: Default ALLOW_DM_TOPICS evaluates to False when unset."""
    import importlib

    monkeypatch.delenv("ALLOW_DM_TOPICS", raising=False)
    importlib.reload(config)

    assert config.ALLOW_DM_TOPICS is False


@pytest.mark.parametrize(
    ("env_val", "_scenario"),
    [
        ("true", "CONF-02"),
        ("1", "CONF-02"),
        ("yes", "CONF-02"),
        ("on", "CONF-02"),
        ("TRUE", "CONF-02"),
    ],
)
def test_conf_02_explicit_allow_dm_topics_true(env_val, _scenario, monkeypatch):
    """Scenario [CONF-02]: Explicit ALLOW_DM_TOPICS truthy values evaluate to True."""
    import importlib

    monkeypatch.setenv("ALLOW_DM_TOPICS", env_val)
    try:
        importlib.reload(config)
        assert config.ALLOW_DM_TOPICS is True
    finally:
        monkeypatch.delenv("ALLOW_DM_TOPICS", raising=False)
        importlib.reload(config)


@pytest.mark.parametrize(
    ("untruthy_val", "_scenario"),
    [
        ("disabled", "EDGE-CONF-01"),
        ("0", "EDGE-CONF-01"),
        ("  ", "EDGE-CONF-01"),
        ("false", "EDGE-CONF-01"),
        ("no", "EDGE-CONF-01"),
        ("off", "EDGE-CONF-01"),
    ],
)
def test_edge_conf_01_malformed_or_untruthy_allow_dm_topics_default_safely_false(
    untruthy_val, _scenario, monkeypatch
):
    """Scenario [EDGE-CONF-01]: Malformed or untruthy ALLOW_DM_TOPICS values default safely to False."""
    import importlib

    monkeypatch.setenv("ALLOW_DM_TOPICS", untruthy_val)
    try:
        importlib.reload(config)
        assert config.ALLOW_DM_TOPICS is False
    finally:
        monkeypatch.delenv("ALLOW_DM_TOPICS", raising=False)
        importlib.reload(config)


@pytest.mark.parametrize("_scenario", ["ERR-CONF-01"])
def test_err_conf_01_corrupted_or_non_string_env_value_logs_warning_and_defaults_false(
    _scenario, caplog
):
    """Scenario [ERR-CONF-01]: Corrupted or non-string environment value logs warning and safely defaults ALLOW_DM_TOPICS to False."""
    import logging

    with caplog.at_level(logging.WARNING, logger="agy-telemote"):
        result = config._parse_bool_env(12345, default=False, var_name="ALLOW_DM_TOPICS")
        assert result is False
        assert any("ALLOW_DM_TOPICS" in r.message for r in caplog.records)


@pytest.mark.parametrize("_scenario", ["CONF-ROOT-01"])
def test_conf_root_01_allowed_workspace_roots_parses_comma_separated_paths(_scenario, monkeypatch):
    """Scenario [CONF-ROOT-01]: ALLOWED_WORKSPACE_ROOTS parses valid comma-separated roots cleanly."""
    import importlib
    import os

    raw_env = "/var/www, ~/external-projects, /srv/agy-workspaces"
    monkeypatch.setenv("ALLOWED_WORKSPACE_ROOTS", raw_env)
    try:
        importlib.reload(config)
        assert hasattr(config, "ALLOWED_WORKSPACE_ROOTS")
        assert isinstance(config.ALLOWED_WORKSPACE_ROOTS, tuple)
        expected = (
            Path("/var/www").resolve(),
            Path(os.path.expanduser("~/external-projects")).resolve(),
            Path("/srv/agy-workspaces").resolve(),
        )
        assert config.ALLOWED_WORKSPACE_ROOTS == expected
        for p in config.ALLOWED_WORKSPACE_ROOTS:
            assert isinstance(p, Path)
    finally:
        monkeypatch.delenv("ALLOWED_WORKSPACE_ROOTS", raising=False)
        importlib.reload(config)

    # When unset or empty, it defaults to empty tuple ()
    monkeypatch.delenv("ALLOWED_WORKSPACE_ROOTS", raising=False)
    importlib.reload(config)
    assert config.ALLOWED_WORKSPACE_ROOTS == ()

    monkeypatch.setenv("ALLOWED_WORKSPACE_ROOTS", "")
    try:
        importlib.reload(config)
        assert config.ALLOWED_WORKSPACE_ROOTS == ()
    finally:
        monkeypatch.delenv("ALLOWED_WORKSPACE_ROOTS", raising=False)
        importlib.reload(config)


@pytest.mark.parametrize(
    ("env_val", "expected", "_scenario"),
    [
        (None, False, "CONF-ROOT-02"),
        ("true", True, "CONF-ROOT-02"),
        ("1", True, "CONF-ROOT-02"),
        ("yes", True, "CONF-ROOT-02"),
        ("ON", True, "CONF-ROOT-02"),
        ("false", False, "CONF-ROOT-02"),
        ("0", False, "CONF-ROOT-02"),
        ("no", False, "CONF-ROOT-02"),
        ("off", False, "CONF-ROOT-02"),
        ("invalid", False, "CONF-ROOT-02"),
    ],
)
def test_conf_root_02_lock_single_project_boolean_evaluation(
    env_val, expected, _scenario, monkeypatch
):
    """Scenario [CONF-ROOT-02]: LOCK_SINGLE_PROJECT defaults to False and supports strict opt-out."""
    import importlib

    if env_val is None:
        monkeypatch.delenv("LOCK_SINGLE_PROJECT", raising=False)
    else:
        monkeypatch.setenv("LOCK_SINGLE_PROJECT", env_val)

    try:
        importlib.reload(config)
        assert hasattr(config, "LOCK_SINGLE_PROJECT")
        assert config.LOCK_SINGLE_PROJECT is expected
    finally:
        monkeypatch.delenv("LOCK_SINGLE_PROJECT", raising=False)
        importlib.reload(config)


@pytest.mark.parametrize(
    ("raw_env", "expected", "_scenario"),
    [
        ("", (), "EDGE-CONF-ROOT-01"),
        (", , ", (), "EDGE-CONF-ROOT-01"),
        (
            "/var/www, /var/www/, ~/work, ~/work",
            (
                Path("/var/www").resolve(),
                (config.USER_HOME_DIR / "work").resolve(),
            ),
            "EDGE-CONF-ROOT-01",
        ),
        (
            "/var/www, ",
            (Path("/var/www").resolve(),),
            "EDGE-CONF-ROOT-01",
        ),
        (
            ", /var/www, , /var/www/ ",
            (Path("/var/www").resolve(),),
            "EDGE-CONF-ROOT-01",
        ),
        (
            "/var/www, ~/work, /var/www",
            (
                Path("/var/www").resolve(),
                (config.USER_HOME_DIR / "work").resolve(),
            ),
            "EDGE-CONF-ROOT-01",
        ),
    ],
)
def test_edge_conf_root_01_duplicate_entries_trailing_commas_and_empty_allowed_workspace_roots_normalize(
    raw_env, expected, _scenario, monkeypatch
):
    """Scenario [EDGE-CONF-ROOT-01]: Duplicate entries, trailing commas, and empty ALLOWED_WORKSPACE_ROOTS normalize cleanly."""
    import importlib

    monkeypatch.setenv("ALLOWED_WORKSPACE_ROOTS", raw_env)
    try:
        importlib.reload(config)
        assert config.ALLOWED_WORKSPACE_ROOTS == expected
        for p in config.ALLOWED_WORKSPACE_ROOTS:
            assert isinstance(p, Path)
    finally:
        monkeypatch.delenv("ALLOWED_WORKSPACE_ROOTS", raising=False)
        importlib.reload(config)


@pytest.mark.parametrize("_scenario", ["EDGE-CONF-ROOT-01"])
def test_edge_conf_root_01_parse_allowed_workspace_roots_direct_inputs(_scenario, caplog):
    """Scenario [EDGE-CONF-ROOT-01]: _parse_allowed_workspace_roots handles None, empty, whitespace, and non-string inputs."""
    import logging

    assert config._parse_allowed_workspace_roots("") == ()
    assert config._parse_allowed_workspace_roots(", , ") == ()
    assert config._parse_allowed_workspace_roots("   ") == ()
    assert config._parse_allowed_workspace_roots(None) == ()

    with caplog.at_level(logging.WARNING, logger="agy-telemote"):
        assert config._parse_allowed_workspace_roots(12345) == ()  # type: ignore[arg-type]
        assert any("ALLOWED_WORKSPACE_ROOTS" in r.message for r in caplog.records)


@pytest.mark.parametrize(
    ("malformed_val", "_scenario"),
    [
        ("disabled", "ERR-CONF-ROOT-01"),
        ("2", "ERR-CONF-ROOT-01"),
        ("invalid", "ERR-CONF-ROOT-01"),
        ("!@#$", "ERR-CONF-ROOT-01"),
    ],
)
def test_err_conf_root_01_unrecognized_or_malformed_lock_single_project_logs_warning_and_defaults_false(
    malformed_val, _scenario, caplog, monkeypatch
):
    """Scenario [ERR-CONF-ROOT-01]: Unrecognized or malformed LOCK_SINGLE_PROJECT logs warning and defaults False."""
    import importlib
    import logging

    monkeypatch.setenv("LOCK_SINGLE_PROJECT", malformed_val)
    with caplog.at_level(logging.WARNING, logger="agy-telemote"):
        try:
            importlib.reload(config)
            assert config.LOCK_SINGLE_PROJECT is False
            warnings = [
                r
                for r in caplog.records
                if r.name == "agy-telemote"
                and r.levelno >= logging.WARNING
                and "LOCK_SINGLE_PROJECT" in r.message
            ]
            assert len(warnings) >= 1
        finally:
            monkeypatch.delenv("LOCK_SINGLE_PROJECT", raising=False)
            importlib.reload(config)


@pytest.mark.parametrize(
    ("malformed_val", "_scenario"),
    [
        ("disabled", "ERR-CONF-ROOT-01"),
        ("!@#$", "ERR-CONF-ROOT-01"),
    ],
)
def test_err_conf_root_01_malformed_lock_single_project_in_dotenv_file(
    malformed_val, _scenario, tmp_path, caplog, monkeypatch
):
    """Scenario [ERR-CONF-ROOT-01]: Malformed LOCK_SINGLE_PROJECT in .env file logs warning and defaults False."""
    import importlib
    import logging

    dotenv_path = tmp_path / ".env"
    dotenv_path.write_text(f"LOCK_SINGLE_PROJECT={malformed_val}\n", encoding="utf-8")

    monkeypatch.delenv("LOCK_SINGLE_PROJECT", raising=False)
    monkeypatch.setenv("AGY_ENV_FILE", str(dotenv_path))
    with caplog.at_level(logging.WARNING, logger="agy-telemote"):
        try:
            importlib.reload(config)
            assert config.LOCK_SINGLE_PROJECT is False
            warnings = [
                r
                for r in caplog.records
                if r.name == "agy-telemote"
                and r.levelno >= logging.WARNING
                and "LOCK_SINGLE_PROJECT" in r.message
            ]
            assert len(warnings) >= 1
        finally:
            monkeypatch.delenv("AGY_ENV_FILE", raising=False)
            monkeypatch.delenv("LOCK_SINGLE_PROJECT", raising=False)
            importlib.reload(config)


@pytest.mark.parametrize("_scenario", ["EDGE-CONF-ROOT-02"])
def test_edge_conf_root_02_simultaneous_lock_single_project_and_allowed_roots_precedence(
    _scenario, tmp_path, monkeypatch
):
    """Scenario [EDGE-CONF-ROOT-02]: Simultaneous LOCK_SINGLE_PROJECT and ALLOWED_WORKSPACE_ROOTS preserve env precedence without conflict."""
    import importlib
    import sys

    checkout_env = config.BASE_DIR / ".env"
    had_checkout_env = checkout_env.exists()
    original_checkout_content = (
        checkout_env.read_text(encoding="utf-8") if had_checkout_env else None
    )

    higher_env = tmp_path / "agent.env"
    higher_env.write_text("LOCK_SINGLE_PROJECT=false\n", encoding="utf-8")

    try:
        # 1. Checkout .env sets LOCK_SINGLE_PROJECT="true" and ALLOWED_WORKSPACE_ROOTS="/var/www"
        # alongside higher-precedence AGY_ENV_FILE setting LOCK_SINGLE_PROJECT="false"
        checkout_env.write_text(
            "LOCK_SINGLE_PROJECT=true\nALLOWED_WORKSPACE_ROOTS=/var/www\n",
            encoding="utf-8",
        )
        monkeypatch.delenv("LOCK_SINGLE_PROJECT", raising=False)
        monkeypatch.delenv("ALLOWED_WORKSPACE_ROOTS", raising=False)
        monkeypatch.setenv("AGY_ENV_FILE", str(higher_env))

        importlib.reload(config)

        assert config.LOCK_SINGLE_PROJECT is False
        assert config.ALLOWED_WORKSPACE_ROOTS == (Path("/var/www").resolve(),)

        # 2. Test CLI --env argument precedence
        monkeypatch.delenv("AGY_ENV_FILE", raising=False)
        cli_higher_env = tmp_path / "cli_agent.env"
        cli_higher_env.write_text("LOCK_SINGLE_PROJECT=false\n", encoding="utf-8")
        monkeypatch.setattr(sys, "argv", ["bot.py", f"--env={cli_higher_env}"])

        importlib.reload(config)

        assert config.LOCK_SINGLE_PROJECT is False
        assert config.ALLOWED_WORKSPACE_ROOTS == (Path("/var/www").resolve(),)

        # 3. Test both flags active together in checkout .env without higher-precedence file
        monkeypatch.setattr(sys, "argv", ["bot.py"])
        monkeypatch.delenv("LOCK_SINGLE_PROJECT", raising=False)
        monkeypatch.delenv("ALLOWED_WORKSPACE_ROOTS", raising=False)
        checkout_env.write_text(
            "LOCK_SINGLE_PROJECT=true\nALLOWED_WORKSPACE_ROOTS=/var/www\n",
            encoding="utf-8",
        )

        importlib.reload(config)

        assert config.LOCK_SINGLE_PROJECT is True
        assert config.ALLOWED_WORKSPACE_ROOTS == (Path("/var/www").resolve(),)
    finally:
        if had_checkout_env and original_checkout_content is not None:
            checkout_env.write_text(original_checkout_content, encoding="utf-8")
        elif checkout_env.exists():
            checkout_env.unlink()
        monkeypatch.delenv("AGY_ENV_FILE", raising=False)
        monkeypatch.delenv("LOCK_SINGLE_PROJECT", raising=False)
        monkeypatch.delenv("ALLOWED_WORKSPACE_ROOTS", raising=False)
        importlib.reload(config)


@pytest.mark.parametrize("_scenario", ["ERR-CONF-ROOT-02"])
def test_err_conf_root_02_dangerous_system_roots_symlinks_and_malformed_tokens_filtered(
    _scenario, tmp_path, caplog, monkeypatch
):
    """Scenario [ERR-CONF-ROOT-02]: Dangerous system roots, symlinks to system paths, and malformed entries in ALLOWED_WORKSPACE_ROOTS are filtered safely."""
    import importlib
    import logging

    symlink_to_etc = tmp_path / "symlink_to_etc"
    try:
        symlink_to_etc.symlink_to(Path("/etc"))
    except OSError:
        pytest.skip("Filesystem does not support symlinks")

    # 1. Direct function call testing with null byte, nonexistent user, system roots, symlink, and traversal
    raw_input = (
        f"/, /etc, /etc/systemd, /usr, /root, /var, {symlink_to_etc}, "
        f"/var/www/../../etc, /bad\x00path, ~nonexistentuser/ws, /var/www"
    )

    with caplog.at_level(logging.WARNING, logger="agy-telemote"):
        roots = config._parse_allowed_workspace_roots(raw_input)
        assert roots == (Path("/var/www").resolve(),)
        warning_records = [
            r for r in caplog.records if r.name == "agy-telemote" and r.levelno >= logging.WARNING
        ]
        assert len(warning_records) >= 1
        logged_messages = " ".join(r.message for r in warning_records)
        assert "/etc" in logged_messages or "system root" in logged_messages

    # 2. Environment reload integration (testing without null byte since os.environ rejects null bytes)
    caplog.clear()
    env_input = (
        f"/, /etc, /etc/systemd, /usr, /root, /var, {symlink_to_etc}, "
        f"/var/www/../../etc, ~nonexistentuser/ws, /var/www"
    )
    monkeypatch.setenv("ALLOWED_WORKSPACE_ROOTS", env_input)
    with caplog.at_level(logging.WARNING, logger="agy-telemote"):
        try:
            importlib.reload(config)
            assert config.ALLOWED_WORKSPACE_ROOTS == (Path("/var/www").resolve(),)
            assert any(
                "agy-telemote" == r.name and r.levelno >= logging.WARNING for r in caplog.records
            )
        finally:
            monkeypatch.delenv("ALLOWED_WORKSPACE_ROOTS", raising=False)
            importlib.reload(config)


def test_parse_optional_dir_env_valid_paths_and_tilde_expansion(tmp_path, monkeypatch):
    """Scenario [EXCH-01]/[EXCH-02]: parse_optional_dir_env parses valid paths, empty/None, and expands ~/ against USER_HOME_DIR."""
    import importlib

    assert config.parse_optional_dir_env(None, var_name="EXCHANGE_DIR") is None
    assert config.parse_optional_dir_env("", var_name="EXCHANGE_DIR") is None
    assert config.parse_optional_dir_env("   ", var_name="ASSISTANT_HUB_ROOT") is None

    custom_dir = tmp_path / "hub" / "exchange"
    custom_dir.mkdir(parents=True, exist_ok=True)
    assert config.parse_optional_dir_env(str(custom_dir), var_name="EXCHANGE_DIR") == custom_dir.resolve()
    assert config.parse_optional_dir_env(f"  {custom_dir}  ", var_name="EXCHANGE_DIR") == custom_dir.resolve()

    assert config.parse_optional_dir_env("~", var_name="ASSISTANT_HUB_ROOT") == config.USER_HOME_DIR.resolve()
    assert (
        config.parse_optional_dir_env("~/my-assistants/exchange", var_name="EXCHANGE_DIR")
        == (config.USER_HOME_DIR / "my-assistants" / "exchange").resolve()
    )

    hub_dir = tmp_path / "my-assistants"
    hub_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("EXCHANGE_DIR", str(custom_dir))
    monkeypatch.setenv("ASSISTANT_HUB_ROOT", str(hub_dir))
    try:
        importlib.reload(config)
        assert config.EXCHANGE_DIR == custom_dir.resolve()
        assert config.ASSISTANT_HUB_ROOT == hub_dir.resolve()
    finally:
        monkeypatch.delenv("EXCHANGE_DIR", raising=False)
        monkeypatch.delenv("ASSISTANT_HUB_ROOT", raising=False)
        importlib.reload(config)


@pytest.mark.parametrize("_scenario", ["ERR-EXCH-02"])
def test_err_exch_02_parse_optional_dir_env_rejects_dangerous_null_and_foreign_tilde(
    _scenario, tmp_path, caplog, monkeypatch
):
    """Scenario [ERR-EXCH-02]: Dangerous system roots, null bytes, foreign/unresolvable tildes, and invalid types return None with warning."""
    import importlib
    import logging

    symlink_to_etc = tmp_path / "link_to_etc"
    try:
        symlink_to_etc.symlink_to(Path("/etc"))
    except OSError:
        pytest.skip("Filesystem does not support symlinks")

    invalid_inputs: list[object] = [
        "/",
        "/etc",
        "/etc/systemd",
        "/var",
        "/root",
        "/srv/hub/ex\x00change",
        "~otheruser/exchange",
        "~nonexistentuser/hub",
        str(symlink_to_etc),
        "~root/.ssh",
        True,
        12345,
    ]

    for bad_val in invalid_inputs:
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="agy-telemote"):
            result = config.parse_optional_dir_env(bad_val, var_name="EXCHANGE_DIR")
        assert result is None, f"Expected None for {bad_val!r}"
        assert any(
            r.name == "agy-telemote"
            and r.levelno >= logging.WARNING
            and "EXCHANGE_DIR" in r.message
            for r in caplog.records
        ), f"Expected warning log for {bad_val!r}"

    monkeypatch.setenv("EXCHANGE_DIR", "/etc")
    monkeypatch.setenv("ASSISTANT_HUB_ROOT", "/root")
    try:
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="agy-telemote"):
            importlib.reload(config)
            assert config.EXCHANGE_DIR is None
            assert config.ASSISTANT_HUB_ROOT is None
            warnings = [
                r
                for r in caplog.records
                if r.name == "agy-telemote" and r.levelno >= logging.WARNING
            ]
            assert any("EXCHANGE_DIR" in r.message for r in warnings)
            assert any("ASSISTANT_HUB_ROOT" in r.message for r in warnings)
    finally:
        monkeypatch.delenv("EXCHANGE_DIR", raising=False)
        monkeypatch.delenv("ASSISTANT_HUB_ROOT", raising=False)
        importlib.reload(config)


def test_httpx_logger_silenced_and_masks_bot_token_urls(caplog):
    """[UX-LOG-01] httpx and httpcore loggers default to WARNING and mask /bot<token>/ URLs at all levels."""
    import importlib
    import logging

    importlib.reload(config)
    httpx_logger = logging.getLogger("httpx")
    httpcore_logger = logging.getLogger("httpcore")
    assert httpx_logger.getEffectiveLevel() >= logging.WARNING
    assert httpcore_logger.getEffectiveLevel() >= logging.WARNING

    with caplog.at_level(logging.INFO, logger="httpx"):
        httpx_logger.info(
            'HTTP Request: POST https://api.telegram.org/bot123456:SECRET_TOKEN_XYZ/getMe "HTTP/1.1 200 OK"'
        )
    assert any("api.telegram.org/bot***...***/getMe" in rec.getMessage() for rec in caplog.records)
    assert all("SECRET_TOKEN_XYZ" not in rec.getMessage() for rec in caplog.records)

