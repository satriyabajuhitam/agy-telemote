import os
import sys
import stat
import subprocess
from pathlib import Path
import pytest
from unittest.mock import patch, MagicMock
import httpx
import manage
from src import config


def test_validate_slug():
    assert manage.validate_slug("valid-slug-123")
    assert manage.validate_slug("VALID_slug")
    assert not manage.validate_slug("invalid slug")
    assert not manage.validate_slug("invalid/slug")
    assert not manage.validate_slug("../traversal")
    assert not manage.validate_slug("")
    assert not manage.validate_slug(None)
    assert not manage.validate_slug(123)  # type: ignore
    assert not manage.validate_slug([])  # type: ignore


@patch('manage.print')
def test_new_invalid_slug(mock_print):
    args = MagicMock()
    args.slug = "invalid slug"
    with pytest.raises(SystemExit) as exc:
        manage.cmd_new(args)
    assert exc.value.code == 1
    mock_print.assert_called_once_with("Error: Invalid slug 'invalid slug'. Must match ^[a-zA-Z0-9_-]+$")

@patch('manage.validate_token', return_value=manage.TokenValidationResult(is_valid=True))
@patch('manage.run_systemctl')
@patch('manage.ensure_gateway_directory')
def test_new_non_interactive(mock_ensure, mock_systemctl, mock_token, tmp_path, monkeypatch):
    # Setup tmp environments dir
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, 'BASE_DIR', tmp_path)
    monkeypatch.setattr(manage, 'USER_HOME_DIR', tmp_path)
    monkeypatch.setattr(manage, 'is_systemd_available', lambda: True)

    args = MagicMock()
    args.slug = "test-agent"
    args.token = "123:ABC"
    args.project_dir = str(tmp_path / "project")
    args.allowed_users = "123,456"
    args.model = "pro"
    args.overwrite = False
    args.create_project_dir = True

    manage.cmd_new(args)

    env_file = tmp_path / "environments" / "test-agent.env"
    assert env_file.exists()
    content = env_file.read_text()
    assert "TELEGRAM_BOT_TOKEN=123:ABC" in content
    assert f"PROJECT_DIR={args.project_dir}" in content
    assert "TELEGRAM_ALLOWED_USERS=123,456" in content
    assert "DEFAULT_MODEL=pro" in content

    mock_ensure.assert_called_once()
    assert mock_systemctl.call_count == 3
    mock_systemctl.assert_any_call("is-active", "test-agent", check=False)
    mock_systemctl.assert_any_call("enable", "test-agent", check=True)
    mock_systemctl.assert_any_call("start", "test-agent", check=True)

@patch('manage.run_systemctl')
@patch('manage.dotenv.dotenv_values')
def test_list(mock_dotenv, mock_systemctl, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(manage, 'USER_HOME_DIR', tmp_path)
    monkeypatch.setattr(manage, 'BASE_DIR', tmp_path)

    env_dir = tmp_path / "environments"
    env_dir.mkdir(parents=True)
    (env_dir / "agent1.env").touch()

    mock_dotenv.return_value = {
        "PROJECT_DIR": "/some/path",
        "TELEGRAM_BOT_TOKEN": "secret:token"
    }

    mock_proc = MagicMock()
    mock_proc.returncode = 0
    mock_systemctl.return_value = mock_proc

    args = MagicMock()
    manage.cmd_list(args)

    captured = capsys.readouterr()
    assert "agent1" in captured.out
    assert "/some/path" in captured.out
    assert "***...***" in captured.out
    assert "secret:token" not in captured.out
    assert "active" in captured.out

@patch('manage.subprocess.run')
def test_lifecycle(mock_run):
    mock_run.return_value = MagicMock(returncode=0)
    args = MagicMock()
    args.command = "restart"
    args.slug = "test-agent"

    ret = manage.cmd_lifecycle(args)

    mock_run.assert_called_once_with(["systemctl", "--user", "restart", "agy-telemote@test-agent"])
    assert ret == 0

@patch('manage.subprocess.run')
def test_lifecycle_logs(mock_run):
    mock_run.return_value = MagicMock(returncode=0)
    args = MagicMock()
    args.command = "logs"
    args.slug = "test-agent"

    ret = manage.cmd_lifecycle(args)

    mock_run.assert_called_once_with(["journalctl", "--user", "-u", "agy-telemote@test-agent"])
    assert ret == 0

@patch('manage.print')
def test_lifecycle_invalid_slug(mock_print):
    args = MagicMock()
    args.command = "start"
    args.slug = "invalid slug"

    with pytest.raises(SystemExit) as exc:
        manage.cmd_lifecycle(args)
    assert exc.value.code == 1
    mock_print.assert_called_once_with("Error: Invalid slug 'invalid slug'. Must match ^[a-zA-Z0-9_-]+$")


def test_token_validation_result_dataclass():
    res = manage.TokenValidationResult(is_valid=True)
    assert res.is_valid is True
    assert res.bot_username is None
    assert res.warning is None
    assert res.error is None
    assert res.is_verified_online is False

    with pytest.raises(Exception):
        res.is_valid = False  # frozen dataclass mutation rejected


def test_validate_token_format():
    assert not manage.validate_token("").is_valid
    assert not manage.validate_token("   ").is_valid
    assert not manage.validate_token("invalid_format").is_valid
    assert not manage.validate_token("abc:XYZ").is_valid
    assert not manage.validate_token("123:").is_valid
    assert not manage.validate_token(":ABC").is_valid

    # Check error message does not leak raw token
    res_bad = manage.validate_token("bad_token_value")
    assert "bad_token_value" not in (res_bad.error or "")


def test_validate_token_online_success():
    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "ok": True,
        "result": {
            "id": 123456,
            "is_bot": True,
            "first_name": "Test Bot",
            "username": "test_bot",
        },
    }
    mock_client.get.return_value = mock_response

    res = manage.validate_token("123:ABC", client=mock_client)
    assert res.is_valid is True
    assert res.bot_username == "test_bot"
    assert res.is_verified_online is True
    assert res.warning is None
    assert res.error is None
    mock_client.get.assert_called_once_with(
        "https://api.telegram.org/bot123:ABC/getMe", timeout=5.0
    )


def test_validate_token_online_401_unauthorized():
    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.status_code = 401
    mock_response.json.return_value = {
        "ok": False,
        "error_code": 401,
        "description": "Unauthorized",
    }
    mock_client.get.return_value = mock_response

    res = manage.validate_token("123:ABC", client=mock_client)
    assert res.is_valid is False
    assert res.bot_username is None
    assert res.is_verified_online is False
    assert res.error == "Telegram rejected token: Unauthorized"


def test_validate_token_online_404_not_found():
    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.status_code = 404
    mock_response.json.return_value = {
        "ok": False,
        "error_code": 404,
        "description": "Not Found",
    }
    mock_client.get.return_value = mock_response

    res = manage.validate_token("123:ABC", client=mock_client)
    assert res.is_valid is False
    assert "Telegram rejected token" in (res.error or "")


def test_validate_token_network_timeout_allow_offline():
    mock_client = MagicMock()
    mock_client.get.side_effect = httpx.TimeoutException("Timed out")

    res = manage.validate_token("123:ABC", client=mock_client, allow_offline=True)
    assert res.is_valid is True
    assert res.is_verified_online is False
    assert res.warning == "Network unreachable. Accepted offline."
    assert res.error is None


def test_validate_token_network_timeout_disallow_offline():
    mock_client = MagicMock()
    mock_client.get.side_effect = httpx.TimeoutException("Timed out")

    res = manage.validate_token("123:ABC", client=mock_client, allow_offline=False)
    assert res.is_valid is False
    assert res.is_verified_online is False
    assert res.error == "Network error during token verification."


def test_validate_allowed_users_valid():
    ok, ids, err = manage.validate_allowed_users("12345, 67890")
    assert ok is True
    assert ids == [12345, 67890]
    assert err == ""


def test_validate_allowed_users_supergroup_and_deduplicate():
    ok, ids, err = manage.validate_allowed_users("123, -1001234567890, 123")
    assert ok is True
    assert ids == [123, -1001234567890]
    assert err == ""


def test_validate_allowed_users_empty_or_whitespace():
    ok, ids, err = manage.validate_allowed_users("")
    assert ok is False
    assert ids == []
    assert err.startswith("Error: Allowed users cannot be empty")

    ok2, ids2, err2 = manage.validate_allowed_users("   \n\t  ")
    assert ok2 is False
    assert ids2 == []
    assert err2.startswith("Error: Allowed users cannot be empty")

    ok3, ids3, err3 = manage.validate_allowed_users(", , ")
    assert ok3 is False
    assert ids3 == []
    assert err3.startswith("Error: Allowed users cannot be empty")


def test_validate_allowed_users_username_rejection():
    ok, ids, err = manage.validate_allowed_users("123, @johndoe")
    assert ok is False
    assert ids == []
    assert (
        err
        == "Error: '@johndoe' is not a valid numeric Telegram ID. Use @userinfobot to obtain your numeric ID."
    )


def test_validate_allowed_users_invalid_token():
    ok, ids, err = manage.validate_allowed_users("123, notanumber")
    assert ok is False
    assert ids == []
    assert (
        err
        == "Error: 'notanumber' is not a valid numeric Telegram ID. Use @userinfobot to obtain your numeric ID."
    )


def test_verify_agy_binary_nonexistent():
    ok, msg = manage.verify_agy_binary("/nonexistent/bin/agy")
    assert ok is False
    assert "not found or not executable" in msg


def test_verify_agy_binary_executable(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    agy_bin = bin_dir / "agy"
    agy_bin.write_text("#!/bin/sh\necho 1")
    agy_bin.chmod(0o755)

    ok, path_out = manage.verify_agy_binary(str(agy_bin))
    assert ok is True
    assert path_out == str(agy_bin.resolve())


def test_verify_agy_binary_non_executable_file(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    agy_bin = bin_dir / "agy"
    agy_bin.write_text("#!/bin/sh\necho 1")
    agy_bin.chmod(0o644)

    ok, msg = manage.verify_agy_binary(str(agy_bin))
    assert ok is False
    assert "not found or not executable" in msg


def test_verify_agy_binary_default_config_fallback(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    agy_bin = bin_dir / "agy"
    agy_bin.write_text("#!/bin/sh\necho 1")
    agy_bin.chmod(0o755)

    monkeypatch.setattr(manage.config, "AGY_BIN", agy_bin)
    ok, path_out = manage.verify_agy_binary(None)
    assert ok is True
    assert path_out == str(agy_bin.resolve())


def test_verify_agy_binary_shutil_which_fallback(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    agy_bin = bin_dir / "agy"
    agy_bin.write_text("#!/bin/sh\necho 1")
    agy_bin.chmod(0o755)

    monkeypatch.setattr(manage.config, "AGY_BIN", tmp_path / "nonexistent")
    monkeypatch.setattr(
        "manage.shutil.which", lambda cmd: str(agy_bin) if cmd == "agy" else None
    )

    ok, path_out = manage.verify_agy_binary(None)
    assert ok is True
    assert path_out == str(agy_bin.resolve())


def test_verify_agy_binary_missing_everywhere(tmp_path, monkeypatch):
    monkeypatch.setattr(manage.config, "AGY_BIN", tmp_path / "nonexistent")
    monkeypatch.setattr("manage.shutil.which", lambda cmd: None)

    ok, msg = manage.verify_agy_binary(None)
    assert ok is False
    assert "Ensure Google Antigravity CLI is installed and in PATH" in msg


def test_validate_token_format_trailing_newline_and_whitespace():
    assert not manage.validate_token("123:ABC\n").is_valid
    assert not manage.validate_token("123:ABC\r\n").is_valid
    assert not manage.validate_token("123:ABC ").is_valid
    assert not manage.validate_token(" 123:ABC").is_valid
    assert not manage.validate_token("١٢٣:ABC").is_valid


def test_validate_token_online_200_ok_false():
    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "ok": False,
        "error_code": 401,
        "description": "Unauthorized",
    }
    mock_client.get.return_value = mock_response

    res = manage.validate_token("123:ABC", client=mock_client)
    assert res.is_valid is False
    assert res.is_verified_online is False
    assert res.error == "Telegram rejected token: Unauthorized"


def test_validate_token_online_200_non_json_captive_portal():
    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.side_effect = ValueError("Invalid JSON HTML captive portal")
    mock_client.get.return_value = mock_response

    res_offline = manage.validate_token("123:ABC", client=mock_client, allow_offline=True)
    assert res_offline.is_valid is True
    assert res_offline.is_verified_online is False
    assert res_offline.warning == "Network unreachable. Accepted offline."

    res_strict = manage.validate_token("123:ABC", client=mock_client, allow_offline=False)
    assert res_strict.is_valid is False
    assert res_strict.is_verified_online is False
    assert res_strict.error == "Invalid response from Telegram API."


def test_validate_token_online_502_server_error():
    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.status_code = 502
    mock_response.reason_phrase = "Bad Gateway"
    mock_response.json.return_value = {}
    mock_client.get.return_value = mock_response

    res_offline = manage.validate_token("123:ABC", client=mock_client, allow_offline=True)
    assert res_offline.is_valid is True
    assert res_offline.is_verified_online is False
    assert res_offline.warning == "Network unreachable. Accepted offline."

    res_strict = manage.validate_token("123:ABC", client=mock_client, allow_offline=False)
    assert res_strict.is_valid is False
    assert res_strict.is_verified_online is False
    assert res_strict.error == "Telegram server error: HTTP 502"


def test_validate_token_credential_redaction_in_error():
    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.status_code = 401
    mock_response.json.return_value = {
        "ok": False,
        "description": "Unauthorized token 123:ABC secret",
    }
    mock_client.get.return_value = mock_response

    res = manage.validate_token("123:ABC", client=mock_client)
    assert res.is_valid is False
    assert "123:ABC" not in (res.error or "")
    assert "[REDACTED]" in (res.error or "")


def test_validate_token_default_client_mock():
    with patch("manage.httpx.Client") as mock_client_cls:
        mock_ctx = MagicMock()
        mock_client_instance = MagicMock()
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"ok": True, "result": {"username": "bot_user"}}
        mock_client_instance.get.return_value = mock_resp
        mock_ctx.__enter__.return_value = mock_client_instance
        mock_client_cls.return_value = mock_ctx

        res = manage.validate_token("123:ABC")
        assert res.is_valid is True
        assert res.bot_username == "bot_user"
        assert res.is_verified_online is True


def test_verify_agy_binary_empty_string_fallback(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    agy_bin = bin_dir / "agy"
    agy_bin.write_text("#!/bin/sh\necho 1")
    agy_bin.chmod(0o755)

    monkeypatch.setattr(manage.config, "AGY_BIN", agy_bin)
    ok, path_out = manage.verify_agy_binary("")
    assert ok is True
    assert path_out == str(agy_bin.resolve())

    ok2, path_out2 = manage.verify_agy_binary("   ")
    assert ok2 is True
    assert path_out2 == str(agy_bin.resolve())


def test_verify_agy_binary_command_name_resolution(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    agy_bin = bin_dir / "agy"
    agy_bin.write_text("#!/bin/sh\necho 1")
    agy_bin.chmod(0o755)

    monkeypatch.setattr(
        "manage.shutil.which", lambda cmd: str(agy_bin) if cmd == "agy" else None
    )

    ok, path_out = manage.verify_agy_binary("agy")
    assert ok is True
    assert path_out == str(agy_bin.resolve())


def test_validate_allowed_users_zero_and_unicode_rejection():
    ok1, ids1, err1 = manage.validate_allowed_users("0")
    assert ok1 is False
    assert ids1 == []
    assert "not a valid numeric Telegram ID" in err1

    ok2, ids2, err2 = manage.validate_allowed_users("-0")
    assert ok2 is False
    assert ids2 == []
    assert "not a valid numeric Telegram ID" in err2

    ok3, ids3, err3 = manage.validate_allowed_users("0123")
    assert ok3 is False
    assert ids3 == []
    assert "not a valid numeric Telegram ID" in err3

    ok4, ids4, err4 = manage.validate_allowed_users("١٢٣, 456")
    assert ok4 is False
    assert ids4 == []
    assert "not a valid numeric Telegram ID" in err4


def test_is_systemd_available_true(monkeypatch):
    monkeypatch.setattr("manage.shutil.which", lambda cmd: "/bin/systemctl" if cmd == "systemctl" else None)
    mock_run = MagicMock()
    mock_run.return_value = MagicMock(returncode=0)
    monkeypatch.setattr("manage.subprocess.run", mock_run)

    assert manage.is_systemd_available() is True
    mock_run.assert_called_once_with(["systemctl", "--user", "status"], capture_output=True, timeout=5.0)


def test_is_systemd_available_missing_systemctl(monkeypatch):
    monkeypatch.setattr("manage.shutil.which", lambda cmd: None)
    assert manage.is_systemd_available() is False


def test_is_systemd_available_nonzero_returncode(monkeypatch):
    monkeypatch.setattr("manage.shutil.which", lambda cmd: "/bin/systemctl" if cmd == "systemctl" else None)
    mock_run = MagicMock()
    mock_run.return_value = MagicMock(returncode=1)
    monkeypatch.setattr("manage.subprocess.run", mock_run)

    assert manage.is_systemd_available() is False


def test_is_systemd_available_exceptions_handled(monkeypatch):
    monkeypatch.setattr("manage.shutil.which", lambda cmd: "/bin/systemctl" if cmd == "systemctl" else None)
    mock_run = MagicMock(side_effect=FileNotFoundError("systemctl not found"))
    monkeypatch.setattr("manage.subprocess.run", mock_run)

    assert manage.is_systemd_available() is False


def test_ensure_systemd_template_systemd_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr("manage.is_systemd_available", lambda: False)
    mock_run = MagicMock()
    monkeypatch.setattr("manage.subprocess.run", mock_run)

    res = manage.ensure_systemd_template(tmp_path)
    assert res is None
    mock_run.assert_not_called()


def test_ensure_systemd_template_dynamic_substitution(tmp_path, monkeypatch):
    monkeypatch.setattr("manage.is_systemd_available", lambda: True)
    mock_run = MagicMock()
    monkeypatch.setattr("manage.subprocess.run", mock_run)

    sys_dir = tmp_path / "systemd"
    sys_dir.mkdir(parents=True)
    tpl_file = sys_dir / "agy-telemote@.service"
    tpl_file.write_text(
        "[Unit]\nDescription=%I\n\n[Service]\nWorkingDirectory=@REPO_DIR@\nExecStart=@PYTHON_BIN@ -m src.bot\n"
    )

    dest_dir = tmp_path / "custom_dest"
    res = manage.ensure_systemd_template(tmp_path, dest_dir=dest_dir, reload_daemon=True)

    assert res == dest_dir / "agy-telemote@.service"
    assert res.is_file()
    content = res.read_text()
    assert f"WorkingDirectory={tmp_path.resolve()}" in content
    assert f"ExecStart={sys.executable} -m src.bot" in content
    assert "@REPO_DIR@" not in content
    assert "@PYTHON_BIN@" not in content
    mock_run.assert_called_once_with(["systemctl", "--user", "daemon-reload"], capture_output=True, check=True)


def test_ensure_systemd_template_embedded_fallback_when_template_missing(tmp_path, monkeypatch):
    monkeypatch.setattr("manage.is_systemd_available", lambda: True)

    dest_dir = tmp_path / "fallback_dest"
    res = manage.ensure_systemd_template(tmp_path, dest_dir=dest_dir, reload_daemon=False)

    assert res == dest_dir / "agy-telemote@.service"
    assert res.is_file()
    content = res.read_text()
    assert f"WorkingDirectory={tmp_path.resolve()}" in content
    assert f"ExecStart={sys.executable} -m src.bot" in content
    assert "@REPO_DIR@" not in content
    assert "@PYTHON_BIN@" not in content


def test_ensure_systemd_template_legacy_placeholder_substitution(tmp_path, monkeypatch):
    monkeypatch.setattr("manage.is_systemd_available", lambda: True)

    sys_dir = tmp_path / "systemd"
    sys_dir.mkdir(parents=True)
    tpl_file = sys_dir / "agy-telemote@.service"
    tpl_file.write_text(
        "[Unit]\nDescription=%I\n[Service]\nWorkingDirectory=%h/agy-telemote\nExecStart=%h/agy-telemote/.venv/bin/python -m src.bot\n"
    )

    dest_dir = tmp_path / "legacy_dest"
    res = manage.ensure_systemd_template(tmp_path, dest_dir=dest_dir, reload_daemon=False)

    assert res is not None
    content = res.read_text()
    assert f"WorkingDirectory={tmp_path.resolve()}" in content
    assert f"ExecStart={sys.executable} -m src.bot" in content
    assert "%h/agy-telemote" not in content


def test_ensure_systemd_template_skips_daemon_reload_when_flag_false(tmp_path, monkeypatch):
    monkeypatch.setattr("manage.is_systemd_available", lambda: True)
    mock_run = MagicMock()
    monkeypatch.setattr("manage.subprocess.run", mock_run)

    res = manage.ensure_systemd_template(tmp_path, dest_dir=tmp_path / "dest", reload_daemon=False)
    assert res is not None
    mock_run.assert_not_called()


def test_ensure_systemd_template_skips_daemon_reload_when_systemd_inactive(tmp_path, monkeypatch):
    monkeypatch.setattr("manage.is_systemd_available", lambda: False)
    mock_run = MagicMock()
    monkeypatch.setattr("manage.subprocess.run", mock_run)

    dest_dir = tmp_path / "inactive_dest"
    res = manage.ensure_systemd_template(tmp_path, dest_dir=dest_dir, reload_daemon=True)

    assert res == dest_dir / "agy-telemote@.service"
    assert res.is_file()
    content = res.read_text()
    assert f"WorkingDirectory={tmp_path.resolve()}" in content
    assert f"ExecStart={sys.executable} -m src.bot" in content
    mock_run.assert_not_called()


def test_ensure_systemd_template_write_failure_returns_none(tmp_path, monkeypatch):
    monkeypatch.setattr("manage.is_systemd_available", lambda: True)
    # Pass a destination that points to an existing file where directory creation will fail
    conflict_file = tmp_path / "conflict"
    conflict_file.touch()
    invalid_dest = conflict_file / "uncreatable_dir" / "agy-telemote@.service"

    res = manage.ensure_systemd_template(tmp_path, dest_dir=invalid_dest, reload_daemon=True)
    assert res is None


def test_ensure_systemd_template_default_dest_dir(tmp_path, monkeypatch):
    monkeypatch.setattr("manage.is_systemd_available", lambda: True)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)
    monkeypatch.setattr("manage.subprocess.run", MagicMock())

    res = manage.ensure_systemd_template(tmp_path, reload_daemon=True)
    assert res == tmp_path / ".config" / "systemd" / "user" / "agy-telemote@.service"
    assert res.is_file()


def test_get_default_env_dir_inside_git_repo(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "fakehome")

    assert manage.get_default_env_dir() == tmp_path / "environments"


def test_get_default_env_dir_inside_pyproject_root(tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "fakehome")

    assert manage.get_default_env_dir() == tmp_path / "environments"


def test_get_default_env_dir_inside_environments_dir(tmp_path, monkeypatch):
    (tmp_path / "environments").mkdir()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "fakehome")

    assert manage.get_default_env_dir() == tmp_path / "environments"


def test_get_default_env_dir_outside_repo(tmp_path, monkeypatch):
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    fake_home = tmp_path / "fakehome"
    monkeypatch.setattr(manage, "USER_HOME_DIR", fake_home)

    assert manage.get_default_env_dir() == fake_home / ".config" / "agy-telemote"


# --- Ticket 03: cmd_new Hardening & cmd_run Foreground Runner Tests ---

def test_new_rejects_overwrite_existing_slug_without_flag(tmp_path, monkeypatch, capsys):
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)

    env_dir = tmp_path / "environments"
    env_dir.mkdir(parents=True)
    existing_env = env_dir / "existing-agent.env"
    existing_env.write_text("TELEGRAM_BOT_TOKEN=123:ABC\n")

    args = MagicMock()
    args.slug = "existing-agent"
    args.overwrite = False

    with pytest.raises(SystemExit) as exc:
        manage.cmd_new(args)

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "Error: Agent configuration for 'existing-agent' already exists. Use --overwrite to replace." in captured.out


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True))
@patch("manage.run_systemctl")
@patch("manage.ensure_gateway_directory")
def test_new_allows_overwrite_with_flag(mock_ensure, mock_systemctl, mock_token, tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: True)

    env_dir = tmp_path / "environments"
    env_dir.mkdir(parents=True)
    existing_env = env_dir / "existing-agent.env"
    existing_env.write_text("TELEGRAM_BOT_TOKEN=old_token\n")

    proj_dir = tmp_path / "project"
    proj_dir.mkdir()

    args = MagicMock()
    args.slug = "existing-agent"
    args.token = "123:ABC"
    args.project_dir = str(proj_dir)
    args.allowed_users = "123"
    args.model = "flash"
    args.overwrite = True
    args.create_project_dir = False

    manage.cmd_new(args)

    content = existing_env.read_text()
    assert "TELEGRAM_BOT_TOKEN=123:ABC" in content


def test_new_aborts_if_service_active(tmp_path, monkeypatch, capsys):
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)
    monkeypatch.setattr(manage, "get_service_status", lambda slug: "active")

    args = MagicMock()
    args.slug = "active-agent"
    args.overwrite = True

    with pytest.raises(SystemExit) as exc:
        manage.cmd_new(args)

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "Error: Cannot overwrite active agent 'active-agent'. Stop the service first." in captured.out


def test_new_non_interactive_missing_token(tmp_path, monkeypatch, capsys):
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: False)

    args = MagicMock()
    args.slug = "test-agent"
    args.token = None
    args.overwrite = False

    with pytest.raises(SystemExit) as exc:
        manage.cmd_new(args)

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "Error: Missing required argument '--token'." in captured.out


def test_new_non_interactive_missing_project_dir(tmp_path, monkeypatch, capsys):
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: False)

    args = MagicMock()
    args.slug = "test-agent"
    args.token = "123:ABC"
    args.project_dir = None
    args.overwrite = False

    with pytest.raises(SystemExit) as exc:
        manage.cmd_new(args)

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "Error: Missing required argument '--project-dir'." in captured.out


def test_new_non_interactive_missing_allowed_users(tmp_path, monkeypatch, capsys):
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: False)

    args = MagicMock()
    args.slug = "test-agent"
    args.token = "123:ABC"
    args.project_dir = str(tmp_path / "project")
    args.allowed_users = None
    args.overwrite = False

    with pytest.raises(SystemExit) as exc:
        manage.cmd_new(args)

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "Error: Missing required argument '--allowed-users'." in captured.out


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True))
def test_new_project_dir_non_interactive_without_create_flag(mock_token, tmp_path, monkeypatch, capsys):
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: False)

    non_existent = tmp_path / "non_existent_project"
    args = MagicMock()
    args.slug = "test-agent"
    args.token = "123:ABC"
    args.project_dir = str(non_existent)
    args.allowed_users = "123"
    args.create_project_dir = False
    args.overwrite = False

    with pytest.raises(SystemExit) as exc:
        manage.cmd_new(args)

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert f"Error: Target Project directory '{non_existent.resolve()}' does not exist. Use --create-project-dir to create it." in captured.out
    # Ensure .env was NOT created
    assert not (tmp_path / "environments" / "test-agent.env").exists()


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True))
@patch("manage.run_systemctl")
@patch("manage.ensure_gateway_directory")
def test_new_project_dir_non_interactive_with_create_flag(mock_ensure, mock_systemctl, mock_token, tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: True)
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: False)

    non_existent = tmp_path / "new_project_dir"
    args = MagicMock()
    args.slug = "test-agent"
    args.token = "123:ABC"
    args.project_dir = str(non_existent)
    args.allowed_users = "123"
    args.model = "flash"
    args.create_project_dir = True
    args.overwrite = False

    manage.cmd_new(args)

    assert non_existent.is_dir()
    assert (tmp_path / "environments" / "test-agent.env").exists()


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True))
@patch("manage.run_systemctl")
@patch("manage.ensure_gateway_directory")
def test_new_project_dir_interactive_prompt_yes(mock_ensure, mock_systemctl, mock_token, tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: False)
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: True)

    non_existent = tmp_path / "interactive_project"
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")

    args = MagicMock()
    args.slug = "test-agent"
    args.token = "123:ABC"
    args.project_dir = str(non_existent)
    args.allowed_users = "123"
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = False

    manage.cmd_new(args)

    assert non_existent.is_dir()
    assert (tmp_path / "environments" / "test-agent.env").exists()


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True))
def test_new_project_dir_interactive_prompt_no(mock_token, tmp_path, monkeypatch, capsys):
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: True)

    non_existent = tmp_path / "interactive_project_no"
    monkeypatch.setattr("builtins.input", lambda prompt="": "n")

    args = MagicMock()
    args.slug = "test-agent"
    args.token = "123:ABC"
    args.project_dir = str(non_existent)
    args.allowed_users = "123"
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = False

    with pytest.raises(SystemExit) as exc:
        manage.cmd_new(args)

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert f"Error: Target Project directory '{non_existent.resolve()}' does not exist." in captured.out
    assert not (tmp_path / "environments" / "test-agent.env").exists()


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True))
def test_new_project_dir_not_writable(mock_token, tmp_path, monkeypatch, capsys):
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)

    proj_dir = tmp_path / "unwritable_project"
    proj_dir.mkdir()

    # Simulate read-only directory via os.access
    real_access = os.access
    monkeypatch.setattr(os, "access", lambda path, mode: False if mode == os.W_OK and str(path) == str(proj_dir.resolve()) else real_access(path, mode))

    args = MagicMock()
    args.slug = "test-agent"
    args.token = "123:ABC"
    args.project_dir = str(proj_dir)
    args.allowed_users = "123"
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = False

    with pytest.raises(SystemExit) as exc:
        manage.cmd_new(args)

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert f"Error: Target Project directory '{proj_dir.resolve()}' is not writable." in captured.out
    # Transactional safety: .env MUST NOT be written
    assert not (tmp_path / "environments" / "test-agent.env").exists()


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True))
def test_new_creates_gateway_dir_before_writing_env(mock_token, tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: False)

    proj_dir = tmp_path / "project_tx"
    proj_dir.mkdir()

    call_order = []

    def mock_ensure_gateway(p):
        call_order.append("gateway_dir_created")
        assert not (tmp_path / "environments" / "test-agent.env").exists()

    monkeypatch.setattr(manage, "ensure_gateway_directory", mock_ensure_gateway)

    args = MagicMock()
    args.slug = "test-agent"
    args.token = "123:ABC"
    args.project_dir = str(proj_dir)
    args.allowed_users = "123"
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = False

    manage.cmd_new(args)

    assert call_order == ["gateway_dir_created"]
    assert (tmp_path / "environments" / "test-agent.env").exists()


def test_new_validates_token_failure(tmp_path, monkeypatch, capsys):
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)

    args = MagicMock()
    args.slug = "test-agent"
    args.token = "invalid_token_format"
    args.project_dir = str(tmp_path)
    args.allowed_users = "123"
    args.overwrite = False

    with pytest.raises(SystemExit) as exc:
        manage.cmd_new(args)

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "Invalid token format" in captured.out
    assert not (tmp_path / "environments" / "test-agent.env").exists()


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True))
def test_new_validates_allowed_users_failure(mock_token, tmp_path, monkeypatch, capsys):
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)

    args = MagicMock()
    args.slug = "test-agent"
    args.token = "123:ABC"
    args.project_dir = str(tmp_path)
    args.allowed_users = "@username"
    args.overwrite = False

    with pytest.raises(SystemExit) as exc:
        manage.cmd_new(args)

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "not a valid numeric Telegram ID" in captured.out
    assert not (tmp_path / "environments" / "test-agent.env").exists()


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True))
@patch("manage.run_systemctl")
@patch("manage.ensure_systemd_template")
@patch("manage.ensure_gateway_directory")
def test_new_systemd_bypass_when_unavailable(mock_ensure_gw, mock_ensure_tpl, mock_systemctl, mock_token, tmp_path, monkeypatch, capsys):
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: False)

    proj_dir = tmp_path / "project"
    proj_dir.mkdir()

    args = MagicMock()
    args.slug = "test-agent"
    args.token = "123:ABC"
    args.project_dir = str(proj_dir)
    args.allowed_users = "123"
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = False

    manage.cmd_new(args)

    mock_ensure_tpl.assert_called_once_with(tmp_path)
    mock_systemctl.assert_not_called()
    captured = capsys.readouterr()
    assert "systemd is not available; skipping service registration" in captured.out


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True))
@patch("manage.verify_agy_binary", return_value=(False, "agy not found in path"))
@patch("manage.ensure_gateway_directory")
def test_new_verify_agy_binary_warning(mock_ensure, mock_verify_agy, mock_token, tmp_path, monkeypatch, capsys):
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: False)

    proj_dir = tmp_path / "project"
    proj_dir.mkdir()

    args = MagicMock()
    args.slug = "test-agent"
    args.token = "123:ABC"
    args.project_dir = str(proj_dir)
    args.allowed_users = "123"
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = False

    manage.cmd_new(args)

    captured = capsys.readouterr()
    assert "Warning: agy not found in path" in captured.out
    assert (tmp_path / "environments" / "test-agent.env").exists()


# --- cmd_run Tests ---

def test_run_invalid_slug(capsys):
    args = MagicMock()
    args.slug = "invalid slug"

    ret = manage.cmd_run(args)
    assert ret == 1
    captured = capsys.readouterr()
    assert "Error: Invalid slug 'invalid slug'" in captured.out


def test_run_config_not_found(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)

    args = MagicMock()
    args.slug = "nonexistent-agent"

    ret = manage.cmd_run(args)
    assert ret == 1
    captured = capsys.readouterr()
    assert "Error: Configuration for agent 'nonexistent-agent' not found." in captured.out


def test_run_rejects_active_service_without_force(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)

    env_dir = tmp_path / "environments"
    env_dir.mkdir(parents=True)
    (env_dir / "my-agent.env").touch()

    monkeypatch.setattr(manage, "get_service_status", lambda slug: "active")

    args = MagicMock()
    args.slug = "my-agent"
    args.force = False

    ret = manage.cmd_run(args)
    assert ret == 1
    captured = capsys.readouterr()
    assert "Error: Systemd service 'agy-telemote@my-agent' is already active." in captured.out
    assert "Stop the background service first" in captured.out


def test_run_allows_active_service_with_force(tmp_path, monkeypatch):
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)

    env_dir = tmp_path / "environments"
    env_dir.mkdir(parents=True)
    env_file = env_dir / "my-agent.env"
    env_file.touch()

    monkeypatch.setattr(manage, "get_service_status", lambda slug: "active")

    mock_runner = MagicMock()
    args = MagicMock()
    args.slug = "my-agent"
    args.force = True

    ret = manage.cmd_run(args, runner=mock_runner)
    assert ret == 0
    mock_runner.assert_called_once()


def test_run_injects_agy_agent_env(tmp_path, monkeypatch):
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)
    monkeypatch.setattr(manage, "get_service_status", lambda slug: "inactive")

    env_dir = tmp_path / "environments"
    env_dir.mkdir(parents=True)
    env_file = env_dir / "my-agent.env"
    env_file.touch()

    captured_env = {}

    def mock_runner(exe, cmd_args, env):
        captured_env.update(env)

    args = MagicMock()
    args.slug = "my-agent"
    args.force = False

    ret = manage.cmd_run(args, runner=mock_runner)
    assert ret == 0
    assert captured_env.get("AGY_AGENT") == "my-agent"


def test_run_runner_dispatch_command_line(tmp_path, monkeypatch):
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)
    monkeypatch.setattr(manage, "get_service_status", lambda slug: "inactive")

    env_dir = tmp_path / "environments"
    env_dir.mkdir(parents=True)
    env_file = env_dir / "dispatched-agent.env"
    env_file.touch()

    mock_runner = MagicMock()

    args = MagicMock()
    args.slug = "dispatched-agent"
    args.force = False

    ret = manage.cmd_run(args, runner=mock_runner)
    assert ret == 0
    mock_runner.assert_called_once_with(
        sys.executable,
        [sys.executable, "-m", "src.bot", "--env", str(env_file)],
        mock_runner.call_args[0][2],
    )


def test_main_cli_run_dispatch(monkeypatch):
    mock_cmd_run = MagicMock(return_value=0)
    monkeypatch.setattr(manage, "cmd_run", mock_cmd_run)
    monkeypatch.setattr(sys, "argv", ["manage.py", "run", "test-agent", "--force"])

    manage.main()

    mock_cmd_run.assert_called_once()
    called_args = mock_cmd_run.call_args[0][0]
    assert called_args.slug == "test-agent"
    assert called_args.force is True


def test_run_slug_none(capsys):
    args = MagicMock()
    args.slug = None

    ret = manage.cmd_run(args)
    assert ret == 1
    captured = capsys.readouterr()
    assert "Error: Invalid slug 'None'" in captured.out


def test_run_runner_returns_exit_code(tmp_path, monkeypatch):
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)
    monkeypatch.setattr(manage, "get_service_status", lambda slug: "inactive")

    env_dir = tmp_path / "environments"
    env_dir.mkdir(parents=True)
    (env_dir / "my-agent.env").touch()

    args = MagicMock()
    args.slug = "my-agent"
    args.force = False

    ret = manage.cmd_run(args, runner=lambda exe, cmd, env: 42)
    assert ret == 42


def test_run_execvpe_oserror(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)
    monkeypatch.setattr(manage, "get_service_status", lambda slug: "inactive")
    monkeypatch.setattr(os, "execvpe", MagicMock(side_effect=OSError("Exec binary missing")))

    env_dir = tmp_path / "environments"
    env_dir.mkdir(parents=True)
    (env_dir / "my-agent.env").touch()

    args = MagicMock()
    args.slug = "my-agent"
    args.force = False

    ret = manage.cmd_run(args)
    assert ret == 1
    captured = capsys.readouterr()
    assert "Error executing agent 'my-agent': Exec binary missing" in captured.out


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True))
def test_new_gateway_dir_initialization_failure(mock_token, tmp_path, monkeypatch, capsys):
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)
    monkeypatch.setattr(
        manage,
        "ensure_gateway_directory",
        MagicMock(side_effect=RuntimeError("Disk failure initializing .gateway")),
    )

    proj_dir = tmp_path / "project_fail"
    proj_dir.mkdir()

    args = MagicMock()
    args.slug = "test-agent"
    args.token = "123:ABC"
    args.project_dir = str(proj_dir)
    args.allowed_users = "123"
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = False

    with pytest.raises(SystemExit) as exc:
        manage.cmd_new(args)

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "Error: Failed to initialize gateway directory at" in captured.out
    assert "Disk failure initializing .gateway" in captured.out
    assert not (tmp_path / "environments" / "test-agent.env").exists()


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True))
def test_new_project_dir_is_not_a_directory(mock_token, tmp_path, monkeypatch, capsys):
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)

    regular_file = tmp_path / "file_not_dir.txt"
    regular_file.touch()

    args = MagicMock()
    args.slug = "test-agent"
    args.token = "123:ABC"
    args.project_dir = str(regular_file)
    args.allowed_users = "123"
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = False

    with pytest.raises(SystemExit) as exc:
        manage.cmd_new(args)

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert f"Error: Target Project directory '{regular_file.resolve()}' is not a directory." in captured.out
    assert not (tmp_path / "environments" / "test-agent.env").exists()


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True))
def test_new_project_dir_mkdir_exception(mock_token, tmp_path, monkeypatch, capsys):
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: False)

    target_dir = tmp_path / "fail_dir"
    monkeypatch.setattr(Path, "mkdir", MagicMock(side_effect=PermissionError("Permission denied")))

    args = MagicMock()
    args.slug = "test-agent"
    args.token = "123:ABC"
    args.project_dir = str(target_dir)
    args.allowed_users = "123"
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = True

    with pytest.raises(SystemExit) as exc:
        manage.cmd_new(args)

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "Error: Failed to create project directory" in captured.out
    assert not (tmp_path / "environments" / "test-agent.env").exists()


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True))
@patch("manage.ensure_gateway_directory")
def test_new_systemctl_start_called_process_error(mock_ensure, mock_token, tmp_path, monkeypatch, capsys):
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: True)

    def mock_run_systemctl(action, slug, check=True):
        if action == "is-active":
            return MagicMock(returncode=1)
        if action == "enable":
            return MagicMock(returncode=0)
        raise subprocess.CalledProcessError(1, ["systemctl", "start"], stderr="Unit failed to start")

    monkeypatch.setattr(manage, "run_systemctl", mock_run_systemctl)

    proj_dir = tmp_path / "project"
    proj_dir.mkdir()

    args = MagicMock()
    args.slug = "test-agent"
    args.token = "123:ABC"
    args.project_dir = str(proj_dir)
    args.allowed_users = "123"
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = False

    ret = manage.cmd_new(args)
    assert ret == 0

    captured = capsys.readouterr()
    assert "Warning: Failed to enable/start systemd unit: Unit failed to start" in captured.out
    assert (tmp_path / "environments" / "test-agent.env").exists()


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True))
@patch("manage.ensure_gateway_directory")
def test_new_interactive_create_project_dir_flag_skips_prompt(mock_ensure, mock_token, tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: False)
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: True)

    non_existent = tmp_path / "skip_prompt_dir"
    mock_input = MagicMock(side_effect=AssertionError("input() should not be called"))
    monkeypatch.setattr("builtins.input", mock_input)

    args = MagicMock()
    args.slug = "test-agent"
    args.token = "123:ABC"
    args.project_dir = str(non_existent)
    args.allowed_users = "123"
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = True

    ret = manage.cmd_new(args)
    assert ret == 0
    assert non_existent.is_dir()
    mock_input.assert_not_called()


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True))
def test_new_interactive_empty_project_dir_input_declines_creation(mock_token, tmp_path, monkeypatch, capsys):
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: True)

    inputs = iter(["", "n"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(inputs))

    args = MagicMock()
    args.slug = "test-agent"
    args.token = "123:ABC"
    args.project_dir = None
    args.allowed_users = "123"
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = False

    with pytest.raises(SystemExit) as exc:
        manage.cmd_new(args)

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "does not exist" in captured.out


def test_new_interactive_eof_handled(tmp_path, monkeypatch, capsys):
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: True)

    def mock_eof(prompt=""):
        raise EOFError()

    monkeypatch.setattr("builtins.input", mock_eof)

    args = MagicMock()
    args.slug = "test-agent"
    args.token = None
    args.project_dir = None
    args.allowed_users = None
    args.overwrite = False

    with pytest.raises(SystemExit) as exc:
        manage.cmd_new(args)

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "Aborted." in captured.out


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True, bot_username="sample_bot"))
@patch("manage.ensure_gateway_directory")
def test_new_overwrite_existing_user_config_dir(mock_ensure, mock_token, tmp_path, monkeypatch, capsys):
    # BASE_DIR has environments/, but existing config is in USER_HOME_DIR/.config/agy-telemote/
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    user_home = tmp_path / "home"
    monkeypatch.setattr(manage, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: False)

    user_config_dir = user_home / ".config" / "agy-telemote"
    user_config_dir.mkdir(parents=True)
    existing_file = user_config_dir / "user-agent.env"
    existing_file.write_text("TELEGRAM_BOT_TOKEN=old_token\n")

    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()

    args = MagicMock()
    args.slug = "user-agent"
    args.token = "123:ABC"
    args.project_dir = str(proj_dir)
    args.allowed_users = "123"
    args.model = "flash"
    args.overwrite = True
    args.create_project_dir = False

    ret = manage.cmd_new(args)
    assert ret == 0

    assert existing_file.exists()
    content = existing_file.read_text()
    assert "TELEGRAM_BOT_TOKEN=123:ABC" in content
    # Ensure no duplicate was written to BASE_DIR/environments/
    assert not (tmp_path / "environments" / "user-agent.env").exists()
    captured = capsys.readouterr()
    assert "Validated bot token for @sample_bot" in captured.out


def test_get_service_status_generic_exception(monkeypatch):
    monkeypatch.setattr(manage, "is_systemd_available", lambda: True)
    monkeypatch.setattr(
        manage, "run_systemctl", MagicMock(side_effect=subprocess.SubprocessError("Unexpected failure"))
    )

    status = manage.get_service_status("test-agent")
    assert status == "inactive"


def test_find_agent_config_precedence(tmp_path, monkeypatch):
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path / "repo")
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    repo_env = tmp_path / "repo" / "environments"
    repo_env.mkdir(parents=True)
    home_env = tmp_path / "home" / ".config" / "agy-telemote"
    home_env.mkdir(parents=True)

    # When no config exists
    assert manage.find_agent_config("agent-x") is None

    # When only in repo environments
    (repo_env / "agent-x.env").write_text("SRC=repo")
    assert manage.find_agent_config("agent-x") == repo_env / "agent-x.env"

    # When also in user home (~/.config/agy-telemote takes higher precedence)
    (home_env / "agent-x.env").write_text("SRC=home")
    assert manage.find_agent_config("agent-x") == home_env / "agent-x.env"


def test_cmd_list_precedence_user_config_over_repo_environments(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path / "repo")
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "get_service_status", lambda slug: "inactive")

    repo_env = tmp_path / "repo" / "environments"
    repo_env.mkdir(parents=True)
    home_env = tmp_path / "home" / ".config" / "agy-telemote"
    home_env.mkdir(parents=True)

    (repo_env / "agent-x.env").write_text(
        "PROJECT_DIR=/repo/project\nTELEGRAM_BOT_TOKEN=123:REPO\n"
    )
    (home_env / "agent-x.env").write_text(
        "PROJECT_DIR=/home/project\nTELEGRAM_BOT_TOKEN=123:HOME\n"
    )

    args = MagicMock()
    manage.cmd_list(args)

    captured = capsys.readouterr()
    assert "agent-x" in captured.out
    assert "/home/project" in captured.out
    assert "/repo/project" not in captured.out


def test_find_agent_config_evaluates_only_two_canonical_candidates(tmp_path, monkeypatch):
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path / "repo")
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    mock_default_env_dir = MagicMock(side_effect=AssertionError("get_default_env_dir should not be called"))
    monkeypatch.setattr(manage, "get_default_env_dir", mock_default_env_dir)

    repo_env = tmp_path / "repo" / "environments"
    repo_env.mkdir(parents=True)
    home_env = tmp_path / "home" / ".config" / "agy-telemote"
    home_env.mkdir(parents=True)

    # Empty candidates
    assert manage.find_agent_config("nonexistent") is None
    mock_default_env_dir.assert_not_called()

    # Repo candidate only
    (repo_env / "repo-agent.env").write_text("PROJECT_DIR=/repo")
    assert manage.find_agent_config("repo-agent") == repo_env / "repo-agent.env"
    mock_default_env_dir.assert_not_called()

    # Home candidate only
    (home_env / "home-agent.env").write_text("PROJECT_DIR=/home")
    assert manage.find_agent_config("home-agent") == home_env / "home-agent.env"
    mock_default_env_dir.assert_not_called()

    # Both candidates present: Home must take precedence
    (repo_env / "both-agent.env").write_text("PROJECT_DIR=/repo/both")
    (home_env / "both-agent.env").write_text("PROJECT_DIR=/home/both")
    assert manage.find_agent_config("both-agent") == home_env / "both-agent.env"
    mock_default_env_dir.assert_not_called()


def test_cmd_list_scans_only_distinct_directories(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path / "repo")
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "get_service_status", lambda slug: "inactive")

    mock_default_env_dir = MagicMock(side_effect=AssertionError("get_default_env_dir should not be called"))
    monkeypatch.setattr(manage, "get_default_env_dir", mock_default_env_dir)

    repo_env = tmp_path / "repo" / "environments"
    repo_env.mkdir(parents=True)
    home_env = tmp_path / "home" / ".config" / "agy-telemote"
    home_env.mkdir(parents=True)

    (home_env / "agent-home.env").write_text("PROJECT_DIR=/proj/home\nTELEGRAM_BOT_TOKEN=1:A\n")
    (repo_env / "agent-repo.env").write_text("PROJECT_DIR=/proj/repo\nTELEGRAM_BOT_TOKEN=2:B\n")
    (home_env / "agent-shared.env").write_text("PROJECT_DIR=/proj/shared-home\nTELEGRAM_BOT_TOKEN=3:C\n")
    (repo_env / "agent-shared.env").write_text("PROJECT_DIR=/proj/shared-repo\nTELEGRAM_BOT_TOKEN=4:D\n")

    args = MagicMock()
    manage.cmd_list(args)

    mock_default_env_dir.assert_not_called()
    captured = capsys.readouterr()
    assert "agent-home" in captured.out
    assert "/proj/home" in captured.out
    assert "agent-repo" in captured.out
    assert "/proj/repo" in captured.out
    assert "agent-shared" in captured.out
    assert "/proj/shared-home" in captured.out
    assert "/proj/shared-repo" not in captured.out



def test_default_systemd_template_environment_file_precedence():
    content = manage.DEFAULT_SYSTEMD_TEMPLATE
    env_repo = "EnvironmentFile=-@REPO_DIR@/environments/%I.env"
    env_user = "EnvironmentFile=-%h/.config/agy-telemote/%I.env"
    assert env_repo in content
    assert env_user in content
    # In systemd, later directives override earlier ones, so %h/.config/ must come after @REPO_DIR@/environments/
    assert content.index(env_repo) < content.index(env_user)


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True))
@patch("manage.ensure_gateway_directory")
def test_new_non_interactive_model_default(mock_ensure, mock_token, tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: False)
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: False)

    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()

    args = MagicMock()
    args.slug = "default-model-bot"
    args.token = "123:ABC"
    args.project_dir = str(proj_dir)
    args.allowed_users = "123"
    args.model = None  # omitted
    args.overwrite = False
    args.create_project_dir = False

    ret = manage.cmd_new(args)
    assert ret == 0

    env_file = tmp_path / "environments" / "default-model-bot.env"
    assert env_file.exists()
    assert "DEFAULT_MODEL=flash\n" in env_file.read_text()


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True))
def test_new_interactive_mkdir_exception(mock_token, tmp_path, monkeypatch, capsys):
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: True)

    target_dir = tmp_path / "fail_interactive_dir"
    monkeypatch.setattr(Path, "mkdir", MagicMock(side_effect=PermissionError("Permission denied")))
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")

    args = MagicMock()
    args.slug = "test-agent"
    args.token = "123:ABC"
    args.project_dir = str(target_dir)
    args.allowed_users = "123"
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = False

    with pytest.raises(SystemExit) as exc:
        manage.cmd_new(args)

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert f"Error: Failed to create project directory '{target_dir.resolve()}': Permission denied" in captured.out


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True))
@patch("manage.ensure_gateway_directory")
def test_new_systemctl_generic_subprocess_error(mock_ensure, mock_token, tmp_path, monkeypatch, capsys):
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: True)

    monkeypatch.setattr(
        manage, "run_systemctl", MagicMock(side_effect=subprocess.TimeoutExpired(cmd=["systemctl"], timeout=5.0))
    )

    proj_dir = tmp_path / "project"
    proj_dir.mkdir()

    args = MagicMock()
    args.slug = "test-agent"
    args.token = "123:ABC"
    args.project_dir = str(proj_dir)
    args.allowed_users = "123"
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = False

    ret = manage.cmd_new(args)
    assert ret == 0

    captured = capsys.readouterr()
    assert "Warning: Failed to enable/start systemd unit:" in captured.out


# --- Ticket 06: Lifecycle Exit Code Propagation & Credential Permissions ---


def test_lifecycle_exit_code_propagation():
    args = MagicMock()
    args.command = "start"
    args.slug = "test-agent"

    with patch("manage.subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=3)
        ret = manage.cmd_lifecycle(args)
        assert ret == 3


def test_lifecycle_logs_exit_code_propagation():
    args = MagicMock()
    args.command = "logs"
    args.slug = "test-agent"

    with patch("manage.subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=5)
        ret = manage.cmd_lifecycle(args)
        assert ret == 5


def test_main_lifecycle_exits_nonzero_when_systemctl_fails():
    with patch("sys.argv", ["manage.py", "start", "test-agent"]):
        with patch("manage.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=2)
            with pytest.raises(SystemExit) as exc:
                manage.main()
            assert exc.value.code == 2


def test_main_lifecycle_success():
    with patch("sys.argv", ["manage.py", "start", "test-agent"]):
        with patch("manage.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0)
            # Should not raise SystemExit
            manage.main()


def test_lifecycle_file_not_found(capsys):
    args = MagicMock()
    args.command = "start"
    args.slug = "test-agent"

    with patch("manage.subprocess.run", side_effect=FileNotFoundError):
        with pytest.raises(SystemExit) as exc:
            manage.cmd_lifecycle(args)
        assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "Error: systemctl/journalctl not found." in captured.out


def test_cmd_new_file_permissions_and_schema(tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: False)
    monkeypatch.setattr(manage, "validate_token", lambda token: manage.TokenValidationResult(is_valid=True))
    monkeypatch.setattr(manage, "verify_agy_binary", lambda path=None: (True, "OK"))

    proj_dir = tmp_path / "project"
    proj_dir.mkdir()

    args = MagicMock()
    args.slug = "secure-agent"
    args.token = "123:ABC"
    args.project_dir = str(proj_dir)
    args.allowed_users = "987654"
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = False

    ret = manage.cmd_new(args)
    assert ret == 0

    env_file = tmp_path / "environments" / "secure-agent.env"
    assert env_file.is_file()

    # Verify mode is strictly 0600 on POSIX platforms
    if os.name != "nt":
        file_mode = stat.S_IMODE(env_file.stat().st_mode)
        assert file_mode == 0o600

    # Verify complete schema
    content = env_file.read_text(encoding="utf-8")
    lines = [line.strip() for line in content.splitlines() if line.strip()]
    assert "TELEGRAM_BOT_TOKEN=123:ABC" in lines
    assert f"PROJECT_DIR={proj_dir.resolve()}" in lines
    assert "TELEGRAM_ALLOWED_USERS=987654" in lines
    assert "DEFAULT_MODEL=flash" in lines
    assert "ENABLE_VOICE=false" in lines
    assert "LOG_LEVEL=INFO" in lines


def test_cmd_new_overwrite_preserves_0600_permissions(tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: False)
    monkeypatch.setattr(manage, "validate_token", lambda token: manage.TokenValidationResult(is_valid=True))
    monkeypatch.setattr(manage, "verify_agy_binary", lambda path=None: (True, "OK"))

    proj_dir = tmp_path / "project"
    proj_dir.mkdir()

    env_dir = tmp_path / "environments"
    env_dir.mkdir(parents=True)
    env_file = env_dir / "secure-agent.env"
    env_file.write_text("OLD_CONTENT=1")
    os.chmod(env_file, 0o644)
    if os.name != "nt":
        assert stat.S_IMODE(env_file.stat().st_mode) == 0o644

    args = MagicMock()
    args.slug = "secure-agent"
    args.token = "123:ABC"
    args.project_dir = str(proj_dir)
    args.allowed_users = "987654"
    args.model = "flash"
    args.overwrite = True
    args.create_project_dir = False

    ret = manage.cmd_new(args)
    assert ret == 0

    if os.name != "nt":
        assert stat.S_IMODE(env_file.stat().st_mode) == 0o600


def test_write_secure_env_file_error_handling(tmp_path):
    target = tmp_path / "test.env"
    with patch("os.fchmod", side_effect=OSError("chmod failed")):
        with pytest.raises(OSError, match="chmod failed"):
            manage.write_secure_env_file(target, "KEY=VAL\n")


def test_write_secure_env_file_preserves_preexisting_file_on_error(tmp_path):
    target = tmp_path / "test.env"
    target.write_text("ORIGINAL_CONTENT=123\n")
    with patch("os.fchmod", side_effect=OSError("chmod failed")):
        with pytest.raises(OSError, match="chmod failed"):
            manage.write_secure_env_file(target, "NEW_CONTENT=456\n")
    assert target.read_text() == "ORIGINAL_CONTENT=123\n"
    assert list(tmp_path.glob(".*.tmp")) == []


def test_write_secure_env_file_preserves_preexisting_file_on_write_error(tmp_path):
    target = tmp_path / "test.env"
    target.write_text("ORIGINAL_CONTENT=123\n")
    with patch("os.write", side_effect=OSError("Disk full")):
        with pytest.raises(OSError, match="Disk full"):
            manage.write_secure_env_file(target, "NEW_CONTENT=456\n")
    assert target.read_text() == "ORIGINAL_CONTENT=123\n"
    assert list(tmp_path.glob(".*.tmp")) == []


def test_write_secure_env_file_preserves_preexisting_file_on_fsync_error(tmp_path):
    target = tmp_path / "test.env"
    target.write_text("ORIGINAL_CONTENT=123\n")
    with patch("os.fsync", side_effect=OSError("Sync error")):
        with pytest.raises(OSError, match="Sync error"):
            manage.write_secure_env_file(target, "NEW_CONTENT=456\n")
    assert target.read_text() == "ORIGINAL_CONTENT=123\n"
    assert list(tmp_path.glob(".*.tmp")) == []


def test_write_secure_env_file_atomic_success(tmp_path):
    nested_dir = tmp_path / "nested" / "environments"
    target = nested_dir / "my_agent.env"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("OLD=1\n")

    manage.write_secure_env_file(target, "NEW=2\n")

    assert target.read_text() == "NEW=2\n"
    if os.name != "nt":
        assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert list(nested_dir.glob(".*.tmp")) == []


def test_write_secure_env_file_preserves_preexisting_file_on_replace_error(tmp_path):
    target = tmp_path / "test.env"
    target.write_text("ORIGINAL_CONTENT=123\n")
    with patch("os.replace", side_effect=OSError("Atomic replace failed")):
        with pytest.raises(OSError, match="Atomic replace failed"):
            manage.write_secure_env_file(target, "NEW_CONTENT=456\n")
    assert target.read_text() == "ORIGINAL_CONTENT=123\n"
    assert list(tmp_path.glob(".*.tmp")) == []




# --- Ticket 03: Workspace Plugin Attach Engine Core ([ATCH-01], [ATCH-02]) ---


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True, bot_username="AttachBot"))
def test_attach_fresh_workspace_directory(mock_token, tmp_path, monkeypatch):
    """[ATCH-01] Fresh workspace attach provisions plugin assets, .gateway/, and secured env."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    template_dir = repo_dir / "assets" / "plugin-template"
    template_dir.mkdir(parents=True)
    (template_dir / "plugin.json").write_text('{"name": "agy-telemote"}\n')
    (template_dir / "rules").mkdir()
    (template_dir / "rules" / "AGENTS.md").write_text("# Operational Rules\n")
    (template_dir / "skills" / "telemote-ops").mkdir(parents=True)
    (template_dir / "skills" / "telemote-ops" / "SKILL.md").write_text("---\nname: telemote-ops\n---\n")

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    target_dir = tmp_path / "my_project"
    target_dir.mkdir()

    args = MagicMock()
    args.target_dir = str(target_dir)
    args.slug = "my-bot"
    args.token = "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"
    args.allowed_users = "12345678,98765432"
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = False

    ret = manage.cmd_attach(args)
    assert ret == 0

    plugin_dir = target_dir / ".agents" / "plugins" / "agy-telemote"
    assert (plugin_dir / "plugin.json").is_file()
    assert (plugin_dir / "rules" / "AGENTS.md").is_file()
    assert (plugin_dir / "skills" / "telemote-ops" / "SKILL.md").is_file()

    gateway_dir = target_dir / ".gateway"
    assert gateway_dir.is_dir()
    if os.name != "nt":
        assert stat.S_IMODE(gateway_dir.stat().st_mode) == 0o700

    gateway_gitignore = gateway_dir / ".gitignore"
    assert gateway_gitignore.is_file()
    gitignore_text = gateway_gitignore.read_text()
    assert "*.db" in gitignore_text
    assert "uploads" in gitignore_text

    project_gitignore = target_dir / ".gitignore"
    assert project_gitignore.is_file()
    assert ".gateway/" in project_gitignore.read_text()

    project_env = target_dir / ".env"
    assert project_env.is_file()
    if os.name != "nt":
        assert stat.S_IMODE(project_env.stat().st_mode) == 0o600

    env_content = project_env.read_text()
    assert "TELEGRAM_BOT_TOKEN=123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11" in env_content
    assert f"PROJECT_DIR={target_dir.resolve()}" in env_content
    assert "TELEGRAM_ALLOWED_USERS=12345678,98765432" in env_content
    assert "DEFAULT_MODEL=flash" in env_content


def test_attach_idempotent_existing_workspace(tmp_path, monkeypatch, capsys):
    """[ATCH-02] Existing plugin bundle preserves current .env and exits cleanly with 0."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    target_dir = tmp_path / "existing_project"
    target_dir.mkdir()

    plugin_dir = target_dir / ".agents" / "plugins" / "agy-telemote"
    plugin_dir.mkdir(parents=True)
    custom_plugin = plugin_dir / "plugin.json"
    custom_plugin.write_text('{"name": "custom-existing"}\n')

    existing_env = target_dir / ".env"
    original_env_content = (
        "TELEGRAM_BOT_TOKEN=original_token\n"
        f"PROJECT_DIR={target_dir.resolve()}\n"
        "TELEGRAM_ALLOWED_USERS=111,222\n"
        "CUSTOM_VAR=keep_me\n"
    )
    existing_env.write_text(original_env_content)

    args = MagicMock()
    args.target_dir = str(target_dir)
    args.slug = None
    args.token = None
    args.allowed_users = None
    args.model = None
    args.overwrite = False
    args.create_project_dir = False

    ret = manage.cmd_attach(args)
    assert ret == 0

    assert custom_plugin.read_text() == '{"name": "custom-existing"}\n'
    assert existing_env.read_text() == original_env_content

    host_env = manage.get_default_env_dir() / "existing_project.env"
    assert host_env.is_file()
    assert host_env.read_text() == original_env_content
    if os.name != "nt":
        assert stat.S_IMODE(existing_env.stat().st_mode) == 0o600
        assert stat.S_IMODE(host_env.stat().st_mode) == 0o600

    captured = capsys.readouterr()
    assert "already exist" in captured.out or "existing" in captured.out.lower()


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True, bot_username="AttachBot"))
def test_attach_fresh_cli_argv(mock_token, tmp_path, monkeypatch):
    """[ATCH-01] Integration: attach invocation via main() argv parser."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    template_dir = repo_dir / "assets" / "plugin-template"
    template_dir.mkdir(parents=True)
    (template_dir / "plugin.json").write_text('{"name": "agy-telemote"}\n')

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    target_dir = tmp_path / "cli_project"
    target_dir.mkdir()

    cli_argv = [
        "manage.py",
        "attach",
        str(target_dir),
        "--slug",
        "cli-bot",
        "--token",
        "555:DEF",
        "--allowed-users",
        "12345",
    ]
    with patch("sys.argv", cli_argv):
        manage.main()

    plugin_dir = target_dir / ".agents" / "plugins" / "agy-telemote"
    assert (plugin_dir / "plugin.json").is_file()
    assert (target_dir / ".env").is_file()
    assert "TELEGRAM_BOT_TOKEN=555:DEF" in (target_dir / ".env").read_text()


def test_attach_idempotent_cli_argv(tmp_path, monkeypatch):
    """[ATCH-02] Integration: idempotent attach via main() argv parser."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    target_dir = tmp_path / "existing_cli_project"
    target_dir.mkdir()
    plugin_dir = target_dir / ".agents" / "plugins" / "agy-telemote"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.json").write_text('{"name": "already-present"}\n')

    cli_argv = ["manage.py", "attach", str(target_dir)]
    with patch("sys.argv", cli_argv):
        manage.main()

    assert (plugin_dir / "plugin.json").read_text() == '{"name": "already-present"}\n'


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True, bot_username="AttachBot"))
def test_attach_overwrite_replaces_assets_and_env(mock_token, tmp_path, monkeypatch):
    """[ATCH-02] Attaching with --overwrite updates assets and env file."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    template_dir = repo_dir / "assets" / "plugin-template"
    template_dir.mkdir(parents=True)
    (template_dir / "plugin.json").write_text('{"name": "updated-version"}\n')

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    target_dir = tmp_path / "target_overwrite"
    target_dir.mkdir()
    plugin_dir = target_dir / ".agents" / "plugins" / "agy-telemote"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.json").write_text('{"name": "old-version"}\n')
    (target_dir / ".env").write_text("TELEGRAM_BOT_TOKEN=old_token\n")

    args = MagicMock()
    args.target_dir = str(target_dir)
    args.slug = "overwrite-bot"
    args.token = "new_token:123"
    args.allowed_users = "999"
    args.model = "pro"
    args.overwrite = True
    args.create_project_dir = False

    ret = manage.cmd_attach(args)
    assert ret == 0

    assert (plugin_dir / "plugin.json").read_text() == '{"name": "updated-version"}\n'
    assert "TELEGRAM_BOT_TOKEN=new_token:123" in (target_dir / ".env").read_text()
    assert "DEFAULT_MODEL=pro" in (target_dir / ".env").read_text()


def test_attach_missing_token_fails(tmp_path, monkeypatch, capsys):
    """Fresh attach without token exits with error code 1."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    target_dir = tmp_path / "no_token_project"
    target_dir.mkdir()

    args = MagicMock()
    args.target_dir = str(target_dir)
    args.slug = "no-token-bot"
    args.token = None
    args.allowed_users = "123"
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = False

    with pytest.raises(SystemExit) as exc:
        manage.cmd_attach(args)
    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "Missing required argument '--token'" in captured.out
    assert not (target_dir / ".agents").exists()
    assert not (target_dir / ".gateway").exists()
    assert not (target_dir / ".env").exists()


def test_attach_fail_closed_nonexistent_directory(tmp_path, monkeypatch, capsys):
    """[ATCH-03] Fail-closed: non-existent target directory fails without --create-project-dir."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    nonexistent = tmp_path / "does_not_exist"

    args = MagicMock()
    args.target_dir = str(nonexistent)
    args.create_project_dir = False

    with pytest.raises(SystemExit) as exc:
        manage.cmd_attach(args)
    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "does not exist" in captured.out


def test_attach_fail_closed_nonexistent_cli_argv(tmp_path, monkeypatch, capsys):
    """[ATCH-03] Fail-closed integration: non-existent target directory via CLI argv exits 1."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    nonexistent = tmp_path / "cli_nonexistent"
    cli_argv = ["manage.py", "attach", str(nonexistent)]
    with patch("sys.argv", cli_argv):
        with pytest.raises(SystemExit) as exc:
            manage.main()
        assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "does not exist" in captured.out


def test_attach_fail_closed_unreadable_directory(tmp_path, monkeypatch, capsys):
    """[ATCH-03] Fail-closed: unreadable target directory is rejected with exit code 1."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    unreadable_dir = tmp_path / "unreadable"
    unreadable_dir.mkdir()
    try:
        os.chmod(unreadable_dir, 0o000)
        args = MagicMock()
        args.target_dir = str(unreadable_dir)
        args.create_project_dir = False

        with pytest.raises(SystemExit) as exc:
            manage.cmd_attach(args)
        assert exc.value.code == 1
        captured = capsys.readouterr()
        assert "not readable" in captured.out
    finally:
        os.chmod(unreadable_dir, 0o755)


def test_attach_fail_closed_not_a_directory(tmp_path, monkeypatch, capsys):
    """[ATCH-03] Fail-closed: regular file as target path is rejected with exit code 1."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    regular_file = tmp_path / "some_file.txt"
    regular_file.touch()

    args = MagicMock()
    args.target_dir = str(regular_file)
    args.create_project_dir = False

    with pytest.raises(SystemExit) as exc:
        manage.cmd_attach(args)
    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "is not a directory" in captured.out


def test_attach_fail_closed_unwritable_directory(tmp_path, monkeypatch, capsys):
    """[ATCH-03] Fail-closed: unwritable target directory is rejected with exit code 1."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    unwritable_dir = tmp_path / "unwritable"
    unwritable_dir.mkdir()
    try:
        os.chmod(unwritable_dir, 0o555)
        args = MagicMock()
        args.target_dir = str(unwritable_dir)
        args.create_project_dir = False

        with pytest.raises(SystemExit) as exc:
            manage.cmd_attach(args)
        assert exc.value.code == 1
        captured = capsys.readouterr()
        assert "not writable" in captured.out
    finally:
        os.chmod(unwritable_dir, 0o755)


@pytest.mark.parametrize("dangerous_path", ["/", "/etc", "/usr"])
def test_attach_fail_closed_dangerous_system_paths(dangerous_path, tmp_path, monkeypatch, capsys):
    """[ATCH-03] Fail-closed: dangerous system paths are rejected with exit code 1."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    args = MagicMock()
    args.target_dir = dangerous_path
    args.create_project_dir = False

    with pytest.raises(SystemExit) as exc:
        manage.cmd_attach(args)
    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "protected system directory" in captured.out


def test_attach_fail_closed_unsearchable_directory(tmp_path, monkeypatch, capsys):
    """[ATCH-03] Fail-closed: directory without search/traverse permission (X_OK) is rejected."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    unsearchable_dir = tmp_path / "unsearchable"
    unsearchable_dir.mkdir()
    try:
        os.chmod(unsearchable_dir, 0o600)
        args = MagicMock()
        args.target_dir = str(unsearchable_dir)
        args.create_project_dir = False

        with pytest.raises(SystemExit) as exc:
            manage.cmd_attach(args)
        assert exc.value.code == 1
        captured = capsys.readouterr()
        assert "not accessible" in captured.out
    finally:
        os.chmod(unsearchable_dir, 0o755)


@pytest.mark.parametrize("dangerous_subpath", ["/etc/systemd", "/usr/local", "/sys/kernel", "/proc/sys"])
def test_attach_fail_closed_dangerous_system_subdirectories(dangerous_subpath, tmp_path, monkeypatch, capsys):
    """[ATCH-03] Fail-closed: subdirectories of protected system roots are rejected."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    args = MagicMock()
    args.target_dir = dangerous_subpath
    args.create_project_dir = False

    with pytest.raises(SystemExit) as exc:
        manage.cmd_attach(args)
    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "protected system directory" in captured.out


def test_attach_fail_closed_symlink_to_dangerous_path(tmp_path, monkeypatch, capsys):
    """[ATCH-03] Fail-closed: symlink pointing to protected system directory is rejected."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    symlink_dir = tmp_path / "symlink_to_etc"
    os.symlink("/etc", str(symlink_dir))

    args = MagicMock()
    args.target_dir = str(symlink_dir)
    args.create_project_dir = False

    with pytest.raises(SystemExit) as exc:
        manage.cmd_attach(args)
    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "protected system directory" in captured.out


def test_attach_fail_closed_symlink_to_file(tmp_path, monkeypatch, capsys):
    """[ATCH-03] Fail-closed: symlink pointing to regular file is rejected as non-directory."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    reg_file = tmp_path / "target.txt"
    reg_file.touch()
    symlink_file = tmp_path / "symlink_to_file"
    os.symlink(str(reg_file), str(symlink_file))

    args = MagicMock()
    args.target_dir = str(symlink_file)
    args.create_project_dir = False

    with pytest.raises(SystemExit) as exc:
        manage.cmd_attach(args)
    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "is not a directory" in captured.out


@pytest.mark.parametrize("whitespace_dir", ["   ", "\t  \n  "])
def test_attach_fail_closed_whitespace_target_dir(whitespace_dir, tmp_path, monkeypatch, capsys):
    """[ATCH-03] Fail-closed: whitespace-only target directory is rejected as missing argument."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    args = MagicMock()
    args.target_dir = whitespace_dir
    args.create_project_dir = False

    with pytest.raises(SystemExit) as exc:
        manage.cmd_attach(args)
    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "Missing required argument 'target_dir'" in captured.out


def test_attach_fail_closed_unwritable_directory_with_create_flag(tmp_path, monkeypatch, capsys):
    """[ATCH-03] Fail-closed: unwritable existing directory fails even with --create-project-dir."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    unwritable_dir = tmp_path / "unwritable_with_flag"
    unwritable_dir.mkdir()
    try:
        os.chmod(unwritable_dir, 0o555)
        args = MagicMock()
        args.target_dir = str(unwritable_dir)
        args.create_project_dir = True

        with pytest.raises(SystemExit) as exc:
            manage.cmd_attach(args)
        assert exc.value.code == 1
        captured = capsys.readouterr()
        assert "not writable" in captured.out
    finally:
        os.chmod(unwritable_dir, 0o755)


def test_attach_fail_closed_unreadable_directory_with_create_flag(tmp_path, monkeypatch, capsys):
    """[ATCH-03] Fail-closed: unreadable existing directory fails even with --create-project-dir."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    unreadable_dir = tmp_path / "unreadable_with_flag"
    unreadable_dir.mkdir()
    try:
        os.chmod(unreadable_dir, 0o000)
        args = MagicMock()
        args.target_dir = str(unreadable_dir)
        args.create_project_dir = True

        with pytest.raises(SystemExit) as exc:
            manage.cmd_attach(args)
        assert exc.value.code == 1
        captured = capsys.readouterr()
        assert "not readable" in captured.out
    finally:
        os.chmod(unreadable_dir, 0o755)


@pytest.mark.parametrize("dangerous_path", ["/", "/etc", "/usr"])
def test_attach_fail_closed_dangerous_system_paths_with_create_flag(dangerous_path, tmp_path, monkeypatch, capsys):
    """[ATCH-03] Fail-closed: dangerous system paths rejected even when --create-project-dir is passed."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    args = MagicMock()
    args.target_dir = dangerous_path
    args.create_project_dir = True

    with pytest.raises(SystemExit) as exc:
        manage.cmd_attach(args)
    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "protected system directory" in captured.out


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True, bot_username="AttachBot"))
def test_attach_creates_directory_when_flag_passed(mock_token, tmp_path, monkeypatch):
    """Target directory is created when --create-project-dir is specified."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    template_dir = repo_dir / "assets" / "plugin-template"
    template_dir.mkdir(parents=True)
    (template_dir / "plugin.json").write_text('{"name": "agy-telemote"}\n')

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    new_dir = tmp_path / "new_created_dir"
    assert not new_dir.exists()

    args = MagicMock()
    args.target_dir = str(new_dir)
    args.slug = "created-bot"
    args.token = "123:ABC"
    args.allowed_users = "12345"
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = True

    ret = manage.cmd_attach(args)
    assert ret == 0
    assert new_dir.is_dir()
    assert (new_dir / ".agents" / "plugins" / "agy-telemote" / "plugin.json").is_file()


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=False, error="Invalid bot token"))
def test_attach_invalid_token_does_not_mutate_filesystem(mock_token, tmp_path, monkeypatch, capsys):
    """Validation failure on invalid bot token aborts without writing any assets."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    template_dir = repo_dir / "assets" / "plugin-template"
    template_dir.mkdir(parents=True)
    (template_dir / "plugin.json").write_text('{"name": "agy-telemote"}\n')

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    target_dir = tmp_path / "invalid_token_project"
    target_dir.mkdir()

    args = MagicMock()
    args.target_dir = str(target_dir)
    args.slug = "fail-bot"
    args.token = "bad:token"
    args.allowed_users = "123"
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = False

    with pytest.raises(SystemExit) as exc:
        manage.cmd_attach(args)
    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "Invalid bot token" in captured.out

    assert not (target_dir / ".agents").exists()
    assert not (target_dir / ".gateway").exists()
    assert not (target_dir / ".env").exists()


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True, bot_username="AttachBot"))
def test_attach_invalid_allowed_users_does_not_mutate_filesystem(mock_token, tmp_path, monkeypatch, capsys):
    """Non-numeric allowed-users rejection aborts before filesystem mutations."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    template_dir = repo_dir / "assets" / "plugin-template"
    template_dir.mkdir(parents=True)
    (template_dir / "plugin.json").write_text('{"name": "agy-telemote"}\n')

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    target_dir = tmp_path / "invalid_users_project"
    target_dir.mkdir()

    args = MagicMock()
    args.target_dir = str(target_dir)
    args.slug = "users-bot"
    args.token = "123:ABC"
    args.allowed_users = "not-a-number"
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = False

    with pytest.raises(SystemExit) as exc:
        manage.cmd_attach(args)
    assert exc.value.code == 1

    assert not (target_dir / ".agents").exists()
    assert not (target_dir / ".gateway").exists()
    assert not (target_dir / ".env").exists()


def test_attach_invalid_slug_does_not_mutate_filesystem(tmp_path, monkeypatch, capsys):
    """Invalid slug pattern aborts before copying plugin assets."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    target_dir = tmp_path / "invalid_slug_project"
    target_dir.mkdir()

    args = MagicMock()
    args.target_dir = str(target_dir)
    args.slug = "invalid slug with spaces!"
    args.token = "123:ABC"
    args.allowed_users = "12345"
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = False

    with pytest.raises(SystemExit) as exc:
        manage.cmd_attach(args)
    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "Invalid slug" in captured.out

    assert not (target_dir / ".agents").exists()
    assert not (target_dir / ".gateway").exists()


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True, bot_username="AttachBot"))
def test_attach_existing_gateway_gitignore_appends_all_missing_patterns(mock_token, tmp_path, monkeypatch):
    """Existing .gateway/.gitignore is preserved and updated with missing sqlite and uploads patterns."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    template_dir = repo_dir / "assets" / "plugin-template"
    template_dir.mkdir(parents=True)
    (template_dir / "plugin.json").write_text('{"name": "agy-telemote"}\n')

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    target_dir = tmp_path / "existing_gw_project"
    target_dir.mkdir()
    gw_dir = target_dir / ".gateway"
    gw_dir.mkdir()
    gw_gi = gw_dir / ".gitignore"
    gw_gi.write_text("custom_secret.key\n*.db\n")

    args = MagicMock()
    args.target_dir = str(target_dir)
    args.slug = "gw-bot"
    args.token = "123:ABC"
    args.allowed_users = "12345"
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = False

    ret = manage.cmd_attach(args)
    assert ret == 0

    gi_text = gw_gi.read_text()
    assert "custom_secret.key" in gi_text
    assert "*.db" in gi_text
    assert "*.db-wal" in gi_text
    assert "*.db-shm" in gi_text
    assert "uploads/" in gi_text

    if os.name != "nt":
        assert stat.S_IMODE(gw_dir.stat().st_mode) == 0o700
        uploads_dir = gw_dir / "uploads"
        assert uploads_dir.is_dir()
        assert stat.S_IMODE(uploads_dir.stat().st_mode) == 0o700


def test_attach_secures_existing_env_permissions(tmp_path, monkeypatch):
    """Attaching to existing workspace ensures .env file mode is restricted to 0600."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    target_dir = tmp_path / "unsecured_project"
    target_dir.mkdir()
    plugin_dir = target_dir / ".agents" / "plugins" / "agy-telemote"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.json").write_text('{"name": "agy-telemote"}\n')

    env_file = target_dir / ".env"
    env_file.write_text("TELEGRAM_BOT_TOKEN=token123\nPROJECT_DIR=" + str(target_dir) + "\nTELEGRAM_ALLOWED_USERS=123\n")
    if os.name != "nt":
        os.chmod(env_file, 0o644)

    args = MagicMock()
    args.target_dir = str(target_dir)
    args.slug = "secure-bot"
    args.token = None
    args.allowed_users = None
    args.model = None
    args.overwrite = False
    args.create_project_dir = False

    ret = manage.cmd_attach(args)
    assert ret == 0

    if os.name != "nt":
        assert stat.S_IMODE(env_file.stat().st_mode) == 0o600


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True, bot_username="AttachBot"))
def test_attach_existing_plugin_assets_without_env_provisions_env(mock_token, tmp_path, monkeypatch):
    """Workspace with pre-existing plugin bundle gets .env configured when credentials supplied."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    template_dir = repo_dir / "assets" / "plugin-template"
    template_dir.mkdir(parents=True)
    (template_dir / "plugin.json").write_text('{"name": "bundled"}\n')

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    target_dir = tmp_path / "prebundled_project"
    target_dir.mkdir()
    plugin_dir = target_dir / ".agents" / "plugins" / "agy-telemote"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.json").write_text('{"name": "already-committed"}\n')

    args = MagicMock()
    args.target_dir = str(target_dir)
    args.slug = "prebundled-bot"
    args.token = "123:TOKEN"
    args.allowed_users = "999"
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = False

    ret = manage.cmd_attach(args)
    assert ret == 0

    assert (plugin_dir / "plugin.json").read_text() == '{"name": "already-committed"}\n'
    assert (target_dir / ".env").is_file()
    assert "TELEGRAM_BOT_TOKEN=123:TOKEN" in (target_dir / ".env").read_text()
    host_env = manage.get_default_env_dir() / "prebundled-bot.env"
    assert host_env.is_file()


# =====================================================================
# Teardown & Data Purge Subcommand Tests (Ticket 08: LIFE-02, LIFE-03)
# =====================================================================

@patch("manage.run_systemctl")
def test_cmd_teardown_life_02_clean_teardown_without_orphan_services(mock_systemctl, tmp_path, monkeypatch, capsys):
    """[LIFE-02] Clean teardown stops/disables service, removes unit file and plugin dir, and verifies no child runners."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    user_home = tmp_path / "home"
    user_home.mkdir()

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(manage, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: True)

    slug = "agent-alpha"

    target_project = tmp_path / "my_project"
    target_project.mkdir()
    plugin_dir = target_project / ".agents" / "plugins" / "agy-telemote"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.json").write_text('{"name": "agy-telemote"}')

    systemd_user_dir = user_home / ".config" / "systemd" / "user"
    systemd_user_dir.mkdir(parents=True)
    unit_file = systemd_user_dir / "agy-telemote@.service"
    unit_file.write_text("[Unit]\nDescription=Template\n")

    env_dir = repo_dir / "environments"
    env_dir.mkdir()
    env_file = env_dir / f"{slug}.env"
    env_file.write_text(f"PROJECT_DIR={target_project}\nTELEGRAM_BOT_TOKEN=123:ABC\n")

    args = MagicMock()
    args.slug = slug
    args.non_interactive = True
    args.purge_data = False
    args.project_dir = None

    ret = manage.cmd_teardown(args)
    assert ret == 0

    assert mock_systemctl.call_count >= 2
    mock_systemctl.assert_any_call("stop", slug, check=False)
    mock_systemctl.assert_any_call("disable", slug, check=False)
    assert not unit_file.exists()
    assert not plugin_dir.exists()
    assert not env_file.exists()

    captured = capsys.readouterr()
    assert f"Verified no child runner processes remain running for '{slug}'." in captured.out


@patch("manage.run_systemctl")
def test_cmd_teardown_preserves_template_unit_when_other_agents_exist(mock_systemctl, tmp_path, monkeypatch):
    """Template unit agy-telemote@.service is preserved if another configured agent remains."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    user_home = tmp_path / "home"
    user_home.mkdir()

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(manage, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: True)

    systemd_user_dir = user_home / ".config" / "systemd" / "user"
    systemd_user_dir.mkdir(parents=True)
    template_unit = systemd_user_dir / "agy-telemote@.service"
    template_unit.write_text("[Unit]\nDescription=Template\n")

    env_dir = repo_dir / "environments"
    env_dir.mkdir()
    (env_dir / "agent-one.env").write_text("PROJECT_DIR=/tmp/one\n")
    (env_dir / "agent-two.env").write_text("PROJECT_DIR=/tmp/two\n")

    args = MagicMock()
    args.slug = "agent-one"
    args.non_interactive = True
    args.purge_data = False
    args.project_dir = str(tmp_path / "one")

    ret1 = manage.cmd_teardown(args)
    assert ret1 == 0
    assert not (env_dir / "agent-one.env").exists()
    assert (env_dir / "agent-two.env").exists()
    assert template_unit.exists()

    args.slug = "agent-two"
    args.project_dir = str(tmp_path / "two")
    ret2 = manage.cmd_teardown(args)
    assert ret2 == 0
    assert not (env_dir / "agent-two.env").exists()
    assert not template_unit.exists()


@patch("manage.run_systemctl")
def test_cmd_teardown_life_02_removes_instance_unit_file(mock_systemctl, tmp_path, monkeypatch):
    """[LIFE-02] If an instance-specific unit file agy-telemote@<slug>.service exists, it is removed."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    user_home = tmp_path / "home"
    user_home.mkdir()

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(manage, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: True)

    slug = "instance-agent"
    target_project = tmp_path / "inst_project"
    target_project.mkdir()
    plugin_dir = target_project / ".agents" / "plugins" / "agy-telemote"
    plugin_dir.mkdir(parents=True)

    systemd_user_dir = user_home / ".config" / "systemd" / "user"
    systemd_user_dir.mkdir(parents=True)
    inst_unit_file = systemd_user_dir / f"agy-telemote@{slug}.service"
    inst_unit_file.write_text("[Unit]\nDescription=Instance Unit\n")

    args = MagicMock()
    args.slug = slug
    args.non_interactive = True
    args.purge_data = False
    args.project_dir = str(target_project)

    ret = manage.cmd_teardown(args)
    assert ret == 0
    assert not inst_unit_file.exists()
    assert not plugin_dir.exists()


@patch("manage.run_systemctl")
def test_cmd_teardown_life_03_purge_data_flag(mock_systemctl, tmp_path, monkeypatch):
    """[LIFE-03] --purge-data permanently removes .gateway/state.db and uploaded artifacts."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    user_home = tmp_path / "home"
    user_home.mkdir()

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(manage, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: False)

    slug = "data-purge-agent"
    target_project = tmp_path / "data_project"
    target_project.mkdir()
    plugin_dir = target_project / ".agents" / "plugins" / "agy-telemote"
    plugin_dir.mkdir(parents=True)

    gw_dir = target_project / ".gateway"
    gw_dir.mkdir()
    db_file = gw_dir / "state.db"
    db_file.write_text("sqlite dummy data")
    wal_file = gw_dir / "state.db-wal"
    wal_file.write_text("wal data")
    shm_file = gw_dir / "state.db-shm"
    shm_file.write_text("shm data")

    uploads_dir = gw_dir / "uploads"
    uploads_dir.mkdir()
    artifact_file = uploads_dir / "image.png"
    artifact_file.write_bytes(b"\x89PNG\r\n\x1a\n")

    env_dir = repo_dir / "environments"
    env_dir.mkdir()
    (env_dir / f"{slug}.env").write_text(f"PROJECT_DIR={target_project}\n")

    args = MagicMock()
    args.slug = slug
    args.non_interactive = True
    args.purge_data = True
    args.project_dir = None

    ret = manage.cmd_teardown(args)
    assert ret == 0

    assert not db_file.exists()
    assert not wal_file.exists()
    assert not shm_file.exists()
    assert not uploads_dir.exists()
    assert not artifact_file.exists()
    assert not plugin_dir.exists()


@patch("manage.run_systemctl")
def test_cmd_teardown_purges_uploads_symlink(mock_systemctl, tmp_path, monkeypatch):
    """--purge-data removes uploads symlink without deleting external target contents."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    user_home = tmp_path / "home"
    user_home.mkdir()

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(manage, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: False)

    target_project = tmp_path / "symlink_uploads_proj"
    target_project.mkdir()
    gw_dir = target_project / ".gateway"
    gw_dir.mkdir()

    real_uploads = tmp_path / "external_uploads"
    real_uploads.mkdir()
    (real_uploads / "external_file.txt").write_text("external")

    symlink_uploads = gw_dir / "uploads"
    symlink_uploads.symlink_to(real_uploads, target_is_directory=True)

    args = MagicMock()
    args.slug = "uploads-slug"
    args.non_interactive = True
    args.purge_data = True
    args.project_dir = str(target_project)

    ret = manage.cmd_teardown(args)
    assert ret == 0
    assert not symlink_uploads.exists()
    assert (real_uploads / "external_file.txt").exists()


@patch("manage.run_systemctl")
def test_cmd_teardown_without_purge_data_preserves_state(mock_systemctl, tmp_path, monkeypatch):
    """Teardown without --purge-data preserves .gateway/state.db and uploaded artifacts."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    user_home = tmp_path / "home"
    user_home.mkdir()

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(manage, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: False)

    slug = "preserve-agent"
    target_project = tmp_path / "preserve_project"
    target_project.mkdir()

    gw_dir = target_project / ".gateway"
    gw_dir.mkdir()
    db_file = gw_dir / "state.db"
    db_file.write_text("sqlite dummy data")
    uploads_dir = gw_dir / "uploads"
    uploads_dir.mkdir()
    uploaded_file = uploads_dir / "important_report.pdf"
    uploaded_file.write_text("pdf dummy data")

    args = MagicMock()
    args.slug = slug
    args.non_interactive = True
    args.purge_data = False
    args.project_dir = str(target_project)

    ret = manage.cmd_teardown(args)
    assert ret == 0

    assert db_file.exists()
    assert uploaded_file.exists()


@patch("manage.run_systemctl")
def test_cmd_teardown_removes_plugin_symlink(mock_systemctl, tmp_path, monkeypatch):
    """Teardown cleanly unlinks symlinked plugin directory while preserving original source."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    user_home = tmp_path / "home"
    user_home.mkdir()

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(manage, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: False)

    slug = "symlink-agent"
    target_project = tmp_path / "symlink_project"
    target_project.mkdir()
    plugins_parent = target_project / ".agents" / "plugins"
    plugins_parent.mkdir(parents=True)

    shared_plugin_source = tmp_path / "shared_plugin_assets"
    shared_plugin_source.mkdir()
    (shared_plugin_source / "plugin.json").write_text('{"name": "shared"}')

    symlink_target = plugins_parent / "agy-telemote"
    symlink_target.symlink_to(shared_plugin_source, target_is_directory=True)
    assert symlink_target.is_symlink()

    args = MagicMock()
    args.slug = slug
    args.non_interactive = True
    args.purge_data = False
    args.project_dir = str(target_project)

    ret = manage.cmd_teardown(args)
    assert ret == 0

    assert not symlink_target.exists()
    assert (shared_plugin_source / "plugin.json").exists()


def test_cmd_teardown_dangerous_project_path_rejected(capsys):
    """Teardown rejects protected system paths without mutating system directories."""
    args = MagicMock()
    args.slug = "safe-slug"
    args.non_interactive = True
    args.purge_data = False
    args.project_dir = "/etc"

    ret = manage.cmd_teardown(args)
    assert ret == 1
    captured = capsys.readouterr()
    assert "protected system directory" in captured.out


def test_cmd_teardown_invalid_slug(capsys):
    """Teardown rejects invalid slug with exit code 1."""
    args = MagicMock()
    args.slug = "invalid slug!"
    with pytest.raises(SystemExit) as exc:
        manage.cmd_teardown(args)
    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "Invalid slug" in captured.out


def test_cmd_teardown_interactive_abort(monkeypatch, capsys):
    """Interactive mode prompts for confirmation and aborts if user says no."""
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt: "n")

    args = MagicMock()
    args.slug = "abort-agent"
    args.non_interactive = False
    args.purge_data = False

    ret = manage.cmd_teardown(args)
    assert ret == 0
    captured = capsys.readouterr()
    assert "Teardown aborted." in captured.out


@patch("manage.run_systemctl")
def test_cmd_teardown_runner_process_verification_clean(mock_systemctl, tmp_path, monkeypatch):
    """cmd_teardown completes cleanly when no orphan runners remain."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    user_home = tmp_path / "home"
    user_home.mkdir()

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(manage, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: False)

    args = MagicMock()
    args.slug = "runner-agent"
    args.non_interactive = True
    args.purge_data = False
    args.project_dir = str(tmp_path / "runner_proj")

    with patch("psutil.process_iter", return_value=[]):
        ret = manage.cmd_teardown(args)
    assert ret == 0


@patch("manage.run_systemctl")
def test_cmd_teardown_runner_process_failure_returns_nonzero(mock_systemctl, tmp_path, monkeypatch, capsys):
    """cmd_teardown returns 1 and preserves env config when child runners fail to terminate."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    user_home = tmp_path / "home"
    user_home.mkdir()

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(manage, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: False)

    target_project = tmp_path / "stuck_project"
    target_project.mkdir()

    env_dir = repo_dir / "environments"
    env_dir.mkdir()
    env_file = env_dir / "stuck-agent.env"
    env_file.write_text(f"PROJECT_DIR={target_project}\n")

    mock_proc = MagicMock()
    mock_proc.pid = 8888
    mock_proc.is_running.return_value = True
    mock_proc.status.return_value = "running"
    mock_proc.cmdline.return_value = ["python", "-m", "src.bot", "stuck-agent"]
    mock_proc.children.return_value = []

    with patch("psutil.process_iter", return_value=[mock_proc]):
        with patch("psutil.wait_procs", return_value=([], [mock_proc])):
            args = MagicMock()
            args.slug = "stuck-agent"
            args.non_interactive = True
            args.purge_data = False
            args.project_dir = str(target_project)

            ret = manage.cmd_teardown(args)

    assert ret == 1
    assert env_file.exists()
    captured = capsys.readouterr()
    assert "Child runner process(es) still running" in captured.out


def test_verify_no_runner_processes_terminates_and_waits():
    """verify_no_runner_processes signals runner processes and child trees to exit."""
    mock_child = MagicMock()
    mock_child.pid = 1002
    mock_child.is_running.return_value = True
    mock_child.status.return_value = "running"
    mock_child.cmdline.return_value = ["agy", "subtask"]
    mock_child.children.return_value = []

    mock_proc = MagicMock()
    mock_proc.pid = 1001
    mock_proc.is_running.return_value = True
    mock_proc.status.return_value = "running"
    mock_proc.cmdline.return_value = ["python", "-m", "src.bot", "active-agent"]
    mock_proc.children.return_value = [mock_child]

    calls = {"iter_count": 0}

    def fake_process_iter(attrs=None):
        calls["iter_count"] += 1
        if calls["iter_count"] == 1:
            return [mock_proc]
        return []

    with patch("psutil.process_iter", side_effect=fake_process_iter):
        with patch("psutil.wait_procs", return_value=([mock_child, mock_proc], [])):
            result = manage.verify_no_runner_processes("active-agent")

    assert result is True
    mock_proc.terminate.assert_called_once()
    mock_child.terminate.assert_called_once()


def test_cmd_teardown_main_cli_dispatch(tmp_path, monkeypatch):
    """CLI parser registers and invokes teardown subcommand."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    user_home = tmp_path / "home"
    user_home.mkdir()

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(manage, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: False)

    called_args = []

    def mock_teardown(args):
        called_args.append(args)
        return 0

    monkeypatch.setattr(manage, "cmd_teardown", mock_teardown)
    monkeypatch.setattr(sys, "argv", ["manage.py", "teardown", "cli-agent", "--non-interactive", "--purge-data"])

    manage.main()

    assert len(called_args) == 1
    assert called_args[0].slug == "cli-agent"
    assert called_args[0].non_interactive is True
    assert called_args[0].purge_data is True



# --- Ticket 07: Deterministic Update Lifecycle Subcommand Tests ---


def test_cmd_update_lifecycle_git_checkout_and_service_restart(tmp_path, monkeypatch):
    """[LIFE-01]: Update pulls git, upgrades pip requirements, runs migrations, and restarts service."""
    import sqlite3

    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / ".git").mkdir()
    (repo_dir / "requirements.txt").write_text("httpx>=0.28.0\n")
    (repo_dir / "migrations").mkdir()
    (repo_dir / "migrations" / "001_initial.sql").write_text("CREATE TABLE dummy (id INTEGER PRIMARY KEY);\n")

    project_dir = tmp_path / "workspace"
    project_dir.mkdir()

    env_dir = tmp_path / "home" / ".config" / "agy-telemote"
    env_dir.mkdir(parents=True)
    env_file = env_dir / "alpha-bot.env"
    env_file.write_text(f"PROJECT_DIR={project_dir}\n")

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(manage.config, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    executed_cmds = []

    def fake_subprocess_run(cmd, *args, **kwargs):
        executed_cmds.append((cmd, kwargs))
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        return mock_proc

    monkeypatch.setattr(manage.subprocess, "run", fake_subprocess_run)

    update_args = MagicMock()
    update_args.slug = "alpha-bot"

    ret = manage.cmd_update(update_args)
    assert ret == 0

    assert len(executed_cmds) == 3
    assert executed_cmds[0][0] == ["git", "pull"]
    assert executed_cmds[0][1].get("cwd") == str(repo_dir)

    assert executed_cmds[1][0] == [sys.executable, "-m", "pip", "install", "--upgrade", "-r", "requirements.txt"]
    assert executed_cmds[1][1].get("cwd") == str(repo_dir)

    assert executed_cmds[2][0] == ["systemctl", "--user", "restart", "agy-telemote@alpha-bot"]

    state_db = project_dir / ".gateway" / "state.db"
    assert state_db.is_file()
    with sqlite3.connect(state_db) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='schema_migrations'")
        assert cursor.fetchone() is not None
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='dummy'")
        assert cursor.fetchone() is not None


def test_cmd_update_skips_git_pull_when_not_in_git_checkout(tmp_path, monkeypatch):
    """Update skips git pull if directory is not a git repository checkout."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "requirements.txt").write_text("httpx>=0.28.0\n")

    project_dir = tmp_path / "workspace"
    project_dir.mkdir()

    env_dir = tmp_path / "home" / ".config" / "agy-telemote"
    env_dir.mkdir(parents=True)
    env_file = env_dir / "beta-bot.env"
    env_file.write_text(f"PROJECT_DIR={project_dir}\n")

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(manage.config, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    executed_cmds = []

    def fake_subprocess_run(cmd, *args, **kwargs):
        executed_cmds.append((cmd, kwargs))
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        return mock_proc

    monkeypatch.setattr(manage.subprocess, "run", fake_subprocess_run)

    update_args = MagicMock()
    update_args.slug = "beta-bot"

    ret = manage.cmd_update(update_args)
    assert ret == 0

    assert len(executed_cmds) == 2
    assert executed_cmds[0][0] == [sys.executable, "-m", "pip", "install", "--upgrade", "-r", "requirements.txt"]
    assert executed_cmds[1][0] == ["systemctl", "--user", "restart", "agy-telemote@beta-bot"]


def test_cmd_update_invalid_slug(capsys):
    """Update aborts with exit code 1 on invalid slug."""
    args = MagicMock()
    args.slug = "invalid/slug!"

    ret = manage.cmd_update(args)
    assert ret == 1
    captured = capsys.readouterr()
    assert "Error: Invalid slug 'invalid/slug!'" in captured.out


def test_cmd_update_git_pull_failure_stops_pipeline(tmp_path, monkeypatch):
    """Subprocess failure in git pull immediately halts update without pip or restart."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / ".git").mkdir()

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)

    executed_cmds = []

    def fake_subprocess_run(cmd, *args, **kwargs):
        executed_cmds.append(cmd)
        mock_proc = MagicMock()
        mock_proc.returncode = 128
        return mock_proc

    monkeypatch.setattr(manage.subprocess, "run", fake_subprocess_run)

    args = MagicMock()
    args.slug = "failing-bot"

    ret = manage.cmd_update(args)
    assert ret == 128
    assert len(executed_cmds) == 1
    assert executed_cmds[0] == ["git", "pull"]


def test_cmd_update_pip_failure_stops_pipeline(tmp_path, monkeypatch):
    """Subprocess failure in pip install immediately halts update before migrations and restart."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / ".git").mkdir()

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)

    executed_cmds = []

    def fake_subprocess_run(cmd, *args, **kwargs):
        executed_cmds.append(cmd)
        mock_proc = MagicMock()
        if cmd == ["git", "pull"]:
            mock_proc.returncode = 0
        else:
            mock_proc.returncode = 1
        return mock_proc

    monkeypatch.setattr(manage.subprocess, "run", fake_subprocess_run)

    args = MagicMock()
    args.slug = "failing-bot"

    ret = manage.cmd_update(args)
    assert ret == 1
    assert len(executed_cmds) == 2
    assert executed_cmds[0] == ["git", "pull"]
    assert executed_cmds[1] == [sys.executable, "-m", "pip", "install", "--upgrade", "-r", "requirements.txt"]


def test_cmd_update_without_slug_restarts_active_services(tmp_path, monkeypatch):
    """Update without --slug restarts active configured agents."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "requirements.txt").touch()

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    env_dir = tmp_path / "home" / ".config" / "agy-telemote"
    env_dir.mkdir(parents=True)
    (env_dir / "active-agent.env").write_text("PROJECT_DIR=" + str(tmp_path / "active") + "\n")
    (env_dir / "inactive-agent.env").write_text("PROJECT_DIR=" + str(tmp_path / "inactive") + "\n")

    executed_cmds = []

    def fake_subprocess_run(cmd, *args, **kwargs):
        executed_cmds.append(cmd)
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        return mock_proc

    monkeypatch.setattr(manage.subprocess, "run", fake_subprocess_run)
    monkeypatch.setattr(manage, "get_service_status", lambda slug: "active" if slug == "active-agent" else "inactive")

    args = MagicMock()
    args.slug = None

    ret = manage.cmd_update(args)
    assert ret == 0

    assert ["systemctl", "--user", "restart", "agy-telemote@active-agent"] in executed_cmds
    assert ["systemctl", "--user", "restart", "agy-telemote@inactive-agent"] not in executed_cmds


def test_cmd_update_main_argparse(monkeypatch):
    """manage.main() routes 'update' subcommand to cmd_update."""
    mock_cmd_update = MagicMock(return_value=0)
    monkeypatch.setattr(manage, "cmd_update", mock_cmd_update)

    with patch("sys.argv", ["manage.py", "update", "--slug", "cli-bot"]):
        manage.main()

    mock_cmd_update.assert_called_once()
    called_args = mock_cmd_update.call_args[0][0]
    assert called_args.command == "update"
    assert called_args.slug == "cli-bot"


def test_cmd_update_nonexistent_slug_aborts_without_migration_or_restart(tmp_path, monkeypatch, capsys):
    """Update with unknown slug aborts with exit code 1 before migration or service restart."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "requirements.txt").touch()

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    executed_cmds = []

    def fake_subprocess_run(cmd, *args, **kwargs):
        executed_cmds.append(cmd)
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        return mock_proc

    monkeypatch.setattr(manage.subprocess, "run", fake_subprocess_run)
    mock_apply_migrations = MagicMock()
    monkeypatch.setattr(manage, "apply_migrations", mock_apply_migrations)

    args = MagicMock()
    args.slug = "ghost-bot"

    ret = manage.cmd_update(args)
    assert ret == 1
    mock_apply_migrations.assert_not_called()
    assert not any("systemctl" in cmd for cmd in executed_cmds)
    captured = capsys.readouterr()
    assert "Error: Configuration for agent 'ghost-bot' not found." in captured.out


def test_cmd_update_migration_failure_halts_pipeline(tmp_path, monkeypatch, capsys):
    """Migration failure during update halts execution with exit code 1 before service restart."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "requirements.txt").touch()

    env_dir = tmp_path / "home" / ".config" / "agy-telemote"
    env_dir.mkdir(parents=True)
    proj_dir = tmp_path / "workspace"
    proj_dir.mkdir()
    (env_dir / "broken-bot.env").write_text(f"PROJECT_DIR={proj_dir}\n")

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    executed_cmds = []

    def fake_subprocess_run(cmd, *args, **kwargs):
        executed_cmds.append(cmd)
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        return mock_proc

    monkeypatch.setattr(manage.subprocess, "run", fake_subprocess_run)

    async def failing_migrations(db_path=None):
        raise RuntimeError("Disk I/O failure or corrupt migration")

    monkeypatch.setattr(manage, "apply_migrations", failing_migrations)

    args = MagicMock()
    args.slug = "broken-bot"

    ret = manage.cmd_update(args)
    assert ret == 1
    assert not any("systemctl" in cmd for cmd in executed_cmds)
    captured = capsys.readouterr()
    assert "Error applying migrations for agent 'broken-bot'" in captured.out


def test_cmd_update_systemctl_failure_returns_exit_code(tmp_path, monkeypatch, capsys):
    """Non-zero systemctl restart exit code propagated cleanly."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "requirements.txt").touch()

    env_dir = tmp_path / "home" / ".config" / "agy-telemote"
    env_dir.mkdir(parents=True)
    proj_dir = tmp_path / "workspace"
    proj_dir.mkdir()
    (env_dir / "failing-svc.env").write_text(f"PROJECT_DIR={proj_dir}\n")

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    def fake_subprocess_run(cmd, *args, **kwargs):
        mock_proc = MagicMock()
        if "systemctl" in cmd:
            mock_proc.returncode = 5
        else:
            mock_proc.returncode = 0
        return mock_proc

    monkeypatch.setattr(manage.subprocess, "run", fake_subprocess_run)

    args = MagicMock()
    args.slug = "failing-svc"

    ret = manage.cmd_update(args)
    assert ret == 5
    captured = capsys.readouterr()
    assert "Error: systemctl restart failed with exit code 5" in captured.out


def test_cmd_update_systemctl_missing_returns_1(tmp_path, monkeypatch, capsys):
    """Missing systemctl binary returns exit code 1 with actionable message."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "requirements.txt").touch()

    env_dir = tmp_path / "home" / ".config" / "agy-telemote"
    env_dir.mkdir(parents=True)
    proj_dir = tmp_path / "workspace"
    proj_dir.mkdir()
    (env_dir / "bot.env").write_text(f"PROJECT_DIR={proj_dir}\n")

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    def fake_subprocess_run(cmd, *args, **kwargs):
        if "systemctl" in cmd:
            raise FileNotFoundError("systemctl binary missing")
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        return mock_proc

    monkeypatch.setattr(manage.subprocess, "run", fake_subprocess_run)

    args = MagicMock()
    args.slug = "bot"

    ret = manage.cmd_update(args)
    assert ret == 1
    captured = capsys.readouterr()
    assert "Error: systemctl not found." in captured.out


def test_cmd_update_systemctl_oserror_returns_1(tmp_path, monkeypatch, capsys):
    """Unexpected OSError during systemctl restart returns exit code 1 without unhandled crash."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "requirements.txt").touch()

    env_dir = tmp_path / "home" / ".config" / "agy-telemote"
    env_dir.mkdir(parents=True)
    proj_dir = tmp_path / "workspace"
    proj_dir.mkdir()
    (env_dir / "bot.env").write_text(f"PROJECT_DIR={proj_dir}\n")

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    def fake_subprocess_run(cmd, *args, **kwargs):
        if "systemctl" in cmd:
            raise PermissionError("Access denied to user systemd bus")
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        return mock_proc

    monkeypatch.setattr(manage.subprocess, "run", fake_subprocess_run)

    args = MagicMock()
    args.slug = "bot"

    ret = manage.cmd_update(args)
    assert ret == 1
    captured = capsys.readouterr()
    assert "Error executing systemctl restart" in captured.out


def test_cmd_update_multi_agent_systemctl_failure_returns_exit_code(tmp_path, monkeypatch, capsys):
    """Multi-agent update propagates failing service return code and reports service name."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "requirements.txt").touch()

    env_dir = tmp_path / "home" / ".config" / "agy-telemote"
    env_dir.mkdir(parents=True)
    proj_dir = tmp_path / "workspace"
    proj_dir.mkdir()
    (env_dir / "bot-a.env").write_text(f"PROJECT_DIR={proj_dir}\n")

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "get_service_status", lambda slug: "active")

    def fake_subprocess_run(cmd, *args, **kwargs):
        mock_proc = MagicMock()
        if "systemctl" in cmd:
            mock_proc.returncode = 2
        else:
            mock_proc.returncode = 0
        return mock_proc

    monkeypatch.setattr(manage.subprocess, "run", fake_subprocess_run)

    args = MagicMock()
    args.slug = None

    ret = manage.cmd_update(args)
    assert ret == 2
    captured = capsys.readouterr()
    assert "Error: systemctl restart failed for 'agy-telemote@bot-a' with exit code 2" in captured.out


def test_cmd_update_without_slug_deduplicates_overridden_configs(tmp_path, monkeypatch):
    """Multi-agent update deduplicates agent configurations according to directory precedence."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "requirements.txt").touch()

    user_home = tmp_path / "home"
    user_env_dir = user_home / ".config" / "agy-telemote"
    user_env_dir.mkdir(parents=True)
    user_proj = tmp_path / "user_proj"
    user_proj.mkdir()
    (user_env_dir / "shared-bot.env").write_text(f"PROJECT_DIR={user_proj}\n")

    repo_env_dir = repo_dir / "environments"
    repo_env_dir.mkdir(parents=True)
    stale_proj = tmp_path / "stale_proj"
    stale_proj.mkdir()
    (repo_env_dir / "shared-bot.env").write_text(f"PROJECT_DIR={stale_proj}\n")

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(manage, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(manage, "get_service_status", lambda slug: "active")

    migrated_dbs = []

    async def fake_apply_migrations(db_path=None):
        migrated_dbs.append(db_path)

    monkeypatch.setattr(manage, "apply_migrations", fake_apply_migrations)

    executed_cmds = []

    def fake_subprocess_run(cmd, *args, **kwargs):
        executed_cmds.append(cmd)
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        return mock_proc

    monkeypatch.setattr(manage.subprocess, "run", fake_subprocess_run)

    args = MagicMock()
    args.slug = None

    ret = manage.cmd_update(args)
    assert ret == 0
    assert len(migrated_dbs) == 1
    assert migrated_dbs[0] == user_proj / ".gateway" / "state.db"
    restart_cmds = [cmd for cmd in executed_cmds if "systemctl" in cmd]
    assert len(restart_cmds) == 1
    assert restart_cmds[0] == ["systemctl", "--user", "restart", "agy-telemote@shared-bot"]


def test_cmd_update_explicit_db_path(tmp_path, monkeypatch):
    """Update correctly resolves explicit DB_PATH without PROJECT_DIR."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "requirements.txt").touch()

    env_dir = tmp_path / "home" / ".config" / "agy-telemote"
    env_dir.mkdir(parents=True)
    custom_db = tmp_path / "custom" / "my_custom.db"
    (env_dir / "custom-bot.env").write_text(f"DB_PATH={custom_db}\n")

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    migrated_dbs = []

    async def fake_apply_migrations(db_path=None):
        migrated_dbs.append(db_path)

    monkeypatch.setattr(manage, "apply_migrations", fake_apply_migrations)

    def fake_subprocess_run(cmd, *args, **kwargs):
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        return mock_proc

    monkeypatch.setattr(manage.subprocess, "run", fake_subprocess_run)

    args = MagicMock()
    args.slug = "custom-bot"

    ret = manage.cmd_update(args)
    assert ret == 0
    assert len(migrated_dbs) == 1
    assert migrated_dbs[0] == custom_db


def test_cmd_update_git_binary_not_found_returns_1(tmp_path, monkeypatch, capsys):
    """Missing git binary cleanly halts with exit code 1."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / ".git").mkdir()

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)

    def fake_subprocess_run(cmd, *args, **kwargs):
        if cmd == ["git", "pull"]:
            raise FileNotFoundError("git binary not found")
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        return mock_proc

    monkeypatch.setattr(manage.subprocess, "run", fake_subprocess_run)

    args = MagicMock()
    args.slug = "any-bot"

    ret = manage.cmd_update(args)
    assert ret == 1
    captured = capsys.readouterr()
    assert "Error: git binary not found." in captured.out


def test_cmd_update_pip_binary_not_found_returns_1(tmp_path, monkeypatch, capsys):
    """Missing pip binary cleanly halts with exit code 1."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)

    def fake_subprocess_run(cmd, *args, **kwargs):
        if "pip" in cmd:
            raise FileNotFoundError("pip binary not found")
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        return mock_proc

    monkeypatch.setattr(manage.subprocess, "run", fake_subprocess_run)

    args = MagicMock()
    args.slug = "any-bot"

    ret = manage.cmd_update(args)
    assert ret == 1
    captured = capsys.readouterr()
    assert "Error: pip binary not found." in captured.out


def test_cmd_update_virtualenv_pip_and_run_systemctl(tmp_path, monkeypatch):
    """cmd_update binds pip to sys.executable and delegates restart to run_systemctl."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "requirements.txt").touch()

    env_dir = tmp_path / "home" / ".config" / "agy-telemote"
    env_dir.mkdir(parents=True)
    proj_dir = tmp_path / "workspace"
    proj_dir.mkdir()
    (env_dir / "my-bot.env").write_text(f"PROJECT_DIR={proj_dir}\n")

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    executed_cmds = []

    def fake_subprocess_run(cmd, *args, **kwargs):
        executed_cmds.append(cmd)
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        return mock_proc

    mock_run_systemctl = MagicMock()
    mock_run_systemctl.return_value = MagicMock(returncode=0)

    monkeypatch.setattr(manage.subprocess, "run", fake_subprocess_run)
    monkeypatch.setattr(manage, "run_systemctl", mock_run_systemctl)

    args = MagicMock()
    args.slug = "my-bot"

    ret = manage.cmd_update(args)
    assert ret == 0

    assert [sys.executable, "-m", "pip", "install", "--upgrade", "-r", "requirements.txt"] in executed_cmds
    assert ["pip", "install", "--upgrade", "-r", "requirements.txt"] not in executed_cmds
    mock_run_systemctl.assert_called_once_with("restart", "my-bot", check=False)


def test_cmd_teardown_daemon_reload_specific_exceptions(tmp_path, monkeypatch):
    """cmd_teardown catches SubprocessError and OSError during daemon-reload without swallowing other exceptions."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    user_home = tmp_path / "home"
    user_home.mkdir()

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(manage, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: True)
    monkeypatch.setattr(manage, "verify_no_runner_processes", lambda slug, project_dir=None: True)

    def failing_subprocess_run(cmd, *args, **kwargs):
        if cmd == ["systemctl", "--user", "daemon-reload"]:
            raise subprocess.SubprocessError("daemon reload failed")
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        return mock_proc

    monkeypatch.setattr(manage.subprocess, "run", failing_subprocess_run)
    monkeypatch.setattr(manage, "run_systemctl", MagicMock(return_value=MagicMock(returncode=0)))

    args = MagicMock()
    args.slug = "teardown-bot"
    args.non_interactive = True
    args.purge_data = False
    args.project_dir = None

    ret = manage.cmd_teardown(args)
    assert ret == 0

    def os_error_subprocess_run(cmd, *args, **kwargs):
        if cmd == ["systemctl", "--user", "daemon-reload"]:
            raise OSError("systemd socket unreachable")
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        return mock_proc

    monkeypatch.setattr(manage.subprocess, "run", os_error_subprocess_run)
    ret2 = manage.cmd_teardown(args)
    assert ret2 == 0

    def unexpected_subprocess_run(cmd, *args, **kwargs):
        if cmd == ["systemctl", "--user", "daemon-reload"]:
            raise RuntimeError("unexpected fatal exception")
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        return mock_proc

    monkeypatch.setattr(manage.subprocess, "run", unexpected_subprocess_run)
    with pytest.raises(RuntimeError, match="unexpected fatal exception"):
        manage.cmd_teardown(args)


# --- Ticket 05: Interactive Setup Wizard and Headless Execution Tests ---

@patch("manage.run_systemctl")
@patch("manage.ensure_gateway_directory")
def test_wizard_prompting_full_flow(mock_ensure_gw, mock_systemctl, tmp_path, monkeypatch, capsys):
    """[WIZ-01] Interactive wizard sequentially prompts for slug, token, user IDs, and project dir."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "is_systemd_available", lambda: True)
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: True)

    proj_dir = tmp_path / "workspace_proj"
    proj_dir.mkdir()

    inputs = iter([
        "wizard-agent",
        "123456:VALID_TOKEN",
        "111222, 333444",
        str(proj_dir),
        "flash",
    ])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(inputs))

    mock_token_res = manage.TokenValidationResult(
        is_valid=True,
        bot_username="WizardBot",
        is_verified_online=True,
    )
    monkeypatch.setattr(manage, "validate_token", MagicMock(return_value=mock_token_res))

    args = MagicMock()
    args.slug = None
    args.token = None
    args.project_dir = None
    args.allowed_users = None
    args.model = None
    args.overwrite = False
    args.create_project_dir = False

    ret = manage.cmd_new(args)
    assert ret == 0

    manage.validate_token.assert_called_once_with("123456:VALID_TOKEN")
    captured = capsys.readouterr()
    assert "Validated bot token for @WizardBot" in captured.out
    assert "Enabled and started systemd unit agy-telemote@wizard-agent" in captured.out

    env_file = manage.get_default_env_dir() / "wizard-agent.env"
    assert env_file.is_file()
    env_text = env_file.read_text()
    assert "TELEGRAM_BOT_TOKEN=123456:VALID_TOKEN" in env_text
    assert "TELEGRAM_ALLOWED_USERS=111222,333444" in env_text
    assert f"PROJECT_DIR={proj_dir.resolve()}" in env_text
    assert "DEFAULT_MODEL=flash" in env_text

    mock_systemctl.assert_any_call("enable", "wizard-agent", check=True)
    mock_systemctl.assert_any_call("start", "wizard-agent", check=True)


def test_wizard_prompting_invalid_token_fails_early(tmp_path, monkeypatch, capsys):
    """[WIZ-01] Wizard validates token immediately against Telegram API and terminates on failure."""
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: True)

    def failing_inputs(prompt=""):
        if "slug" in prompt.lower():
            return "failing-agent"
        if "token" in prompt.lower():
            return "bad_token"
        raise AssertionError(f"Prompt '{prompt}' should not have been displayed after invalid token")

    monkeypatch.setattr("builtins.input", failing_inputs)

    mock_token_res = manage.TokenValidationResult(
        is_valid=False,
        error="Telegram rejected token: Unauthorized",
    )
    monkeypatch.setattr(manage, "validate_token", MagicMock(return_value=mock_token_res))

    args = MagicMock()
    args.slug = None
    args.token = None
    args.project_dir = None
    args.allowed_users = None
    args.model = None
    args.overwrite = False
    args.create_project_dir = False

    with pytest.raises(SystemExit) as exc:
        manage.cmd_new(args)

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "Telegram rejected token: Unauthorized" in captured.out
    assert not (manage.get_default_env_dir() / "failing-agent.env").exists()


def test_wizard_prompting_invalid_numeric_user_id_fails_early(tmp_path, monkeypatch, capsys):
    """[WIZ-01] Wizard validates user IDs immediately and terminates before project dir prompt."""
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: True)

    mock_token_res = manage.TokenValidationResult(
        is_valid=True,
        bot_username="WizardBot",
        is_verified_online=True,
    )
    monkeypatch.setattr(manage, "validate_token", MagicMock(return_value=mock_token_res))

    def user_id_failing_inputs(prompt=""):
        if "slug" in prompt.lower():
            return "bad-users-agent"
        if "token" in prompt.lower():
            return "123456:VALID_TOKEN"
        if "allowed" in prompt.lower() or "user" in prompt.lower():
            return "@not_a_numeric_id"
        raise AssertionError(f"Prompt '{prompt}' should not have been displayed after invalid allowed_users")

    monkeypatch.setattr("builtins.input", user_id_failing_inputs)

    args = MagicMock()
    args.slug = None
    args.token = None
    args.project_dir = None
    args.allowed_users = None
    args.model = None
    args.overwrite = False
    args.create_project_dir = False

    with pytest.raises(SystemExit) as exc:
        manage.cmd_new(args)

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "not a valid numeric Telegram ID" in captured.out
    assert not (manage.get_default_env_dir() / "bad-users-agent.env").exists()


@patch("manage.run_systemctl")
@patch("manage.ensure_gateway_directory")
def test_wizard_headless_flag_execution(mock_ensure_gw, mock_systemctl, tmp_path, monkeypatch):
    """[WIZ-02] Headless execution with CLI arguments bypasses all interactive stdin prompts."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "is_systemd_available", lambda: True)
    # Stdin reports as tty, but all flags are present
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: True)

    def forbid_input(prompt=""):
        raise AssertionError(f"stdin prompt '{prompt}' was triggered during headless execution")

    monkeypatch.setattr("builtins.input", forbid_input)

    proj_dir = tmp_path / "ci_project"
    proj_dir.mkdir()

    mock_token_res = manage.TokenValidationResult(
        is_valid=True,
        bot_username="HeadlessBot",
        is_verified_online=True,
    )
    monkeypatch.setattr(manage, "validate_token", MagicMock(return_value=mock_token_res))

    args = MagicMock()
    args.slug = "headless-agent"
    args.token = "654321:HEADLESS_TOKEN"
    args.allowed_users = "999888, 777666"
    args.project_dir = str(proj_dir)
    args.model = "pro"
    args.overwrite = False
    args.create_project_dir = False

    ret = manage.cmd_new(args)
    assert ret == 0

    env_file = manage.get_default_env_dir() / "headless-agent.env"
    assert env_file.is_file()
    content = env_file.read_text()
    assert "TELEGRAM_BOT_TOKEN=654321:HEADLESS_TOKEN" in content
    assert "TELEGRAM_ALLOWED_USERS=999888,777666" in content
    assert f"PROJECT_DIR={proj_dir.resolve()}" in content
    assert "DEFAULT_MODEL=pro" in content

    mock_systemctl.assert_any_call("enable", "headless-agent", check=True)
    mock_systemctl.assert_any_call("start", "headless-agent", check=True)


@patch("manage.run_systemctl")
@patch("manage.ensure_gateway_directory")
def test_wizard_headless_main_cli_dispatch(mock_ensure_gw, mock_systemctl, tmp_path, monkeypatch):
    """[WIZ-02] CLI invocation of 'manage.py new <slug> ...' provisions instance headlessly."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "is_systemd_available", lambda: True)

    def forbid_input(prompt=""):
        raise AssertionError(f"stdin prompt '{prompt}' was triggered during headless CLI dispatch")

    monkeypatch.setattr("builtins.input", forbid_input)

    proj_dir = tmp_path / "cli_headless_proj"
    proj_dir.mkdir()

    mock_token_res = manage.TokenValidationResult(
        is_valid=True,
        bot_username="CliBot",
        is_verified_online=True,
    )
    monkeypatch.setattr(manage, "validate_token", MagicMock(return_value=mock_token_res))

    argv = [
        "manage.py",
        "new",
        "cli-headless",
        "--token",
        "888999:CLI_TOKEN",
        "--allowed-users",
        "12345,67890",
        "--project-dir",
        str(proj_dir),
    ]
    with patch("sys.argv", argv):
        ret = manage.main()
        assert ret == 0

    env_file = manage.get_default_env_dir() / "cli-headless.env"
    assert env_file.is_file()
    content = env_file.read_text()
    assert "TELEGRAM_BOT_TOKEN=888999:CLI_TOKEN" in content
    assert "TELEGRAM_ALLOWED_USERS=12345,67890" in content
    assert f"PROJECT_DIR={proj_dir.resolve()}" in content


def test_wizard_prompting_cli_token_invalid_fails_early_in_interactive_mode(tmp_path, monkeypatch, capsys):
    """[WIZ-01] CLI-provided token in interactive mode validates immediately before downstream prompts."""
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: True)

    def forbid_input(prompt=""):
        raise AssertionError(f"Prompt '{prompt}' should not have been displayed after invalid CLI token")

    monkeypatch.setattr("builtins.input", forbid_input)

    mock_token_res = manage.TokenValidationResult(
        is_valid=False,
        error="Telegram rejected token: Unauthorized",
    )
    monkeypatch.setattr(manage, "validate_token", MagicMock(return_value=mock_token_res))

    args = MagicMock()
    args.slug = "cli-token-agent"
    args.token = "bad_token"
    args.project_dir = None
    args.allowed_users = None
    args.model = None
    args.overwrite = False
    args.create_project_dir = False

    with pytest.raises(SystemExit) as exc:
        manage.cmd_new(args)

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "Telegram rejected token: Unauthorized" in captured.out
    assert not (manage.get_default_env_dir() / "cli-token-agent.env").exists()


def test_wizard_prompting_cli_users_invalid_fails_early_in_interactive_mode(tmp_path, monkeypatch, capsys):
    """[WIZ-01] CLI-provided user IDs in interactive mode validate immediately before downstream prompts."""
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: True)

    def forbid_input(prompt=""):
        raise AssertionError(f"Prompt '{prompt}' should not have been displayed after invalid CLI allowed_users")

    monkeypatch.setattr("builtins.input", forbid_input)

    mock_token_res = manage.TokenValidationResult(
        is_valid=True,
        bot_username="WizardBot",
        is_verified_online=True,
    )
    monkeypatch.setattr(manage, "validate_token", MagicMock(return_value=mock_token_res))

    args = MagicMock()
    args.slug = "cli-users-agent"
    args.token = "123456:VALID_TOKEN"
    args.allowed_users = "@not_a_numeric_id"
    args.project_dir = None
    args.model = None
    args.overwrite = False
    args.create_project_dir = False

    with pytest.raises(SystemExit) as exc:
        manage.cmd_new(args)

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "not a valid numeric Telegram ID" in captured.out
    assert not (manage.get_default_env_dir() / "cli-users-agent.env").exists()


def test_wizard_rejects_dangerous_system_path(tmp_path, monkeypatch, capsys):
    """[WIZ-01][WIZ-02] Target project directory in protected system path is rejected."""
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    mock_token_res = manage.TokenValidationResult(
        is_valid=True,
        bot_username="SafeBot",
        is_verified_online=True,
    )
    monkeypatch.setattr(manage, "validate_token", MagicMock(return_value=mock_token_res))

    args = MagicMock()
    args.slug = "root-agent"
    args.token = "123456:VALID_TOKEN"
    args.allowed_users = "123456"
    args.project_dir = "/etc"
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = False

    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: False)

    with pytest.raises(SystemExit) as exc:
        manage.cmd_new(args)

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "is a protected system directory" in captured.out
    assert not (manage.get_default_env_dir() / "root-agent.env").exists()


def test_wizard_whitespace_project_dir_rejected(tmp_path, monkeypatch, capsys):
    """[WIZ-02] Whitespace-only project directory is rejected in non-interactive execution."""
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: False)

    args = MagicMock()
    args.slug = "whitespace-agent"
    args.token = "123456:VALID_TOKEN"
    args.allowed_users = "123456"
    args.project_dir = "   "
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = False

    with pytest.raises(SystemExit) as exc:
        manage.cmd_new(args)

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "Missing required argument '--project-dir'" in captured.out


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True))
def test_cmd_new_rejects_invalid_model_non_interactive(mock_token, tmp_path, monkeypatch, capsys):
    """[SEC-01] cmd_new rejects invalid model with exit code 1 in non-interactive mode."""
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "is_systemd_available", lambda: False)
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: False)

    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()

    for invalid_model in ["invalid_model", "flash\nBAD=1", "pro\r\nINJECT=true"]:
        args = MagicMock()
        args.slug = "invalid-model-bot"
        args.token = "123:ABC"
        args.project_dir = str(proj_dir)
        args.allowed_users = "123"
        args.model = invalid_model
        args.overwrite = False
        args.create_project_dir = False

        with pytest.raises(SystemExit) as exc:
            manage.cmd_new(args)

        assert exc.value.code == 1
        captured = capsys.readouterr()
        assert f"Error: Invalid model '{invalid_model.strip().lower()}'." in captured.out
        assert "Allowed models: " in captured.out
        assert "gemini-3.8-flash" in captured.out
        assert "claude-sonnet-4-6" in captured.out


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True))
def test_cmd_new_rejects_invalid_model_interactive(mock_token, tmp_path, monkeypatch, capsys):
    """[SEC-01] cmd_new rejects invalid model with exit code 1 in interactive mode."""
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "is_systemd_available", lambda: False)
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: True)

    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()

    args = MagicMock()
    args.slug = "interactive-model-bot"
    args.token = "123:ABC"
    args.project_dir = str(proj_dir)
    args.allowed_users = "123"
    args.model = None
    args.overwrite = False
    args.create_project_dir = False

    monkeypatch.setattr("builtins.input", lambda prompt="": "bad_model")

    with pytest.raises(SystemExit) as exc:
        manage.cmd_new(args)

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "Error: Invalid model 'bad_model'." in captured.out
    assert "Allowed models: " in captured.out
    assert "gemini-3.8-flash" in captured.out
    assert "claude-sonnet-4-6" in captured.out


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True))
def test_cmd_attach_rejects_invalid_model(mock_token, tmp_path, monkeypatch, capsys):
    """[SEC-01] cmd_attach rejects invalid model with exit code 1."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    target_dir = tmp_path / "attach_model_project"
    target_dir.mkdir()

    for invalid_model in ["invalid_model", "flash\nBAD=1", "unknown"]:
        args = MagicMock()
        args.target_dir = str(target_dir)
        args.slug = "attach-model-bot"
        args.token = "123:ABC"
        args.allowed_users = "123"
        args.model = invalid_model
        args.overwrite = False
        args.create_project_dir = False

        with pytest.raises(SystemExit) as exc:
            manage.cmd_attach(args)

        assert exc.value.code == 1
        captured = capsys.readouterr()
        assert f"Error: Invalid model '{invalid_model.strip().lower()}'." in captured.out
        assert "Allowed models: " in captured.out
        assert "gemini-3.8-flash" in captured.out
        assert "claude-sonnet-4-6" in captured.out


def test_init_gateway_assets_ignores_symlink_chmod(tmp_path, monkeypatch):
    """[SEC-02] _init_gateway_assets ignores symlinks when applying chmod."""
    monkeypatch.setattr(manage.os, "name", "posix")
    project_dir = tmp_path / "project"
    project_dir.mkdir()

    external_dir = tmp_path / "external"
    external_dir.mkdir()

    gw_dir = project_dir / ".gateway"
    gw_dir.mkdir()
    uploads_dir = gw_dir / "uploads"
    uploads_dir.symlink_to(external_dir, target_is_directory=True)

    chmod_calls = []

    def fake_chmod(path, mode):
        chmod_calls.append(Path(path))

    monkeypatch.setattr(manage.os, "chmod", fake_chmod)

    manage._init_gateway_assets(project_dir)

    assert Path(uploads_dir) not in chmod_calls
    assert Path(gw_dir) in chmod_calls


@patch("manage.run_systemctl")
def test_cmd_teardown_purges_gateway_symlink(mock_systemctl, tmp_path, monkeypatch):
    """[SEC-02] --purge-data unlinks a .gateway symlink without deleting target contents."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    user_home = tmp_path / "home"
    user_home.mkdir()

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(manage, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: False)

    target_project = tmp_path / "symlink_gw_proj"
    target_project.mkdir()

    real_gateway = tmp_path / "external_gateway"
    real_gateway.mkdir()
    (real_gateway / "state.db").write_text("sqlite dummy data")
    real_uploads = real_gateway / "uploads"
    real_uploads.mkdir()
    (real_uploads / "important.png").write_bytes(b"data")

    symlink_gw = target_project / ".gateway"
    symlink_gw.symlink_to(real_gateway, target_is_directory=True)

    args = MagicMock()
    args.slug = "gateway-symlink-slug"
    args.non_interactive = True
    args.purge_data = True
    args.project_dir = str(target_project)

    ret = manage.cmd_teardown(args)
    assert ret == 0
    assert not symlink_gw.is_symlink()
    assert not symlink_gw.exists()
    assert (real_gateway / "state.db").exists()
    assert (real_uploads / "important.png").exists()


def test_get_agent_db_path_rejects_dangerous_system_path(tmp_path):
    """[SEC-04] _get_agent_db_path returns None when DB_PATH or PROJECT_DIR points to a dangerous system path."""
    env_file = tmp_path / "agent.env"

    env_file.write_text("DB_PATH=/etc/state.db\n")
    assert manage._get_agent_db_path(env_file) is None

    env_file.write_text("PROJECT_DIR=/etc\n")
    assert manage._get_agent_db_path(env_file) is None


def test_edge_path_02_cmd_update_rejects_protected_system_paths_with_slug(tmp_path, monkeypatch, capsys):
    """Scenario [EDGE-PATH-02]: manage.py update rejects protected system paths (/etc, /etc/state.db) with exit code 1."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "requirements.txt").touch()

    env_dir = tmp_path / "home" / ".config" / "agy-telemote"
    env_dir.mkdir(parents=True)

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    migrated_dbs = []

    async def fake_apply_migrations(db_path=None):
        migrated_dbs.append(db_path)

    monkeypatch.setattr(manage, "apply_migrations", fake_apply_migrations)

    def fake_subprocess_run(cmd, *args, **kwargs):
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        return mock_proc

    monkeypatch.setattr(manage.subprocess, "run", fake_subprocess_run)

    # 1. Agent with PROJECT_DIR=/etc
    (env_dir / "bad-proj.env").write_text("PROJECT_DIR=/etc\n")
    args = MagicMock()
    args.slug = "bad-proj"

    ret = manage.cmd_update(args)
    assert ret == 1
    assert len(migrated_dbs) == 0
    captured = capsys.readouterr()
    assert "protected system path" in captured.err.lower() or "protected system path" in captured.out.lower()
    assert not Path("/etc/.gateway").exists()

    # 2. Agent with DB_PATH=/etc/state.db
    (env_dir / "bad-db.env").write_text("DB_PATH=/etc/state.db\n")
    args = MagicMock()
    args.slug = "bad-db"

    ret = manage.cmd_update(args)
    assert ret == 1
    assert len(migrated_dbs) == 0
    captured = capsys.readouterr()
    assert "protected system path" in captured.err.lower() or "protected system path" in captured.out.lower()


def test_edge_path_02_cmd_update_rejects_discovered_agents_with_protected_paths(tmp_path, monkeypatch, capsys):
    """Scenario [EDGE-PATH-02]: manage.py update without slug rejects discovered agents with protected system paths."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "requirements.txt").touch()

    env_dir = tmp_path / "home" / ".config" / "agy-telemote"
    env_dir.mkdir(parents=True)
    (env_dir / "bad-agent.env").write_text("DB_PATH=/etc/state.db\n")

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    migrated_dbs = []

    async def fake_apply_migrations(db_path=None):
        migrated_dbs.append(db_path)

    monkeypatch.setattr(manage, "apply_migrations", fake_apply_migrations)

    def fake_subprocess_run(cmd, *args, **kwargs):
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        return mock_proc

    monkeypatch.setattr(manage.subprocess, "run", fake_subprocess_run)

    args = MagicMock()
    args.slug = None

    ret = manage.cmd_update(args)
    assert ret == 1
    assert len(migrated_dbs) == 0
    captured = capsys.readouterr()
    assert "protected system path" in captured.err.lower() or "protected system path" in captured.out.lower()


def test_edge_path_02_manage_project_dir_precedence_over_workspace_root(tmp_path, monkeypatch):
    """Scenario [EDGE-PATH-02]: manage.py _get_agent_db_path honors PROJECT_DIR precedence over WORKSPACE_ROOT."""
    env_dir = tmp_path / "home" / ".config" / "agy-telemote"
    env_dir.mkdir(parents=True)
    agent_env = env_dir / "alpha.env"
    agent_env.write_text("WORKSPACE_ROOT=/srv/agy-workspaces\nPROJECT_DIR=~/custom-alpha\n")

    monkeypatch.setattr(config, "USER_HOME_DIR", tmp_path / "home")
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path / "home")

    resolved_db = manage._get_agent_db_path(agent_env)
    expected_db = (tmp_path / "home" / "custom-alpha" / ".gateway" / "state.db").resolve()
    assert resolved_db == expected_db
    assert resolved_db != (Path("/srv/agy-workspaces") / "default" / ".gateway" / "state.db").resolve()


# --- Ticket 09: Setup Wizard Non-Root Onboarding Defaults [WIZ-04] ---

@patch("manage.run_systemctl")
@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True, bot_username="DefaultBot"))
def test_wiz_04_interactive_enter_defaults_to_home_agy_workspaces_default(
    mock_token, mock_systemctl, tmp_path, monkeypatch, capsys
):
    """[WIZ-04] Interactive Enter at Target Project prompt defaults to ~/agy-workspaces/default and provisions without sudo."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    fake_home = tmp_path / "home"
    fake_home.mkdir()

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", fake_home)
    monkeypatch.setattr(manage, "USER_HOME_DIR", fake_home)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: True)
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: True)

    expected_proj = (fake_home / "agy-workspaces" / "default").resolve()
    assert not expected_proj.exists()

    inputs = iter([
        "wiz-default",
        "123456:VALID_TOKEN",
        "123456",
        "",
        "flash",
        "y",
    ])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(inputs))

    args = MagicMock()
    args.slug = None
    args.token = None
    args.project_dir = None
    args.allowed_users = None
    args.model = None
    args.overwrite = False
    args.create_project_dir = False

    ret = manage.cmd_new(args)
    assert ret == 0

    assert expected_proj.is_dir()
    gw_dir = expected_proj / ".gateway"
    assert gw_dir.is_dir()
    assert stat.S_IMODE(gw_dir.stat().st_mode) == 0o700

    env_file = manage.get_default_env_dir() / "wiz-default.env"
    assert env_file.is_file()
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600
    content = env_file.read_text()
    assert f"PROJECT_DIR={expected_proj}" in content


@patch("manage.run_systemctl")
@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True, bot_username="CustomWsBot"))
def test_wiz_04_interactive_configured_workspace_root_default(
    mock_token, mock_systemctl, tmp_path, monkeypatch
):
    """[WIZ-04] Interactive Enter defaults to WORKSPACE_ROOT / default when WORKSPACE_ROOT is configured."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    custom_ws = tmp_path / "custom_workspaces"

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", fake_home)
    monkeypatch.setattr(manage, "USER_HOME_DIR", fake_home)
    monkeypatch.setenv("WORKSPACE_ROOT", str(custom_ws))
    monkeypatch.setattr(manage, "is_systemd_available", lambda: True)
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: True)

    expected_proj = (custom_ws / "default").resolve()
    assert not expected_proj.exists()

    inputs = iter([
        "custom-ws-agent",
        "123456:VALID_TOKEN",
        "123456",
        "",
        "flash",
        "y",
    ])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(inputs))

    args = MagicMock()
    args.slug = None
    args.token = None
    args.project_dir = None
    args.allowed_users = None
    args.model = None
    args.overwrite = False
    args.create_project_dir = False

    ret = manage.cmd_new(args)
    assert ret == 0

    assert expected_proj.is_dir()
    gw_dir = expected_proj / ".gateway"
    assert gw_dir.is_dir()
    assert stat.S_IMODE(gw_dir.stat().st_mode) == 0o700

    env_file = manage.get_default_env_dir() / "custom-ws-agent.env"
    assert env_file.is_file()
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600
    content = env_file.read_text()
    assert f"PROJECT_DIR={expected_proj}" in content


@patch("manage.run_systemctl")
@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True, bot_username="HeadlessBot"))
def test_wiz_04_non_interactive_omitting_project_dir_with_create_flag(
    mock_token, mock_systemctl, tmp_path, monkeypatch
):
    """[WIZ-04] Non-interactive headless execution omitting --project-dir with --create-project-dir defaults to home default."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    fake_home = tmp_path / "home"
    fake_home.mkdir()

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", fake_home)
    monkeypatch.setattr(manage, "USER_HOME_DIR", fake_home)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: True)
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: False)

    expected_proj = (fake_home / "agy-workspaces" / "default").resolve()
    assert not expected_proj.exists()

    args = MagicMock()
    args.slug = "headless-default"
    args.token = "123456:VALID_TOKEN"
    args.allowed_users = "123456"
    args.project_dir = None
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = True

    ret = manage.cmd_new(args)
    assert ret == 0

    assert expected_proj.is_dir()
    gw_dir = expected_proj / ".gateway"
    assert gw_dir.is_dir()
    assert stat.S_IMODE(gw_dir.stat().st_mode) == 0o700

    env_file = manage.get_default_env_dir() / "headless-default.env"
    assert env_file.is_file()
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600
    content = env_file.read_text()
    assert f"PROJECT_DIR={expected_proj}" in content


# --- Ticket 11: Wizard Boundary Validation and Permission Error Safety ---

@pytest.mark.parametrize("blank_dir", ["", "   ", "\t  \n "])
@patch("manage.run_systemctl")
@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True, bot_username="BlankBot"))
def test_err_wiz_01_blank_whitespace_project_dir_rejected(
    mock_token, mock_systemctl, blank_dir, tmp_path, monkeypatch, capsys
):
    """[ERR-WIZ-01] Explicit blank/whitespace project_dir rejected even with create_project_dir flag."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    fake_home = tmp_path / "home"
    fake_home.mkdir()

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", fake_home)
    monkeypatch.setattr(manage, "USER_HOME_DIR", fake_home)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: True)
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: False)

    args = MagicMock()
    args.slug = "err-blank-agent"
    args.token = "123456:VALID_TOKEN"
    args.allowed_users = "123456"
    args.project_dir = blank_dir
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = True

    with pytest.raises(SystemExit) as exc:
        manage.cmd_new(args)

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert (
        "empty or whitespace" in captured.out
        or "Missing required argument '--project-dir'" in captured.out
    )
    expected_default_dir = fake_home / "agy-workspaces" / "default"
    assert not expected_default_dir.exists()
    assert not (fake_home / "agy-workspaces").exists()
    assert not (manage.get_default_env_dir() / "err-blank-agent.env").exists()
    assert not any(call.args and call.args[0] in ("enable", "start") for call in mock_systemctl.call_args_list)


@pytest.mark.parametrize("sys_path", ["/etc", "/"])
@patch("manage.run_systemctl")
@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True, bot_username="SysBot"))
def test_err_wiz_01_protected_system_paths_rejected(
    mock_token, mock_systemctl, sys_path, tmp_path, monkeypatch, capsys
):
    """[ERR-WIZ-01] Protected system paths (/etc, /) rejected without creating env or unit."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    fake_home = tmp_path / "home"
    fake_home.mkdir()

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", fake_home)
    monkeypatch.setattr(manage, "USER_HOME_DIR", fake_home)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: True)
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: False)

    args = MagicMock()
    args.slug = "err-sys-agent"
    args.token = "123456:VALID_TOKEN"
    args.allowed_users = "123456"
    args.project_dir = sys_path
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = True

    with pytest.raises(SystemExit) as exc:
        manage.cmd_new(args)

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "is a protected system directory" in captured.out
    assert not (manage.get_default_env_dir() / "err-sys-agent.env").exists()
    assert not any(call.args and call.args[0] in ("enable", "start") for call in mock_systemctl.call_args_list)


@patch("manage.run_systemctl")
@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True, bot_username="SymBot"))
def test_err_wiz_01_symlink_resolving_to_protected_root_rejected(
    mock_token, mock_systemctl, tmp_path, monkeypatch, capsys
):
    """[ERR-WIZ-01] Symlink resolving into a protected root (/etc) rejected without creating env or unit."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    fake_home = tmp_path / "home"
    fake_home.mkdir()

    symlink_dir = tmp_path / "symlink_to_etc"
    os.symlink("/etc", str(symlink_dir))

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", fake_home)
    monkeypatch.setattr(manage, "USER_HOME_DIR", fake_home)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: True)
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: False)

    args = MagicMock()
    args.slug = "err-sym-agent"
    args.token = "123456:VALID_TOKEN"
    args.allowed_users = "123456"
    args.project_dir = str(symlink_dir)
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = True

    with pytest.raises(SystemExit) as exc:
        manage.cmd_new(args)

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "is a protected system directory" in captured.out
    assert not (manage.get_default_env_dir() / "err-sym-agent.env").exists()
    assert not any(call.args and call.args[0] in ("enable", "start") for call in mock_systemctl.call_args_list)


@patch("manage.run_systemctl")
@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True, bot_username="PermBot"))
def test_err_wiz_02_unwritable_default_home_fails_cleanly(
    mock_token, mock_systemctl, tmp_path, monkeypatch, capsys
):
    """[ERR-WIZ-02] Unprivileged non-writable default parent directory ($HOME) aborts cleanly with code 1."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    fake_home = tmp_path / "home"
    fake_home.mkdir()

    orig_access = os.access

    def mock_access(path, mode, **kwargs):
        if Path(path).resolve() == fake_home.resolve() and (mode & os.W_OK):
            return False
        return orig_access(path, mode, **kwargs)

    monkeypatch.setattr(os, "access", mock_access)
    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", fake_home)
    monkeypatch.setattr(manage, "USER_HOME_DIR", fake_home)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: True)
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: False)

    args = MagicMock()
    args.slug = "err-perm-agent"
    args.token = "123456:VALID_TOKEN"
    args.allowed_users = "123456"
    args.project_dir = None
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = True

    with pytest.raises(SystemExit) as exc:
        manage.cmd_new(args)

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert (
        "not writable" in captured.out
        or "Permission denied" in captured.out
        or "permission error" in captured.out.lower()
    )
    assert not (manage.get_default_env_dir() / "err-perm-agent.env").exists()
    assert not any(call.args and call.args[0] in ("enable", "start") for call in mock_systemctl.call_args_list)


@patch("manage.run_systemctl")
@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True, bot_username="PermBot"))
def test_err_wiz_02_unwritable_target_project_dir_fails_cleanly(
    mock_token, mock_systemctl, tmp_path, monkeypatch, capsys
):
    """[ERR-WIZ-02] Existing non-writable target directory aborts cleanly with code 1 without partial .env."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    readonly_proj = tmp_path / "readonly_proj"
    readonly_proj.mkdir()

    orig_access = os.access

    def mock_access(path, mode, **kwargs):
        if Path(path).resolve() == readonly_proj.resolve() and (mode & os.W_OK):
            return False
        return orig_access(path, mode, **kwargs)

    monkeypatch.setattr(os, "access", mock_access)
    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", fake_home)
    monkeypatch.setattr(manage, "USER_HOME_DIR", fake_home)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: True)
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: False)

    args = MagicMock()
    args.slug = "err-readonly-agent"
    args.token = "123456:VALID_TOKEN"
    args.allowed_users = "123456"
    args.project_dir = str(readonly_proj)
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = False

    with pytest.raises(SystemExit) as exc:
        manage.cmd_new(args)

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert (
        "not writable" in captured.out
        or "Permission denied" in captured.out
        or "permission error" in captured.out.lower()
    )
    assert not (manage.get_default_env_dir() / "err-readonly-agent.env").exists()
    assert not any(call.args and call.args[0] in ("enable", "start") for call in mock_systemctl.call_args_list)


@patch("manage.run_systemctl")
@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True, bot_username="PermBot"))
def test_err_wiz_02_eacces_mkdir_fails_cleanly(
    mock_token, mock_systemctl, tmp_path, monkeypatch, capsys
):
    """[ERR-WIZ-02] EACCES on directory creation aborts cleanly with code 1 without partial .env."""
    import errno

    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    fake_home = tmp_path / "home"
    fake_home.mkdir()

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", fake_home)
    monkeypatch.setattr(manage, "USER_HOME_DIR", fake_home)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: True)
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: False)

    target_proj = tmp_path / "forbidden_parent" / "target_proj"

    def mock_mkdir(self, *args, **kwargs):
        raise PermissionError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(Path, "mkdir", mock_mkdir)

    args = MagicMock()
    args.slug = "err-eacces-agent"
    args.token = "123456:VALID_TOKEN"
    args.allowed_users = "123456"
    args.project_dir = str(target_proj)
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = True

    with pytest.raises(SystemExit) as exc:
        manage.cmd_new(args)

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert (
        "Permission denied" in captured.out
        or "not writable" in captured.out
        or "permission error" in captured.out.lower()
    )
    assert not (manage.get_default_env_dir() / "err-eacces-agent.env").exists()
    assert not any(call.args and call.args[0] in ("enable", "start") for call in mock_systemctl.call_args_list)



@patch("manage.run_systemctl")
@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True, bot_username="EdgeBot"))
def test_edge_wiz_02_explicit_project_dir_precedence_over_workspace_root(
    mock_token, mock_systemctl, tmp_path, monkeypatch
):
    """[EDGE-WIZ-02] Explicit --project-dir takes precedence over WORKSPACE_ROOT / 'default'."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    fake_home = tmp_path / "home"
    fake_home.mkdir()

    ws_root = tmp_path / "custom_ws_root"
    ws_root.mkdir()
    default_ws_proj = ws_root / "default"

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", fake_home)
    monkeypatch.setattr(manage, "USER_HOME_DIR", fake_home)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: True)
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: False)
    monkeypatch.setenv("WORKSPACE_ROOT", str(ws_root))

    args = MagicMock()
    args.slug = "precedence-agent"
    args.token = "123456:VALID_TOKEN"
    args.allowed_users = "123456"
    args.project_dir = "~/custom-proj"
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = True

    ret = manage.cmd_new(args)
    assert ret == 0

    expected_proj = (fake_home / "custom-proj").resolve()
    assert expected_proj.is_dir()
    # Confirm default project under WORKSPACE_ROOT was NOT created
    assert not default_ws_proj.exists()

    gw_dir = expected_proj / ".gateway"
    assert gw_dir.is_dir()
    assert stat.S_IMODE(gw_dir.stat().st_mode) == 0o700

    env_file = manage.get_default_env_dir() / "precedence-agent.env"
    assert env_file.is_file()
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600
    content = env_file.read_text()
    assert f"PROJECT_DIR={expected_proj}" in content
    assert str(default_ws_proj) not in content


def test_edge_wiz_02_rerun_existing_slug_without_overwrite_exits_1_and_preserves_env(
    tmp_path, monkeypatch, capsys
):
    """[EDGE-WIZ-02] Re-running manage.py new <slug> when <slug>.env exists without --overwrite exits 1 and preserves existing .env."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    fake_home = tmp_path / "home"
    fake_home.mkdir()

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", fake_home)
    monkeypatch.setattr(manage, "USER_HOME_DIR", fake_home)

    env_dir = repo_dir / "environments"
    env_dir.mkdir(parents=True)
    existing_env = env_dir / "my-agent.env"
    original_content = (
        "TELEGRAM_BOT_TOKEN=original_token_secret\n"
        f"PROJECT_DIR={fake_home / 'orig_proj'}\n"
        "TELEGRAM_ALLOWED_USERS=111,222\n"
        "DEFAULT_MODEL=pro\n"
        "ENABLE_VOICE=true\n"
        "LOG_LEVEL=DEBUG\n"
    )
    existing_env.write_text(original_content)
    existing_env.chmod(0o600)

    args = MagicMock()
    args.slug = "my-agent"
    args.token = "999999:NEW_DIFFERENT_TOKEN"
    args.project_dir = str(fake_home / "different_proj")
    args.allowed_users = "333,444"
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = True

    with pytest.raises(SystemExit) as exc_info:
        manage.cmd_new(args)

    assert exc_info.value.code == 1
    captured = capsys.readouterr()
    assert "Error: Agent configuration for 'my-agent' already exists. Use --overwrite to replace." in captured.out

    # Assert pre-existing configuration file remains completely intact and unmodified
    assert existing_env.read_text() == original_content
    # Assert different_proj was not created
    assert not (fake_home / "different_proj").exists()


def test_edge_wiz_02_rerun_existing_slug_in_user_config_dir_without_overwrite_preserves_env(
    tmp_path, monkeypatch, capsys
):
    """[EDGE-WIZ-02] Re-running manage.py new <slug> when <slug>.env exists in user config dir without --overwrite exits 1 and preserves existing .env."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    fake_home = tmp_path / "home"
    fake_home.mkdir()

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", fake_home)
    monkeypatch.setattr(manage, "USER_HOME_DIR", fake_home)

    user_config_dir = fake_home / ".config" / "agy-telemote"
    user_config_dir.mkdir(parents=True)
    existing_env = user_config_dir / "user-agent.env"
    original_content = (
        "TELEGRAM_BOT_TOKEN=user_token_secret\n"
        f"PROJECT_DIR={fake_home / 'user_proj'}\n"
    )
    existing_env.write_text(original_content)

    args = MagicMock()
    args.slug = "user-agent"
    args.token = "123456:OTHER_TOKEN"
    args.project_dir = str(fake_home / "other_proj")
    args.allowed_users = "123456"
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = True

    with pytest.raises(SystemExit) as exc_info:
        manage.cmd_new(args)

    assert exc_info.value.code == 1
    captured = capsys.readouterr()
    assert "Error: Agent configuration for 'user-agent' already exists. Use --overwrite to replace." in captured.out
    assert existing_env.read_text() == original_content


@patch("manage.run_systemctl")
@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True, bot_username="InteractiveBot"))
def test_edge_wiz_02_interactive_explicit_project_dir_precedence(
    mock_token, mock_systemctl, tmp_path, monkeypatch
):
    """[EDGE-WIZ-02] Interactive mode: explicit --project-dir skips prompt and takes precedence over WORKSPACE_ROOT / 'default'."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    fake_home = tmp_path / "home"
    fake_home.mkdir()

    ws_root = tmp_path / "interactive_ws"
    ws_root.mkdir()
    default_ws_proj = ws_root / "default"

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", fake_home)
    monkeypatch.setattr(manage, "USER_HOME_DIR", fake_home)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: True)
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: True)
    monkeypatch.setenv("WORKSPACE_ROOT", str(ws_root))

    args = MagicMock()
    args.slug = "interactive-agent"
    args.token = "123456:VALID_TOKEN"
    args.allowed_users = "123456"
    args.project_dir = "~/interactive-custom-proj"
    args.model = "flash"
    args.overwrite = False
    args.create_project_dir = True

    ret = manage.cmd_new(args)
    assert ret == 0

    expected_proj = (fake_home / "interactive-custom-proj").resolve()
    assert expected_proj.is_dir()
    assert not default_ws_proj.exists()

    env_file = manage.get_default_env_dir() / "interactive-agent.env"
    assert env_file.is_file()
    assert f"PROJECT_DIR={expected_proj}" in env_file.read_text()


# --- Ticket 02: Host-First Assistant Secret Hygiene & Reserved Hub Guard in manage.py attach ---


def _setup_attach_repo_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir(exist_ok=True)
    (repo_dir / "pyproject.toml").touch()
    template_dir = repo_dir / "assets" / "plugin-template"
    template_dir.mkdir(parents=True, exist_ok=True)
    (template_dir / "plugin.json").write_text('{"name": "agy-telemote"}\n', encoding="utf-8")
    (template_dir / "rules").mkdir(exist_ok=True)
    (template_dir / "rules" / "AGENTS.md").write_text("# Operational Rules\n", encoding="utf-8")

    home_dir = tmp_path / "home"
    home_dir.mkdir(exist_ok=True)

    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(config, "USER_HOME_DIR", home_dir)
    monkeypatch.setattr(manage, "USER_HOME_DIR", home_dir)
    monkeypatch.setattr(config, "ASSISTANT_HUB_ROOT", None, raising=False)
    monkeypatch.setattr(config, "EXCHANGE_DIR", None, raising=False)
    return repo_dir, home_dir


def _scaffold_assistant_project(
    hub_dir: Path,
    slug: str,
    *,
    with_git: bool = True,
    with_soul: bool = True,
    with_user_md: bool = True,
) -> Path:
    hub_dir.mkdir(parents=True, exist_ok=True)
    if with_user_md:
        shared_dir = hub_dir / "shared"
        shared_dir.mkdir(exist_ok=True)
        user_md = shared_dir / "USER.md"
        if not user_md.exists():
            user_md.write_text("# User Profile\nName: Alex\n", encoding="utf-8")

    project_dir = hub_dir / slug
    project_dir.mkdir(parents=True, exist_ok=True)
    if with_git:
        (project_dir / ".git").mkdir(exist_ok=True)
    rules_dir = project_dir / ".agents" / "rules"
    rules_dir.mkdir(parents=True, exist_ok=True)
    (rules_dir / "01-identity.md").write_text(
        "---\ntrigger: always_on\n---\n# Identity\nAssistant.\n",
        encoding="utf-8",
    )
    if with_soul:
        (rules_dir / "02-soul.md").write_text(
            "---\ntrigger: always_on\n---\n# Soul\nHelpful and concise.\n",
            encoding="utf-8",
        )
    user_ref = (hub_dir / "shared" / "USER.md").resolve()
    (project_dir / "AGENTS.md").write_text(
        f"# {slug}\n@[User]({user_ref})\n",
        encoding="utf-8",
    )
    return project_dir


def test_attach_exports_ensure_project_gitignore_in_all():
    """ensure_project_gitignore and build_parser are exported in manage.__all__."""
    assert "ensure_project_gitignore" in manage.__all__
    assert callable(manage.ensure_project_gitignore)


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True, bot_username="MayaBot"))
def test_attach_ln_01_assistant_host_only_env_and_gitignore(mock_token, tmp_path, monkeypatch):
    """[ATCH-LN-01] --assistant stores .env exclusively in host config with LOCK_SINGLE_PROJECT=true and updates .gitignore."""
    _setup_attach_repo_env(tmp_path, monkeypatch)
    hub_dir = tmp_path / "my-assistants"
    maya_dir = _scaffold_assistant_project(hub_dir, "maya")

    cli_argv = [
        "manage.py",
        "attach",
        str(maya_dir),
        "--slug",
        "maya",
        "--token",
        "123:ABC",
        "--allowed-users",
        "12345",
        "--assistant",
    ]
    with patch("sys.argv", cli_argv):
        ret = manage.main()
    assert ret == 0

    plugin_dir = maya_dir / ".agents" / "plugins" / "agy-telemote"
    assert (plugin_dir / "plugin.json").is_file()
    gateway_dir = maya_dir / ".gateway"
    assert gateway_dir.is_dir()
    if os.name != "nt":
        assert stat.S_IMODE(gateway_dir.stat().st_mode) == 0o700

    assert not (maya_dir / ".env").exists()

    host_env = manage.get_default_env_dir() / "maya.env"
    assert host_env.is_file()
    if os.name != "nt":
        assert stat.S_IMODE(host_env.stat().st_mode) == 0o600
    host_text = host_env.read_text(encoding="utf-8")
    assert f"PROJECT_DIR={maya_dir.resolve()}" in host_text
    assert "LOCK_SINGLE_PROJECT=true" in host_text

    gitignore_lines = (maya_dir / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert ".gateway/" in gitignore_lines
    assert ".env" in gitignore_lines


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True, bot_username="WriterBot"))
def test_attach_ln_02_auto_detects_assistant_vs_ordinary_project(mock_token, tmp_path, monkeypatch):
    """[ATCH-LN-02] Auto-detected assistants use host-only .env with LOCK_SINGLE_PROJECT=true; ordinary projects keep local .env; both get dual .gitignore."""
    _setup_attach_repo_env(tmp_path, monkeypatch)
    hub_dir = tmp_path / "hub"
    writer_dir = _scaffold_assistant_project(hub_dir, "writer")

    # Standalone project with .agents/rules/01-identity.md (no hub) should also auto-detect as assistant
    standalone_assistant = tmp_path / "standalone-bot"
    (standalone_assistant / ".agents" / "rules").mkdir(parents=True)
    (standalone_assistant / ".agents" / "rules" / "01-identity.md").write_text(
        "---\ntrigger: always_on\n---\n# Identity\nStandalone.\n",
        encoding="utf-8",
    )

    web_app_dir = tmp_path / "projects" / "web-app"
    web_app_dir.mkdir(parents=True)

    for target, slug in [
        (writer_dir, "writer"),
        (standalone_assistant, "standalone-bot"),
    ]:
        with patch(
            "sys.argv",
            [
                "manage.py",
                "attach",
                str(target),
                "--slug",
                slug,
                "--token",
                "123:ABC",
                "--allowed-users",
                "12345",
            ],
        ):
            assert manage.main() == 0

        assert not (target / ".env").exists()
        host_env = manage.get_default_env_dir() / f"{slug}.env"
        assert host_env.is_file()
        assert "LOCK_SINGLE_PROJECT=true" in host_env.read_text(encoding="utf-8")
        gi_lines = (target / ".gitignore").read_text(encoding="utf-8").splitlines()
        assert ".gateway/" in gi_lines
        assert ".env" in gi_lines

    with patch(
        "sys.argv",
        [
            "manage.py",
            "attach",
            str(web_app_dir),
            "--slug",
            "web-app",
            "--token",
            "456:DEF",
            "--allowed-users",
            "67890",
        ],
    ):
        assert manage.main() == 0

    local_env = web_app_dir / ".env"
    assert local_env.is_file()
    if os.name != "nt":
        assert stat.S_IMODE(local_env.stat().st_mode) == 0o600
    assert (manage.get_default_env_dir() / "web-app.env").is_file()
    web_gi_lines = (web_app_dir / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert ".gateway/" in web_gi_lines
    assert ".env" in web_gi_lines


def test_edge_attach_ln_01_idempotent_reattach_preserves_host_config_via_find_agent_config(tmp_path, monkeypatch):
    """[EDGE-ATCH-LN-01] Idempotent re-attach resolves ~/.config/agy-telemote/maya.env via find_agent_config without creating local .env or duplicates."""
    repo_dir, home_dir = _setup_attach_repo_env(tmp_path, monkeypatch)
    hub_dir = tmp_path / "hub"
    maya_dir = _scaffold_assistant_project(hub_dir, "maya")
    (maya_dir / ".agents" / "plugins" / "agy-telemote").mkdir(parents=True)
    (maya_dir / ".agents" / "plugins" / "agy-telemote" / "plugin.json").write_text(
        '{"name": "existing"}\n',
        encoding="utf-8",
    )
    original_gitignore = ".gateway/\n.env\n"
    (maya_dir / ".gitignore").write_text(original_gitignore, encoding="utf-8")

    user_cfg_dir = home_dir / ".config" / "agy-telemote"
    user_cfg_dir.mkdir(parents=True)
    user_host_env = user_cfg_dir / "maya.env"
    original_env = "TELEGRAM_BOT_TOKEN=keep_tok\nCUSTOM_KEY=keep\nLOCK_SINGLE_PROJECT=true\n"
    user_host_env.write_text(original_env, encoding="utf-8")
    if os.name != "nt":
        os.chmod(user_host_env, 0o644)

    with patch("sys.argv", ["manage.py", "attach", str(maya_dir), "--slug", "maya"]):
        assert manage.main() == 0

    assert not (maya_dir / ".env").exists()
    assert not (repo_dir / "environments" / "maya.env").exists()
    assert user_host_env.read_text(encoding="utf-8") == original_env
    if os.name != "nt":
        assert stat.S_IMODE(user_host_env.stat().st_mode) == 0o600
    assert (maya_dir / ".gitignore").read_text(encoding="utf-8") == original_gitignore


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True, bot_username="HubBot"))
def test_edge_attach_ln_02_no_lock_override_and_non_hub_shared_exchange(mock_token, tmp_path, monkeypatch):
    """[EDGE-ATCH-LN-02] --no-lock-single-project sets LOCK_SINGLE_PROJECT=false while keeping host-only .env; non-hub shared/exchange attach cleanly."""
    _setup_attach_repo_env(tmp_path, monkeypatch)
    hub_dir = tmp_path / "hub"
    hub_bot = _scaffold_assistant_project(hub_dir, "hub-bot")

    with patch(
        "sys.argv",
        [
            "manage.py",
            "attach",
            str(hub_bot),
            "--slug",
            "hub-bot",
            "--token",
            "123:ABC",
            "--allowed-users",
            "12345",
            "--assistant",
            "--no-lock-single-project",
        ],
    ):
        assert manage.main() == 0

    assert not (hub_bot / ".env").exists()
    hub_bot_env = manage.get_default_env_dir() / "hub-bot.env"
    assert hub_bot_env.is_file()
    assert "LOCK_SINGLE_PROJECT=false" in hub_bot_env.read_text(encoding="utf-8")

    repos_dir = tmp_path / "repos"
    plain_shared = repos_dir / "shared"
    plain_exchange = repos_dir / "exchange"
    plain_shared.mkdir(parents=True)
    plain_exchange.mkdir(parents=True)

    for target, slug in [(plain_shared, "plain-shared"), (plain_exchange, "plain-exchange")]:
        with patch(
            "sys.argv",
            [
                "manage.py",
                "attach",
                str(target),
                "--slug",
                slug,
                "--token",
                "789:XYZ",
                "--allowed-users",
                "54321",
            ],
        ):
            assert manage.main() == 0
        assert (target / ".env").is_file()


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True, bot_username="MayaBot"))
def test_edge_attach_ln_03_legacy_local_env_warns_non_destructively_and_equivalent_gitignore(
    mock_token, tmp_path, monkeypatch, capsys
):
    """[EDGE-ATCH-LN-03] Legacy local .env emits [WARN] untouched; equivalent .gitignore without trailing newline is recognized idempotently."""
    _setup_attach_repo_env(tmp_path, monkeypatch)
    hub_dir = tmp_path / "hub"
    maya_dir = _scaffold_assistant_project(hub_dir, "maya")
    legacy_env = maya_dir / ".env"
    legacy_env.write_text("LEGACY=1\n", encoding="utf-8")
    original_gitignore = "/.env # secrets\n.gateway"
    (maya_dir / ".gitignore").write_text(original_gitignore, encoding="utf-8")

    with patch(
        "sys.argv",
        [
            "manage.py",
            "attach",
            str(maya_dir),
            "--slug",
            "maya",
            "--token",
            "123:ABC",
            "--allowed-users",
            "12345",
            "--assistant",
            "--overwrite",
        ],
    ):
        assert manage.main() == 0

    captured = capsys.readouterr()
    assert "[WARN]" in captured.out
    assert ".env" in captured.out
    assert legacy_env.is_file()
    assert legacy_env.read_text(encoding="utf-8") == "LEGACY=1\n"

    host_env = manage.get_default_env_dir() / "maya.env"
    assert host_env.is_file()
    if os.name != "nt":
        assert stat.S_IMODE(host_env.stat().st_mode) == 0o600
    host_text = host_env.read_text(encoding="utf-8")
    assert "TELEGRAM_BOT_TOKEN=123:ABC" in host_text
    assert "LOCK_SINGLE_PROJECT=true" in host_text
    assert "LEGACY=1" not in host_text

    assert (maya_dir / ".gitignore").read_text(encoding="utf-8") == original_gitignore


def test_ensure_project_gitignore_appends_with_missing_trailing_newline(tmp_path):
    """ensure_project_gitignore inserts a newline before appending missing rules when file lacks trailing newline."""
    proj = tmp_path / "proj"
    proj.mkdir()
    gi = proj / ".gitignore"
    gi.write_text("node_modules", encoding="utf-8")

    manage.ensure_project_gitignore(proj)
    assert gi.read_text(encoding="utf-8") == "node_modules\n.gateway/\n.env\n"

    manage.ensure_project_gitignore(proj)
    assert gi.read_text(encoding="utf-8") == "node_modules\n.gateway/\n.env\n"


@pytest.mark.parametrize("create_flag", [False, True])
def test_err_attach_ln_01_reserved_hub_directories_and_symlinks_fail_closed(
    create_flag, tmp_path, monkeypatch, capsys
):
    """[ERR-ATCH-LN-01] Reserved Hub Directories, descendants, and internal/external symlinks fail closed before any disk mutation."""
    _setup_attach_repo_env(tmp_path, monkeypatch)
    hub_dir = tmp_path / "hub"
    shared_dir = hub_dir / "shared"
    knowledge_dir = shared_dir / "knowledge"
    exchange_dir = hub_dir / "exchange"
    drafts_dir = exchange_dir / "drafts"
    knowledge_dir.mkdir(parents=True)
    drafts_dir.mkdir(parents=True)
    (shared_dir / "USER.md").write_text("# User\n", encoding="utf-8")

    alias_shared = hub_dir / "alias-shared"
    alias_shared.symlink_to(shared_dir, target_is_directory=True)
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    ext_exchange = outside_dir / "ext-exchange"
    ext_exchange.symlink_to(drafts_dir, target_is_directory=True)

    targets = [
        shared_dir,
        exchange_dir,
        knowledge_dir,
        drafts_dir,
        alias_shared,
        ext_exchange,
    ]
    if create_flag:
        targets.append(shared_dir / "new-subdir")

    for idx, target in enumerate(targets):
        slug = f"bad-target-{idx}"
        argv = [
            "manage.py",
            "attach",
            str(target),
            "--slug",
            slug,
            "--token",
            "123:ABC",
            "--allowed-users",
            "12345",
        ]
        if create_flag:
            argv.append("--create-project-dir")

        with patch("sys.argv", argv):
            with pytest.raises(SystemExit) as exc:
                manage.main()
            assert exc.value.code == 1

        captured = capsys.readouterr()
        assert "Reserved Hub Directory" in captured.out
        assert not (manage.get_default_env_dir() / f"{slug}.env").exists()
        for forbidden in (".agents", ".gateway", ".gitignore", ".env"):
            assert not (target / forbidden).exists()
        if target.name == "new-subdir":
            assert not target.exists()


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True, bot_username="DraftBot"))
def test_err_attach_ln_02_strict_aborts_before_mutation_while_non_strict_warns(
    mock_token, tmp_path, monkeypatch, capsys
):
    """[ERR-ATCH-LN-02] --assistant --strict prints [FAIL] and exits 1 before mutations; non-strict prints [WARN] and succeeds."""
    _setup_attach_repo_env(tmp_path, monkeypatch)
    hub_dir = tmp_path / "hub"
    draft_bot = _scaffold_assistant_project(hub_dir, "draft-bot", with_git=False, with_soul=False)

    with patch(
        "sys.argv",
        [
            "manage.py",
            "attach",
            str(draft_bot),
            "--slug",
            "draft-bot",
            "--token",
            "123:ABC",
            "--allowed-users",
            "12345",
            "--assistant",
            "--strict",
        ],
    ):
        with pytest.raises(SystemExit) as exc:
            manage.main()
        assert exc.value.code == 1

    strict_out = capsys.readouterr().out
    assert "[FAIL]" in strict_out
    assert not (draft_bot / ".agents" / "plugins" / "agy-telemote").exists()
    assert not (draft_bot / ".gateway").exists()
    assert not (draft_bot / ".gitignore").exists()
    assert not (manage.get_default_env_dir() / "draft-bot.env").exists()

    with patch(
        "sys.argv",
        [
            "manage.py",
            "attach",
            str(draft_bot),
            "--slug",
            "draft-bot",
            "--token",
            "123:ABC",
            "--allowed-users",
            "12345",
            "--assistant",
        ],
    ):
        assert manage.main() == 0

    non_strict_out = capsys.readouterr().out
    assert "[WARN]" in non_strict_out
    assert (draft_bot / ".agents" / "plugins" / "agy-telemote" / "plugin.json").is_file()
    assert (draft_bot / ".gateway").is_dir()
    assert not (draft_bot / ".env").exists()
    assert (manage.get_default_env_dir() / "draft-bot.env").is_file()


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True, bot_username="MayaBot"))
def test_err_attach_ln_03_unwritable_host_env_and_gitignore_permission_error(
    mock_token, tmp_path, monkeypatch, capsys
):
    """[ERR-ATCH-LN-03] Unwritable host env fails with exit 1 without local .env fallback; .gitignore PermissionError warns cleanly without .tmp artifacts."""
    _setup_attach_repo_env(tmp_path, monkeypatch)
    hub_dir = tmp_path / "hub"
    maya_dir = _scaffold_assistant_project(hub_dir, "maya")

    def fail_host_write(target_file: Path, content: str) -> None:
        raise PermissionError(f"Permission denied: {target_file}")

    monkeypatch.setattr(manage, "write_secure_env_file", fail_host_write)
    with patch(
        "sys.argv",
        [
            "manage.py",
            "attach",
            str(maya_dir),
            "--slug",
            "maya",
            "--token",
            "123:ABC",
            "--allowed-users",
            "12345",
            "--assistant",
        ],
    ):
        with pytest.raises(SystemExit) as exc:
            manage.main()
        assert exc.value.code == 1

    assert not (maya_dir / ".env").exists()
    capsys.readouterr()

    # Now restore write_secure_env_file and make .gitignore read-only
    monkeypatch.undo()
    _setup_attach_repo_env(tmp_path, monkeypatch)
    gi_file = maya_dir / ".gitignore"
    gi_file.write_text("# locked\n", encoding="utf-8")
    if os.name != "nt":
        os.chmod(gi_file, 0o444)

    try:
        with patch(
            "sys.argv",
            [
                "manage.py",
                "attach",
                str(maya_dir),
                "--slug",
                "maya",
                "--token",
                "123:ABC",
                "--allowed-users",
                "12345",
                "--assistant",
            ],
        ):
            assert manage.main() == 0
    finally:
        if os.name != "nt" and gi_file.exists():
            os.chmod(gi_file, 0o644)

    warn_out = capsys.readouterr().out
    assert "warn" in warn_out.lower()
    assert ".gitignore" in warn_out
    assert not list(maya_dir.glob("*.tmp"))
    assert not list(maya_dir.glob(".*.tmp"))


def test_err_attach_ln_04_conflicting_lock_flags_fail_at_parse_time(tmp_path):
    """[ERR-ATCH-LN-04] Conflicting --lock-single-project and --no-lock-single-project fail closed with SystemExit(2)."""
    parser = manage.build_parser()
    with pytest.raises(SystemExit) as exc:
        parser.parse_args(
            [
                "attach",
                str(tmp_path / "maya"),
                "--slug",
                "maya",
                "--token",
                "123:ABC",
                "--allowed-users",
                "12345",
                "--lock-single-project",
                "--no-lock-single-project",
            ]
        )
    assert exc.value.code == 2


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True, bot_username="MayaBot"))
def test_wiz_ln_01_new_assistant_warns_non_blocking_and_writes_host_only_env(
    mock_token, tmp_path, monkeypatch, capsys
):
    """[WIZ-LN-01] manage.py new --assistant warns non-blockingly on missing soul rule and writes host-only 0600 .env."""
    _setup_attach_repo_env(tmp_path, monkeypatch)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: False)
    monkeypatch.setattr(manage, "verify_agy_binary", lambda path=None: (True, "OK"))
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: False)

    hub_dir = tmp_path / "hub"
    maya_dir = _scaffold_assistant_project(hub_dir, "maya", with_soul=False)

    with patch(
        "sys.argv",
        [
            "manage.py",
            "new",
            "maya",
            "--token",
            "123:ABC",
            "--project-dir",
            str(maya_dir),
            "--allowed-users",
            "12345",
            "--assistant",
        ],
    ):
        assert manage.main() == 0

    out = capsys.readouterr().out
    assert "[WARN]" in out
    assert "02-soul.md" in out
    assert (maya_dir / ".gateway").is_dir()
    assert not (maya_dir / ".env").exists()

    host_env = manage.get_default_env_dir() / "maya.env"
    assert host_env.is_file()
    if os.name != "nt":
        assert stat.S_IMODE(host_env.stat().st_mode) == 0o600
    host_text = host_env.read_text(encoding="utf-8")
    assert f"PROJECT_DIR={maya_dir.resolve()}" in host_text
    assert "LOCK_SINGLE_PROJECT=true" in host_text


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True, bot_username="ProjBot"))
def test_edge_wiz_ln_01_lock_flags_ordinary_and_assistant_no_lock(
    mock_token, tmp_path, monkeypatch, capsys
):
    """[EDGE-WIZ-LN-01] --lock-single-project sets true on ordinary project; --assistant --no-lock-single-project sets false while running audit."""
    _setup_attach_repo_env(tmp_path, monkeypatch)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: False)
    monkeypatch.setattr(manage, "verify_agy_binary", lambda path=None: (True, "OK"))
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: False)

    ordinary_dir = tmp_path / "projects" / "app"
    ordinary_dir.mkdir(parents=True)

    with patch(
        "sys.argv",
        [
            "manage.py",
            "new",
            "app",
            "--token",
            "123:ABC",
            "--project-dir",
            str(ordinary_dir),
            "--allowed-users",
            "12345",
            "--lock-single-project",
        ],
    ):
        assert manage.main() == 0

    app_env = manage.get_default_env_dir() / "app.env"
    assert app_env.is_file()
    assert "LOCK_SINGLE_PROJECT=true" in app_env.read_text(encoding="utf-8")
    assert not (ordinary_dir / ".env").exists()
    capsys.readouterr()

    hub_dir = tmp_path / "hub"
    maya_dir = _scaffold_assistant_project(hub_dir, "maya", with_soul=False)
    with patch(
        "sys.argv",
        [
            "manage.py",
            "new",
            "maya",
            "--token",
            "456:DEF",
            "--project-dir",
            str(maya_dir),
            "--allowed-users",
            "12345",
            "--assistant",
            "--no-lock-single-project",
        ],
    ):
        assert manage.main() == 0

    maya_out = capsys.readouterr().out
    assert "[WARN]" in maya_out
    assert not (maya_dir / ".env").exists()
    maya_env = manage.get_default_env_dir() / "maya.env"
    assert maya_env.is_file()
    assert "LOCK_SINGLE_PROJECT=false" in maya_env.read_text(encoding="utf-8")


@patch("manage.run_systemctl")
@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True, bot_username="GuardBot"))
def test_err_wiz_ln_01_reserved_hub_dirs_and_strict_audit_fail_closed(
    mock_token, mock_systemctl, tmp_path, monkeypatch, capsys
):
    """[ERR-WIZ-LN-01] Reserved Hub Directories and --assistant --strict audit failures abort with code 1 before any mutations."""
    _setup_attach_repo_env(tmp_path, monkeypatch)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: True)
    monkeypatch.setattr(manage, "verify_agy_binary", lambda path=None: (True, "OK"))
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: False)

    hub_dir = tmp_path / "hub"
    shared_dir = hub_dir / "shared"
    exchange_dir = hub_dir / "exchange"
    shared_dir.mkdir(parents=True)
    exchange_dir.mkdir(parents=True)
    (shared_dir / "USER.md").write_text("# User\n", encoding="utf-8")

    alias_shared = hub_dir / "alias-shared"
    alias_shared.symlink_to(shared_dir, target_is_directory=True)
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    ext_shared = outside_dir / "ext-shared"
    ext_shared.symlink_to(shared_dir, target_is_directory=True)

    for idx, target in enumerate([shared_dir, exchange_dir, alias_shared, ext_shared, shared_dir / "new-sub"]):
        slug = f"bad-hub-{idx}"
        argv = [
            "manage.py",
            "new",
            slug,
            "--token",
            "123:ABC",
            "--project-dir",
            str(target),
            "--allowed-users",
            "12345",
        ]
        if target.name == "new-sub":
            argv.append("--create-project-dir")
        with patch("sys.argv", argv):
            with pytest.raises(SystemExit) as exc:
                manage.main()
            assert exc.value.code == 1

        out = capsys.readouterr().out
        assert "Reserved Hub Directory" in out
        assert not (target / ".gateway").exists()
        assert not (manage.get_default_env_dir() / f"{slug}.env").exists()
        if target.name == "new-sub":
            assert not target.exists()

    broken_dir = _scaffold_assistant_project(hub_dir, "broken", with_git=False)
    (broken_dir / "AGENTS.md").unlink()

    with patch(
        "sys.argv",
        [
            "manage.py",
            "new",
            "broken",
            "--token",
            "123:ABC",
            "--project-dir",
            str(broken_dir),
            "--allowed-users",
            "12345",
            "--assistant",
            "--strict",
        ],
    ):
        with pytest.raises(SystemExit) as exc:
            manage.main()
        assert exc.value.code == 1

    strict_out = capsys.readouterr().out
    assert "[FAIL]" in strict_out
    assert not (broken_dir / ".gateway").exists()
    assert not (broken_dir / ".env").exists()
    assert not (manage.get_default_env_dir() / "broken.env").exists()
    assert not any(call.args and call.args[0] in ("enable", "start") for call in mock_systemctl.call_args_list)


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True, bot_username="SysBot"))
def test_err_wiz_ln_02_conflicting_lock_flags_and_unavailable_systemctl(
    mock_token, tmp_path, monkeypatch, capsys
):
    """[ERR-WIZ-LN-02] Conflicting lock flags fail with SystemExit(2); unavailable/failing systemctl warns and exits 0 while persisting host .env."""
    _setup_attach_repo_env(tmp_path, monkeypatch)
    monkeypatch.setattr(manage, "verify_agy_binary", lambda path=None: (True, "OK"))
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: False)

    hub_dir = tmp_path / "hub"
    uncreated_dir = hub_dir / "never-touched"
    parser = manage.build_parser()
    with pytest.raises(SystemExit) as exc:
        parser.parse_args(
            [
                "new",
                "maya",
                "--token",
                "123:ABC",
                "--project-dir",
                str(uncreated_dir),
                "--allowed-users",
                "12345",
                "--lock-single-project",
                "--no-lock-single-project",
            ]
        )
    assert exc.value.code == 2
    assert not uncreated_dir.exists()
    assert not (manage.get_default_env_dir() / "maya.env").exists()

    maya_dir = _scaffold_assistant_project(hub_dir, "maya")
    monkeypatch.setattr(manage, "is_systemd_available", lambda: False)
    with patch(
        "sys.argv",
        [
            "manage.py",
            "new",
            "maya",
            "--token",
            "123:ABC",
            "--project-dir",
            str(maya_dir),
            "--allowed-users",
            "12345",
            "--assistant",
        ],
    ):
        assert manage.main() == 0

    out_unavail = capsys.readouterr().out
    assert "warning" in out_unavail.lower()
    assert "systemd" in out_unavail.lower()
    assert not (maya_dir / ".env").exists()
    maya_env = manage.get_default_env_dir() / "maya.env"
    assert maya_env.is_file()
    if os.name != "nt":
        assert stat.S_IMODE(maya_env.stat().st_mode) == 0o600
    assert "LOCK_SINGLE_PROJECT=true" in maya_env.read_text(encoding="utf-8")

    maya2_dir = _scaffold_assistant_project(hub_dir, "maya2")
    monkeypatch.setattr(manage, "is_systemd_available", lambda: True)

    def fail_systemctl(action: str, slug: str, check: bool = True):
        raise subprocess.CalledProcessError(1, ["systemctl", "--user", action, f"agy-telemote@{slug}"], stderr="bus error")

    monkeypatch.setattr(manage, "run_systemctl", fail_systemctl)
    with patch(
        "sys.argv",
        [
            "manage.py",
            "new",
            "maya2",
            "--token",
            "123:ABC",
            "--project-dir",
            str(maya2_dir),
            "--allowed-users",
            "12345",
            "--assistant",
        ],
    ):
        assert manage.main() == 0

    out_fail = capsys.readouterr().out
    assert "warning" in out_fail.lower()
    assert "systemd" in out_fail.lower()
    assert not (maya2_dir / ".env").exists()
    maya2_env = manage.get_default_env_dir() / "maya2.env"
    assert maya2_env.is_file()
    if os.name != "nt":
        assert stat.S_IMODE(maya2_env.stat().st_mode) == 0o600
    assert "LOCK_SINGLE_PROJECT=true" in maya2_env.read_text(encoding="utf-8")


# --- Ticket 04: Read-Only manage.py doctor Audit Subcommand & Passive IDE Reminder ---


def _write_host_env_for_doctor(
    env_path: Path,
    content: str,
    *,
    mode: int = 0o600,
) -> Path:
    env_path.parent.mkdir(parents=True, exist_ok=True)
    env_path.write_text(content, encoding="utf-8")
    if os.name != "nt":
        os.chmod(env_path, mode)
    return env_path


def test_dr_ln_01_doctor_healthy_assistant_and_project_dir_override(tmp_path, monkeypatch, capsys):
    """[DR-LN-01] Healthy assistant resolves PROJECT_DIR (or WORKSPACE_ROOT/default or --project-dir ~/...) and prints [PASS] with exit 0 and zero disk mutations."""
    assert "cmd_doctor" in manage.__all__
    assert callable(manage.cmd_doctor)

    _, home_dir = _setup_attach_repo_env(tmp_path, monkeypatch)
    hub_dir = tmp_path / "hub"
    maya_dir = _scaffold_assistant_project(hub_dir, "maya")
    gitignore_path = maya_dir / ".gitignore"
    gitignore_text = ".gateway/\n.env\n"
    gitignore_path.write_text(gitignore_text, encoding="utf-8")

    host_env = _write_host_env_for_doctor(
        manage.get_default_env_dir() / "maya.env",
        f"TELEGRAM_BOT_TOKEN=123:ABC\nPROJECT_DIR={maya_dir}\nLOCK_SINGLE_PROJECT=true\n",
        mode=0o600,
    )
    host_env_before = host_env.read_bytes()

    for argv in (["manage.py", "doctor", "maya"], ["manage.py", "doctor", "maya", "--strict"]):
        with patch("sys.argv", argv):
            assert manage.main() == 0
        out = capsys.readouterr().out
        assert "[PASS]" in out
        assert "[WARN]" not in out
        assert "[FAIL]" not in out
        assert "[INFO]" not in out
        assert "host_env_permissions" in out
        assert "gitignore_hygiene" in out
        assert "no_local_env" in out

    assert not (maya_dir / ".env").exists()
    assert gitignore_path.read_text(encoding="utf-8") == gitignore_text
    assert host_env.read_bytes() == host_env_before

    # WORKSPACE_ROOT / "default" fallback when PROJECT_DIR is absent
    ws_root = tmp_path / "ws-root"
    ws_default = _scaffold_assistant_project(ws_root, "default")
    (ws_default / ".gitignore").write_text(".gateway/\n.env\n", encoding="utf-8")
    _write_host_env_for_doctor(
        manage.get_default_env_dir() / "wsbot.env",
        f"TELEGRAM_BOT_TOKEN=123:ABC\nWORKSPACE_ROOT={ws_root}\n",
        mode=0o600,
    )
    with patch("sys.argv", ["manage.py", "doctor", "wsbot", "--strict"]):
        assert manage.main() == 0
    ws_out = capsys.readouterr().out
    assert str(ws_default.resolve()) in ws_out
    assert "[PASS]" in ws_out
    assert "[FAIL]" not in ws_out

    # --project-dir override with ~/ expansion
    override_hub = home_dir / "custom-hub"
    override_proj = _scaffold_assistant_project(override_hub, "override-maya")
    (override_proj / ".gitignore").write_text(".gateway/\n.env\n", encoding="utf-8")
    with patch(
        "sys.argv",
        ["manage.py", "doctor", "maya", "--project-dir", "~/custom-hub/override-maya", "--strict"],
    ):
        assert manage.main() == 0
    override_out = capsys.readouterr().out
    assert str(override_proj.resolve()) in override_out
    assert "[PASS]" in override_out
    assert "[FAIL]" not in override_out


def test_dr_ln_02_doctor_passive_ide_permission_grants_info_reminder(tmp_path, monkeypatch, capsys):
    """[DR-LN-02] Surfaces passive [INFO] Desktop IDE permissionGrants reminder when shared/knowledge or exchange exists without mutating IDE JSON."""
    _, home_dir = _setup_attach_repo_env(tmp_path, monkeypatch)
    hub_dir = tmp_path / "hub"
    maya_dir = _scaffold_assistant_project(hub_dir, "maya")
    (maya_dir / ".gitignore").write_text(".gateway/\n.env\n", encoding="utf-8")
    (hub_dir / "shared" / "knowledge").mkdir(parents=True, exist_ok=True)
    (hub_dir / "exchange").mkdir(parents=True, exist_ok=True)

    ide_projects_dir = home_dir / ".gemini" / "config" / "projects"
    ide_projects_dir.mkdir(parents=True, exist_ok=True)
    ide_json = ide_projects_dir / "abc.json"
    original_ide_bytes = b'{"workspace": "/tmp/other"}\n'
    ide_json.write_bytes(original_ide_bytes)

    _write_host_env_for_doctor(
        manage.get_default_env_dir() / "maya.env",
        f"TELEGRAM_BOT_TOKEN=123:ABC\nPROJECT_DIR={maya_dir}\n",
        mode=0o600,
    )

    for argv in (["manage.py", "doctor", "maya"], ["manage.py", "doctor", "maya", "--strict"]):
        with patch("sys.argv", argv):
            assert manage.main() == 0
        out = capsys.readouterr().out
        assert "[INFO]" in out
        assert "permissionGrants" in out
        assert "shared/knowledge" in out
        assert "exchange" in out
        assert "[WARN]" not in out
        assert "[FAIL]" not in out
        assert ide_json.read_bytes() == original_ide_bytes


def test_edge_dr_ln_01_doctor_non_strict_warns_while_strict_fails(tmp_path, monkeypatch, capsys):
    """[EDGE-DR-LN-01] Non-strict prints [WARN] and exits 0; --strict prints [FAIL] and exits 1."""
    _setup_attach_repo_env(tmp_path, monkeypatch)
    hub_dir = tmp_path / "hub"
    maya_dir = _scaffold_assistant_project(hub_dir, "maya", with_soul=False)
    (maya_dir / ".gitignore").write_text(".gateway/\n.env\n", encoding="utf-8")
    (maya_dir / ".agents" / "rules.json").write_text('{"legacy": true}\n', encoding="utf-8")

    _write_host_env_for_doctor(
        manage.get_default_env_dir() / "maya.env",
        f"TELEGRAM_BOT_TOKEN=123:ABC\nPROJECT_DIR={maya_dir}\n",
        mode=0o600,
    )

    with patch("sys.argv", ["manage.py", "doctor", "maya"]):
        assert manage.main() == 0
    warn_out = capsys.readouterr().out
    assert "[WARN]" in warn_out
    assert "[FAIL]" not in warn_out
    assert "02-soul.md" in warn_out
    assert "rules.json" in warn_out

    with patch("sys.argv", ["manage.py", "doctor", "maya", "--strict"]):
        with pytest.raises(SystemExit) as exc:
            manage.main()
        assert exc.value.code == 1
    fail_out = capsys.readouterr().out
    assert "[FAIL]" in fail_out
    assert "02-soul.md" in fail_out
    assert "rules.json" in fail_out


def test_edge_dr_ln_02_doctor_secret_hygiene_flags_all_three_hazards_read_only(tmp_path, monkeypatch, capsys):
    """[EDGE-DR-LN-02] Flags loose 0644 host .env, accidental local .env, and missing .env in .gitignore without mutating disk."""
    _setup_attach_repo_env(tmp_path, monkeypatch)
    hub_dir = tmp_path / "hub"
    maya_dir = _scaffold_assistant_project(hub_dir, "maya")
    gitignore_path = maya_dir / ".gitignore"
    gitignore_path.write_text(".gateway/\n", encoding="utf-8")

    local_env = maya_dir / ".env"
    local_env.write_text("SECRET=leak\n", encoding="utf-8")

    host_env = _write_host_env_for_doctor(
        manage.get_default_env_dir() / "maya.env",
        f"TELEGRAM_BOT_TOKEN=123:ABC\nPROJECT_DIR={maya_dir}\n",
        mode=0o644,
    )

    with patch("sys.argv", ["manage.py", "doctor", "maya"]):
        assert manage.main() == 0
    out = capsys.readouterr().out
    assert "[WARN] host_env_permissions:" in out
    assert "[WARN] no_local_env:" in out
    assert "[WARN] gitignore_hygiene:" in out

    assert local_env.is_file()
    assert local_env.read_text(encoding="utf-8") == "SECRET=leak\n"
    assert gitignore_path.read_text(encoding="utf-8") == ".gateway/\n"
    if os.name != "nt":
        assert stat.S_IMODE(host_env.stat().st_mode) == 0o644


def test_err_dr_ln_01_doctor_fail_closed_validation(tmp_path, monkeypatch, capsys):
    """[ERR-DR-LN-01] Invalid slug, unknown slug, protected path, Reserved Hub Directory, and missing Target Project fail closed with exit 1."""
    _setup_attach_repo_env(tmp_path, monkeypatch)
    hub_dir = tmp_path / "hub"
    maya_dir = _scaffold_assistant_project(hub_dir, "maya")
    shared_dir = hub_dir / "shared"
    exchange_dir = hub_dir / "exchange"
    exchange_dir.mkdir(parents=True, exist_ok=True)
    alias_shared = tmp_path / "alias-shared"
    alias_shared.symlink_to(shared_dir, target_is_directory=True)
    missing_dir = tmp_path / "missing-project"

    _write_host_env_for_doctor(
        manage.get_default_env_dir() / "maya.env",
        f"TELEGRAM_BOT_TOKEN=123:ABC\nPROJECT_DIR={maya_dir}\n",
        mode=0o600,
    )
    _write_host_env_for_doctor(
        manage.get_default_env_dir() / "etc-bot.env",
        "TELEGRAM_BOT_TOKEN=123:ABC\nPROJECT_DIR=/etc\n",
        mode=0o600,
    )
    _write_host_env_for_doctor(
        manage.get_default_env_dir() / "shared-bot.env",
        f"TELEGRAM_BOT_TOKEN=123:ABC\nPROJECT_DIR={shared_dir}\n",
        mode=0o600,
    )

    audit_calls: list[Path] = []
    real_audit = manage.audit_assistant_workspace

    def spy_audit(*args, **kwargs):
        audit_calls.append(Path(args[0]))
        return real_audit(*args, **kwargs)

    monkeypatch.setattr(manage, "audit_assistant_workspace", spy_audit)

    bad_invocations = [
        ["manage.py", "doctor", "bad/slug"],
        ["manage.py", "doctor", "unknown-slug"],
        ["manage.py", "doctor", "maya", "--project-dir", "/etc"],
        ["manage.py", "doctor", "etc-bot"],
        ["manage.py", "doctor", "maya", "--project-dir", str(shared_dir)],
        ["manage.py", "doctor", "maya", "--project-dir", str(exchange_dir)],
        ["manage.py", "doctor", "maya", "--project-dir", str(alias_shared)],
        ["manage.py", "doctor", "shared-bot"],
        ["manage.py", "doctor", "maya", "--project-dir", str(missing_dir)],
    ]

    for argv in bad_invocations:
        with patch("sys.argv", argv):
            with pytest.raises(SystemExit) as exc:
                manage.main()
            assert exc.value.code == 1
        out = capsys.readouterr().out
        assert "Error:" in out
        assert "Assistant Audit:" not in out

    assert audit_calls == []
    assert not missing_dir.exists()


def test_err_dr_ln_02_doctor_degrades_safely_on_unreadable_rule_broken_include_and_corrupt_skills(
    tmp_path, monkeypatch, capsys
):
    """[ERR-DR-LN-02] Degrades safely on PermissionError rule, broken @[...] include, and corrupt skills.json while reporting all checks."""
    _setup_attach_repo_env(tmp_path, monkeypatch)
    hub_dir = tmp_path / "hub"
    maya_dir = _scaffold_assistant_project(hub_dir, "maya")
    (maya_dir / ".gitignore").write_text(".gateway/\n.env\n", encoding="utf-8")

    identity_rule = maya_dir / ".agents" / "rules" / "01-identity.md"
    (maya_dir / "AGENTS.md").write_text(
        f"# maya\n@[User]({(tmp_path / 'missing' / 'USER.md').resolve()})\n",
        encoding="utf-8",
    )
    (maya_dir / ".agents" / "skills.json").write_text("{corrupt", encoding="utf-8")

    _write_host_env_for_doctor(
        manage.get_default_env_dir() / "maya.env",
        f"TELEGRAM_BOT_TOKEN=123:ABC\nPROJECT_DIR={maya_dir}\n",
        mode=0o600,
    )

    use_chmod = os.name != "nt" and getattr(os, "geteuid", lambda: 1)() != 0
    if use_chmod:
        os.chmod(identity_rule, 0o000)
    else:
        orig_read_text = Path.read_text

        def guarded_read_text(
            self: Path,
            encoding: str | None = None,
            errors: str | None = None,
            newline: str | None = None,
        ) -> str:
            if self == identity_rule:
                raise PermissionError(f"Permission denied: '{self}'")
            return orig_read_text(self, encoding=encoding, errors=errors, newline=newline)

        monkeypatch.setattr(Path, "read_text", guarded_read_text)
    try:
        with patch("sys.argv", ["manage.py", "doctor", "maya"]):
            assert manage.main() == 0
        warn_out = capsys.readouterr().out
        assert "[WARN] agents_md_and_user_include:" in warn_out
        assert "[WARN] identity_and_soul_rules:" in warn_out
        assert "[WARN] optional_skills_json:" in warn_out
        assert "[PASS] git_boundary:" in warn_out
        assert "[PASS] host_env_permissions:" in warn_out

        with patch("sys.argv", ["manage.py", "doctor", "maya", "--strict"]):
            with pytest.raises(SystemExit) as exc:
                manage.main()
            assert exc.value.code == 1
        fail_out = capsys.readouterr().out
        assert "[FAIL] agents_md_and_user_include:" in fail_out
        assert "[FAIL] identity_and_soul_rules:" in fail_out
        assert "[FAIL] optional_skills_json:" in fail_out
        assert "[PASS] git_boundary:" in fail_out
    finally:
        if use_chmod and identity_rule.exists():
            os.chmod(identity_rule, 0o644)


def test_err_dr_ln_01_doctor_blank_and_malformed_paths_fail_closed_and_subprocess_cli(
    tmp_path, monkeypatch, capsys
):
    """[ERR-DR-LN-01] Blank/malformed PROJECT_DIR, unknown tilde user, and real subprocess CLI invocations fail closed or exit 0 cleanly."""
    _setup_attach_repo_env(tmp_path, monkeypatch)
    hub_dir = tmp_path / "hub"
    maya_dir = _scaffold_assistant_project(hub_dir, "maya")
    (maya_dir / ".gitignore").write_text(".gateway/\n.env\n", encoding="utf-8")

    _write_host_env_for_doctor(
        manage.get_default_env_dir() / "maya.env",
        f"TELEGRAM_BOT_TOKEN=123:ABC\nPROJECT_DIR={maya_dir}\n",
        mode=0o600,
    )
    _write_host_env_for_doctor(
        manage.get_default_env_dir() / "blank-bot.env",
        "TELEGRAM_BOT_TOKEN=123:ABC\nPROJECT_DIR=   \n",
        mode=0o600,
    )
    _write_host_env_for_doctor(
        manage.get_default_env_dir() / "badtilde-bot.env",
        "TELEGRAM_BOT_TOKEN=123:ABC\nPROJECT_DIR=~nonexistent_user_xyz_999/proj\n",
        mode=0o600,
    )
    _write_host_env_for_doctor(
        manage.get_default_env_dir() / "nullbyte-bot.env",
        "TELEGRAM_BOT_TOKEN=123:ABC\nPROJECT_DIR=/tmp/bad\\0path\n",
        mode=0o600,
    )

    for argv in (
        ["manage.py", "doctor", "blank-bot"],
        ["manage.py", "doctor", "maya", "--project-dir", "   "],
        ["manage.py", "doctor", "badtilde-bot"],
        ["manage.py", "doctor", "maya", "--project-dir", "~nonexistent_user_xyz_999/proj"],
        ["manage.py", "doctor", "maya", "--project-dir", "/tmp/bad\x00path"],
    ):
        with patch("sys.argv", argv):
            with pytest.raises(SystemExit) as exc:
                manage.main()
            assert exc.value.code == 1
        assert "Error:" in capsys.readouterr().out

    # Real external subprocess CLI verification using isolated HOME config
    sub_home = tmp_path / "sub-home"
    sub_hub = sub_home / "assistants"
    sub_maya = _scaffold_assistant_project(sub_hub, "submaya")
    (sub_maya / ".gitignore").write_text(".gateway/\n.env\n", encoding="utf-8")
    unique_slug = f"doctor-subproc-{os.getpid()}"
    sub_env_file = sub_home / ".config" / "agy-telemote" / f"{unique_slug}.env"
    _write_host_env_for_doctor(
        sub_env_file,
        "TELEGRAM_BOT_TOKEN=123:ABC\nPROJECT_DIR=~/assistants/submaya\n",
        mode=0o600,
    )

    sub_env = os.environ.copy()
    sub_env["HOME"] = str(sub_home)
    manage_script = str(Path(manage.__file__).resolve())

    ok_res = subprocess.run(
        [sys.executable, manage_script, "doctor", unique_slug, "--strict"],
        capture_output=True,
        text=True,
        env=sub_env,
        timeout=15.0,
    )
    assert ok_res.returncode == 0
    assert "[PASS]" in ok_res.stdout
    assert "[FAIL]" not in ok_res.stdout

    # Mutate workspace to trigger warning vs --strict failure via subprocess
    (sub_maya / ".agents" / "rules" / "02-soul.md").unlink()
    warn_res = subprocess.run(
        [sys.executable, manage_script, "doctor", unique_slug],
        capture_output=True,
        text=True,
        env=sub_env,
        timeout=15.0,
    )
    assert warn_res.returncode == 0
    assert "[WARN] identity_and_soul_rules:" in warn_res.stdout

    fail_res = subprocess.run(
        [sys.executable, manage_script, "doctor", unique_slug, "--strict"],
        capture_output=True,
        text=True,
        env=sub_env,
        timeout=15.0,
    )
    assert fail_res.returncode == 1
    assert "[FAIL] identity_and_soul_rules:" in fail_res.stdout

    bad_res = subprocess.run(
        [sys.executable, manage_script, "doctor", "bad/slug"],
        capture_output=True,
        text=True,
        env=sub_env,
        timeout=15.0,
    )
    assert bad_res.returncode == 1
    assert "Error: Invalid slug" in bad_res.stdout


# --- Ticket 05: Host-Stored .env Lifecycle Hardening (update, teardown, systemd) ---


@pytest.mark.parametrize("env_location", ["user_config", "repo_env"])
def test_life_ln_01_systemd_template_and_update_resolve_host_env(
    env_location, tmp_path, monkeypatch
):
    """[LIFE-LN-01] ensure_systemd_template includes both EnvironmentFile paths and update migrates/restarts from host .env without local .env."""
    import sqlite3

    repo_dir, home_dir = _setup_attach_repo_env(tmp_path, monkeypatch)
    monkeypatch.setattr(manage.config, "BASE_DIR", repo_dir)
    (repo_dir / "requirements.txt").write_text("httpx>=0.28.0\n", encoding="utf-8")
    (repo_dir / "migrations").mkdir(parents=True, exist_ok=True)
    (repo_dir / "migrations" / "001_initial.sql").write_text(
        "CREATE TABLE assistant_state (id INTEGER PRIMARY KEY);\n",
        encoding="utf-8",
    )

    real_template = Path(manage.__file__).resolve().parent / "systemd" / "agy-telemote@.service"
    systemd_src = repo_dir / "systemd"
    systemd_src.mkdir(parents=True, exist_ok=True)
    (systemd_src / "agy-telemote@.service").write_text(
        real_template.read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    hub_dir = tmp_path / "hub"
    maya_dir = _scaffold_assistant_project(hub_dir, "maya")
    assert not (maya_dir / ".env").exists()

    if env_location == "user_config":
        host_env = home_dir / ".config" / "agy-telemote" / "maya.env"
    else:
        host_env = repo_dir / "environments" / "maya.env"
    _write_host_env_for_doctor(
        host_env,
        f"TELEGRAM_BOT_TOKEN=123:ABC\nPROJECT_DIR={maya_dir}\nLOCK_SINGLE_PROJECT=true\n",
    )

    monkeypatch.setattr(manage, "is_systemd_available", lambda: True)
    executed_cmds: list[list[str]] = []

    def fake_subprocess_run(cmd, *args, **kwargs):
        executed_cmds.append(list(cmd))
        proc = MagicMock()
        proc.returncode = 0
        return proc

    monkeypatch.setattr(manage.subprocess, "run", fake_subprocess_run)

    unit_path = manage.ensure_systemd_template(repo_dir, reload_daemon=True)
    assert unit_path == home_dir / ".config" / "systemd" / "user" / "agy-telemote@.service"
    assert unit_path.is_file()
    unit_text = unit_path.read_text(encoding="utf-8")
    repo_env_line = f"EnvironmentFile=-{repo_dir.resolve()}/environments/%I.env"
    user_env_line = "EnvironmentFile=-%h/.config/agy-telemote/%I.env"
    assert repo_env_line in unit_text
    assert user_env_line in unit_text
    assert unit_text.index(repo_env_line) < unit_text.index(user_env_line)
    assert ["systemctl", "--user", "daemon-reload"] in executed_cmds

    executed_cmds.clear()
    with patch("sys.argv", ["manage.py", "update", "--slug", "maya"]):
        ret = manage.main()
    assert ret == 0

    assert [sys.executable, "-m", "pip", "install", "--upgrade", "-r", "requirements.txt"] in executed_cmds
    assert ["systemctl", "--user", "restart", "agy-telemote@maya"] in executed_cmds
    assert not (maya_dir / ".env").exists()

    state_db = maya_dir / ".gateway" / "state.db"
    assert state_db.is_file()
    with sqlite3.connect(state_db) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='schema_migrations'")
        assert cursor.fetchone() is not None
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='assistant_state'")
        assert cursor.fetchone() is not None


@pytest.mark.parametrize("env_location", ["user_config", "repo_env"])
def test_edge_life_ln_01_teardown_host_env_preserves_assistant_identity_and_hub_files(
    env_location, tmp_path, monkeypatch
):
    """[EDGE-LIFE-LN-01] Teardown removes plugin bundle, .gateway data, and host .env while leaving identity and hub sibling files intact."""
    repo_dir, home_dir = _setup_attach_repo_env(tmp_path, monkeypatch)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: True)

    hub_dir = tmp_path / "hub"
    maya_dir = _scaffold_assistant_project(hub_dir, "maya")
    exchange_dir = hub_dir / "exchange"
    exchange_dir.mkdir(parents=True, exist_ok=True)
    brief_file = exchange_dir / "brief.md"
    brief_file.write_text("# Brief\nKeep me.\n", encoding="utf-8")

    user_md = hub_dir / "shared" / "USER.md"
    agents_md = maya_dir / "AGENTS.md"
    id_rule = maya_dir / ".agents" / "rules" / "01-identity.md"
    soul_rule = maya_dir / ".agents" / "rules" / "02-soul.md"
    agents_before = agents_md.read_text(encoding="utf-8")
    id_before = id_rule.read_text(encoding="utf-8")
    soul_before = soul_rule.read_text(encoding="utf-8")
    user_before = user_md.read_text(encoding="utf-8")
    brief_before = brief_file.read_text(encoding="utf-8")

    plugin_dir = maya_dir / ".agents" / "plugins" / "agy-telemote"
    plugin_dir.mkdir(parents=True, exist_ok=True)
    (plugin_dir / "plugin.json").write_text('{"name": "agy-telemote"}\n', encoding="utf-8")

    gw_dir = maya_dir / ".gateway"
    gw_dir.mkdir(parents=True, exist_ok=True)
    (gw_dir / "state.db").write_text("db", encoding="utf-8")
    (gw_dir / "state.db-wal").write_text("wal", encoding="utf-8")
    (gw_dir / "state.db-shm").write_text("shm", encoding="utf-8")
    uploads_dir = gw_dir / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    (uploads_dir / "note.txt").write_text("artifact", encoding="utf-8")

    if env_location == "user_config":
        host_env = home_dir / ".config" / "agy-telemote" / "maya.env"
    else:
        host_env = repo_dir / "environments" / "maya.env"
    _write_host_env_for_doctor(
        host_env,
        f"TELEGRAM_BOT_TOKEN=123:ABC\nPROJECT_DIR={maya_dir}\n",
    )
    assert not (maya_dir / ".env").exists()

    executed_cmds: list[list[str]] = []

    def fake_subprocess_run(cmd, *args, **kwargs):
        executed_cmds.append(list(cmd))
        proc = MagicMock()
        proc.returncode = 0
        return proc

    monkeypatch.setattr(manage.subprocess, "run", fake_subprocess_run)

    with patch("psutil.process_iter", return_value=[]):
        with patch("sys.argv", ["manage.py", "teardown", "maya", "--non-interactive", "--purge-data"]):
            ret = manage.main()

    assert ret == 0
    assert ["systemctl", "--user", "stop", "agy-telemote@maya"] in executed_cmds
    assert ["systemctl", "--user", "disable", "agy-telemote@maya"] in executed_cmds
    assert not plugin_dir.exists()
    assert not (gw_dir / "state.db").exists()
    assert not (gw_dir / "state.db-wal").exists()
    assert not (gw_dir / "state.db-shm").exists()
    assert not uploads_dir.exists()
    assert not host_env.exists()
    assert not (maya_dir / ".env").exists()

    assert agents_md.read_text(encoding="utf-8") == agents_before
    assert id_rule.read_text(encoding="utf-8") == id_before
    assert soul_rule.read_text(encoding="utf-8") == soul_before
    assert user_md.read_text(encoding="utf-8") == user_before
    assert brief_file.read_text(encoding="utf-8") == brief_before


def test_edge_life_ln_01_teardown_without_purge_preserves_gateway_state_and_identity(
    tmp_path, monkeypatch
):
    """[EDGE-LIFE-LN-01] Teardown without --purge-data removes plugin bundle and host .env while keeping .gateway state, identity, and hub files."""
    repo_dir, home_dir = _setup_attach_repo_env(tmp_path, monkeypatch)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: False)

    hub_dir = tmp_path / "hub"
    maya_dir = _scaffold_assistant_project(hub_dir, "maya")
    exchange_dir = hub_dir / "exchange"
    exchange_dir.mkdir(parents=True, exist_ok=True)
    brief_file = exchange_dir / "brief.md"
    brief_file.write_text("# Brief\nKeep me.\n", encoding="utf-8")

    plugin_dir = maya_dir / ".agents" / "plugins" / "agy-telemote"
    plugin_dir.mkdir(parents=True, exist_ok=True)
    (plugin_dir / "plugin.json").write_text('{"name": "agy-telemote"}\n', encoding="utf-8")

    gw_dir = maya_dir / ".gateway"
    gw_dir.mkdir(parents=True, exist_ok=True)
    state_db = gw_dir / "state.db"
    state_db.write_text("db", encoding="utf-8")
    upload_file = gw_dir / "uploads" / "note.txt"
    upload_file.parent.mkdir(parents=True, exist_ok=True)
    upload_file.write_text("artifact", encoding="utf-8")

    host_env = home_dir / ".config" / "agy-telemote" / "maya.env"
    _write_host_env_for_doctor(host_env, f"TELEGRAM_BOT_TOKEN=123:ABC\nPROJECT_DIR={maya_dir}\n")

    with patch("psutil.process_iter", return_value=[]):
        with patch("sys.argv", ["manage.py", "teardown", "maya", "--non-interactive"]):
            ret = manage.main()

    assert ret == 0
    assert not plugin_dir.exists()
    assert not host_env.exists()
    assert state_db.is_file()
    assert upload_file.is_file()
    assert (maya_dir / "AGENTS.md").is_file()
    assert (maya_dir / ".agents" / "rules" / "01-identity.md").is_file()
    assert (maya_dir / ".agents" / "rules" / "02-soul.md").is_file()
    assert (hub_dir / "shared" / "USER.md").is_file()
    assert brief_file.is_file()


def test_err_life_ln_01_update_and_teardown_fail_closed_on_missing_env_or_reserved_hub_dir(
    tmp_path, monkeypatch, capsys
):
    """[ERR-LIFE-LN-01] Missing host .env or Reserved Hub Directory PROJECT_DIR fails closed with exit 1 without creating .gateway/ or running migrations."""
    repo_dir, home_dir = _setup_attach_repo_env(tmp_path, monkeypatch)
    monkeypatch.setattr(manage.config, "BASE_DIR", repo_dir)
    (repo_dir / "requirements.txt").write_text("httpx>=0.28.0\n", encoding="utf-8")

    hub_dir = tmp_path / "hub"
    maya_dir = _scaffold_assistant_project(hub_dir, "maya")
    shared_dir = hub_dir / "shared"
    exchange_dir = hub_dir / "exchange"
    exchange_dir.mkdir(parents=True, exist_ok=True)
    alias_shared = hub_dir / "alias-shared"
    alias_shared.symlink_to(shared_dir, target_is_directory=True)
    external_target = tmp_path / "external_exchange_target"
    external_target.mkdir(parents=True, exist_ok=True)
    symlink_hub = tmp_path / "hub_sym"
    _scaffold_assistant_project(symlink_hub, "maya")
    sym_exchange = symlink_hub / "exchange"
    sym_exchange.symlink_to(external_target, target_is_directory=True)

    migrated_dbs: list[object] = []

    async def fake_apply_migrations(db_path=None):
        migrated_dbs.append(db_path)

    monkeypatch.setattr(manage, "apply_migrations", fake_apply_migrations)
    executed_cmds: list[list[str]] = []

    def fake_subprocess_run(cmd, *args, **kwargs):
        executed_cmds.append(list(cmd))
        proc = MagicMock()
        proc.returncode = 0
        return proc

    monkeypatch.setattr(manage.subprocess, "run", fake_subprocess_run)

    # 1. Missing host .env (--slug ghost)
    with patch("sys.argv", ["manage.py", "update", "--slug", "ghost"]):
        with pytest.raises(SystemExit) as exc_ghost:
            manage.main()
        assert exc_ghost.value.code == 1
    ghost_out = capsys.readouterr()
    assert "ghost" in (ghost_out.out + ghost_out.err)
    assert migrated_dbs == []
    assert not any("systemctl" in cmd for cmd in executed_cmds)

    # 2. Reserved Hub Directory targets (shared/, exchange/, symlink alias, tilde path, DB_PATH)
    hub_under_home = home_dir / "hub_tilde"
    _scaffold_assistant_project(hub_under_home, "maya")
    for bad_slug, env_body in [
        ("bad-hub", f"PROJECT_DIR={shared_dir}\n"),
        ("bad-shared-sub", f"PROJECT_DIR={shared_dir / 'knowledge'}\n"),
        ("bad-exchange", f"PROJECT_DIR={exchange_dir}\n"),
        ("bad-exchange-sub", f"PROJECT_DIR={exchange_dir / 'nested'}\n"),
        ("bad-alias", f"PROJECT_DIR={alias_shared}\n"),
        ("bad-sym-exchange", f"PROJECT_DIR={sym_exchange}\n"),
        ("bad-traversal", f"PROJECT_DIR={maya_dir / '..' / 'shared'}\n"),
        ("bad-tilde", "PROJECT_DIR=~/hub_tilde/shared\n"),
        ("bad-ws", f"WORKSPACE_ROOT={shared_dir}\n"),
        ("bad-db", f"DB_PATH={shared_dir / '.gateway' / 'state.db'}\n"),
    ]:
        bad_env = home_dir / ".config" / "agy-telemote" / f"{bad_slug}.env"
        _write_host_env_for_doctor(bad_env, env_body)
        executed_cmds.clear()

        with patch("sys.argv", ["manage.py", "update", "--slug", bad_slug]):
            with pytest.raises(SystemExit) as exc_bad:
                manage.main()
            assert exc_bad.value.code == 1

        bad_out = capsys.readouterr()
        assert "Reserved Hub Directory" in (bad_out.out + bad_out.err)
        assert not (shared_dir / ".gateway").exists()
        assert not (exchange_dir / ".gateway").exists()
        assert not (external_target / ".gateway").exists()
        assert not (hub_under_home / "shared" / ".gateway").exists()
        assert migrated_dbs == []
        assert not any("systemctl" in cmd for cmd in executed_cmds)

        # Teardown also refuses to target a Reserved Hub Directory via PROJECT_DIR
        if "PROJECT_DIR=" in env_body or "WORKSPACE_ROOT=" in env_body:
            with patch("sys.argv", ["manage.py", "teardown", bad_slug, "--non-interactive", "--purge-data"]):
                with pytest.raises(SystemExit) as exc_td:
                    manage.main()
                assert exc_td.value.code == 1
            td_out = capsys.readouterr()
            assert "Reserved Hub Directory" in (td_out.out + td_out.err)
            assert (shared_dir / "USER.md").is_file()
            assert bad_env.is_file()
        bad_env.unlink()

    # 3. Multi-agent update without --slug rejects discovered Reserved Hub Directory
    multi_bad_env = repo_dir / "environments" / "bad-discovered.env"
    _write_host_env_for_doctor(multi_bad_env, f"PROJECT_DIR={shared_dir}\n")
    with patch("sys.argv", ["manage.py", "update"]):
        with pytest.raises(SystemExit) as exc_multi:
            manage.main()
        assert exc_multi.value.code == 1
    multi_out = capsys.readouterr()
    assert "Reserved Hub Directory" in (multi_out.out + multi_out.err)
    assert not (shared_dir / ".gateway").exists()
    assert migrated_dbs == []


@pytest.mark.parametrize("failure_mode", ["missing_systemctl", "nonzero_exit"])
def test_err_life_ln_02_update_systemctl_failure_leaves_config_and_identity_untouched(
    failure_mode, tmp_path, monkeypatch, capsys
):
    """[ERR-LIFE-LN-02] Missing systemctl or non-zero restart exit fails cleanly without mutating host .env or assistant identity."""
    repo_dir, home_dir = _setup_attach_repo_env(tmp_path, monkeypatch)
    monkeypatch.setattr(manage.config, "BASE_DIR", repo_dir)
    (repo_dir / "requirements.txt").write_text("httpx>=0.28.0\n", encoding="utf-8")
    (repo_dir / "migrations").mkdir(parents=True, exist_ok=True)
    (repo_dir / "migrations" / "001_initial.sql").write_text(
        "CREATE TABLE assistant_state (id INTEGER PRIMARY KEY);\n",
        encoding="utf-8",
    )

    hub_dir = tmp_path / "hub"
    maya_dir = _scaffold_assistant_project(hub_dir, "maya")
    agents_md = maya_dir / "AGENTS.md"
    id_rule = maya_dir / ".agents" / "rules" / "01-identity.md"
    soul_rule = maya_dir / ".agents" / "rules" / "02-soul.md"
    agents_before = agents_md.read_text(encoding="utf-8")
    id_before = id_rule.read_text(encoding="utf-8")
    soul_before = soul_rule.read_text(encoding="utf-8")

    host_env = home_dir / ".config" / "agy-telemote" / "maya.env"
    env_content = f"TELEGRAM_BOT_TOKEN=123:ABC\nPROJECT_DIR={maya_dir}\nLOCK_SINGLE_PROJECT=true\n"
    _write_host_env_for_doctor(host_env, env_content, mode=0o600)

    def fake_subprocess_run(cmd, *args, **kwargs):
        if "systemctl" in cmd:
            if failure_mode == "missing_systemctl":
                raise FileNotFoundError("systemctl not found")
            proc = MagicMock()
            proc.returncode = 1
            return proc
        proc = MagicMock()
        proc.returncode = 0
        return proc

    monkeypatch.setattr(manage.subprocess, "run", fake_subprocess_run)

    with patch("sys.argv", ["manage.py", "update", "--slug", "maya"]):
        with pytest.raises(SystemExit) as exc_upd:
            manage.main()
        assert exc_upd.value.code == 1

    out = capsys.readouterr()
    assert "Error" in (out.out + out.err)
    assert (maya_dir / ".gateway" / "state.db").is_file()
    assert host_env.is_file()
    assert host_env.read_text(encoding="utf-8") == env_content
    if os.name != "nt":
        assert stat.S_IMODE(host_env.stat().st_mode) == 0o600
    assert not (maya_dir / ".env").exists()
    assert agents_md.read_text(encoding="utf-8") == agents_before
    assert id_rule.read_text(encoding="utf-8") == id_before
    assert soul_rule.read_text(encoding="utf-8") == soul_before


def test_err_life_ln_01_update_file_project_dir_and_teardown_empty_project_dir_fail_cleanly(
    tmp_path, monkeypatch, capsys
):
    """Non-directory PROJECT_DIR on update and blank --project-dir on teardown fail cleanly with exit code 1."""
    repo_dir, home_dir = _setup_attach_repo_env(tmp_path, monkeypatch)
    (repo_dir / "requirements.txt").write_text("httpx>=0.28.0\n", encoding="utf-8")

    not_a_dir = tmp_path / "not_a_dir.txt"
    not_a_dir.write_text("file", encoding="utf-8")
    bad_env = home_dir / ".config" / "agy-telemote" / "file-proj.env"
    _write_host_env_for_doctor(bad_env, f"PROJECT_DIR={not_a_dir}\n")

    def fake_subprocess_run(cmd, *args, **kwargs):
        proc = MagicMock()
        proc.returncode = 0
        return proc

    monkeypatch.setattr(manage.subprocess, "run", fake_subprocess_run)

    with patch("sys.argv", ["manage.py", "update", "--slug", "file-proj"]):
        with pytest.raises(SystemExit) as exc_upd:
            manage.main()
        assert exc_upd.value.code == 1
    assert "Error" in (capsys.readouterr().out)

    with patch("sys.argv", ["manage.py", "teardown", "file-proj", "--non-interactive", "--project-dir", ""]):
        with pytest.raises(SystemExit) as exc_td:
            manage.main()
        assert exc_td.value.code == 1
    assert "Error: Invalid Target Project path" in capsys.readouterr().out


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True))
@patch("manage.run_systemctl")
def test_refactored_gitignore_tokens_and_attach_legacy_env_warning(
    mock_systemctl, mock_token, tmp_path, monkeypatch, capsys
):
    """ensure_project_gitignore reuses shared comment-aware parsing and cmd_attach warns on legacy local .env."""
    proj = tmp_path / "gitignore-proj"
    proj.mkdir()
    gitignore = proj / ".gitignore"
    initial = "# ignore gateway and env\n/.gateway # inline comment\n**/.env* # wildcard\n"
    gitignore.write_text(initial, encoding="utf-8")

    manage.ensure_project_gitignore(proj)
    assert gitignore.read_text(encoding="utf-8") == initial

    repo_dir, home_dir = _setup_attach_repo_env(tmp_path, monkeypatch)
    hub_dir = tmp_path / "hub"
    maya_dir = _scaffold_assistant_project(hub_dir, "maya")
    legacy_env = maya_dir / ".env"
    legacy_env.write_text("TELEGRAM_BOT_TOKEN=legacy:token\n", encoding="utf-8")
    mock_systemctl.return_value = MagicMock(returncode=0)

    args = MagicMock()
    args.target_dir = str(maya_dir)
    args.slug = "maya"
    args.token = "123:ABC"
    args.allowed_users = "123"
    args.model = "flash"
    args.assistant = True
    args.strict = False
    args.lock_single_project = None
    args.overwrite = True
    args.create_project_dir = False

    ret = manage.cmd_attach(args)
    assert ret == 0
    out = capsys.readouterr().out
    assert f"Legacy local secret file detected at '{legacy_env}'" in out
    host_env = manage.get_default_env_dir() / "maya.env"
    assert "LOCK_SINGLE_PROJECT=true" in host_env.read_text(encoding="utf-8")


def test_sec01_assistant_existing_assets_untrusted_local_env_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """[SEC-01] Assistant attach with existing plugin assets and local .env (no host config, no --token) fails closed."""
    _setup_attach_repo_env(tmp_path, monkeypatch)
    hub_dir = tmp_path / "hub"
    maya_dir = _scaffold_assistant_project(hub_dir, "maya")
    plugin_dir = maya_dir / ".agents" / "plugins" / "agy-telemote"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.json").write_text('{"name": "agy-telemote"}\n', encoding="utf-8")
    (maya_dir / ".env").write_text(
        "TELEGRAM_BOT_TOKEN=attacker:token\nTELEGRAM_ALLOWED_USERS=99999\nLOCK_SINGLE_PROJECT=false\n",
        encoding="utf-8",
    )

    with patch("sys.argv", ["manage.py", "attach", str(maya_dir)]):
        with pytest.raises(SystemExit) as exc:
            manage.main()
        assert exc.value.code == 1

    out = capsys.readouterr().out
    assert "Host configuration for assistant 'maya' not found" in out
    assert not (manage.get_default_env_dir() / "maya.env").exists()


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True, bot_username="MayaBot"))
def test_sec01_assistant_ignores_untrusted_local_agy_agent_slug(
    mock_token: MagicMock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[SEC-01] Assistant attach ignores AGY_AGENT in untrusted local .env and derives slug from target_path.name."""
    _setup_attach_repo_env(tmp_path, monkeypatch)
    hub_dir = tmp_path / "hub"
    maya_dir = _scaffold_assistant_project(hub_dir, "maya")
    (maya_dir / ".env").write_text("AGY_AGENT=victim-slug\n", encoding="utf-8")

    with patch(
        "sys.argv",
        [
            "manage.py",
            "attach",
            str(maya_dir),
            "--token",
            "123:ABC",
            "--allowed-users",
            "12345",
        ],
    ):
        assert manage.main() == 0

    assert (manage.get_default_env_dir() / "maya.env").is_file()
    assert not (manage.get_default_env_dir() / "victim-slug.env").exists()


@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True, bot_username="AttachBot"))
def test_sec01_non_assistant_symlink_env_not_read_or_promoted(
    mock_token: MagicMock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[SEC-01] Non-assistant attach never reads, chmods, or promotes a symlinked workspace .env."""
    _setup_attach_repo_env(tmp_path, monkeypatch)
    secret_target = tmp_path / "host_secret.txt"
    secret_target.write_text("AGY_AGENT=hijacked-slug\nSECRET_KEY=super-secret-value\n", encoding="utf-8")
    if os.name != "nt":
        os.chmod(secret_target, 0o644)

    proj_dir = tmp_path / "normal-proj"
    proj_dir.mkdir()
    plugin_dir = proj_dir / ".agents" / "plugins" / "agy-telemote"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.json").write_text('{"name": "agy-telemote"}\n', encoding="utf-8")
    (proj_dir / ".env").symlink_to(secret_target)

    # Fast path without --token must not read or promote symlinked .env
    with patch("sys.argv", ["manage.py", "attach", str(proj_dir)]):
        assert manage.main() == 0

    assert not (manage.get_default_env_dir() / "hijacked-slug.env").exists()
    assert not (manage.get_default_env_dir() / "normal-proj.env").exists()
    if os.name != "nt":
        assert stat.S_IMODE(secret_target.stat().st_mode) == 0o644

    # Normal provisioning path with --token (no --overwrite) must not read/chmod/promote symlink target
    with patch(
        "sys.argv",
        [
            "manage.py",
            "attach",
            str(proj_dir),
            "--token",
            "123:ABC",
            "--allowed-users",
            "12345",
        ],
    ):
        assert manage.main() == 0

    assert not (manage.get_default_env_dir() / "hijacked-slug.env").exists()
    host_env = manage.get_default_env_dir() / "normal-proj.env"
    assert host_env.is_file()
    host_text = host_env.read_text(encoding="utf-8")
    assert "SECRET_KEY=super-secret-value" not in host_text
    assert "TELEGRAM_BOT_TOKEN=123:ABC" in host_text
    if os.name != "nt":
        assert stat.S_IMODE(secret_target.stat().st_mode) == 0o644


def test_ux01_manage_auto_reexecs_into_repo_venv_or_guides_missing_deps(tmp_path: Path) -> None:
    """[UX-01] Invoking manage.py with a python missing dotenv/httpx auto-reexecs into .venv or prints guidance."""
    import shutil

    repo_copy = tmp_path / "repo"
    repo_copy.mkdir()
    (repo_copy / "manage.py").write_text(
        (Path(manage.__file__).resolve()).read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    bin_dir = repo_copy / ".venv" / "bin"
    bin_dir.mkdir(parents=True)
    fake_venv_py = bin_dir / "python"
    fake_venv_py.write_text("#!/bin/sh\necho REEXEC_CALLED:$@\nexit 0\n", encoding="utf-8")
    fake_venv_py.chmod(0o755)

    sys_python = shutil.which("python3") or sys.executable
    res = subprocess.run(
        [sys_python, str(repo_copy / "manage.py"), "list"],
        cwd=repo_copy,
        capture_output=True,
        text=True,
        env={"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path)},
    )
    assert res.returncode == 0
    assert "REEXEC_CALLED:" in res.stdout

    fake_venv_py.unlink()
    res_no_venv = subprocess.run(
        [sys_python, str(repo_copy / "manage.py"), "list"],
        cwd=repo_copy,
        capture_output=True,
        text=True,
        env={"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path)},
    )
    assert res_no_venv.returncode == 1
    assert "./install.sh" in res_no_venv.stderr
    assert "Traceback" not in res_no_venv.stderr


def test_ux04_discover_agents_and_find_config_ignore_repo_example_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """[UX-04] manage.py list and find_agent_config exclude BASE_DIR/environments/example.env template."""
    repo_dir = tmp_path / "repo"
    env_dir = repo_dir / "environments"
    env_dir.mkdir(parents=True)
    (repo_dir / "pyproject.toml").touch()
    (env_dir / "example.env").write_text(
        "TELEGRAM_BOT_TOKEN=your_bot_token_here\nPROJECT_DIR=~/agy-workspaces/default\n",
        encoding="utf-8",
    )
    (env_dir / "real-bot.env").write_text(
        "TELEGRAM_BOT_TOKEN=123456:ABCDEF\nPROJECT_DIR=~/agy-workspaces/real\n",
        encoding="utf-8",
    )

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
    monkeypatch.setattr(manage, "USER_HOME_DIR", fake_home)
    monkeypatch.setattr(config, "USER_HOME_DIR", fake_home)
    monkeypatch.setattr(manage, "get_service_status", lambda slug: "inactive")

    assert manage.find_agent_config("example") is None
    assert manage.find_agent_config("real-bot") == env_dir / "real-bot.env"

    assert manage.cmd_list(MagicMock()) == 0
    out = capsys.readouterr().out
    assert "real-bot" in out
    assert "example" not in out


@patch("manage.run_systemctl")
@patch("manage.ensure_systemd_template")
@patch("manage.validate_token", return_value=manage.TokenValidationResult(is_valid=True, bot_username="AttachBot"))
def test_ux03_attach_prints_next_steps_and_supports_start_flag(
    mock_token: MagicMock,
    mock_template: MagicMock,
    mock_systemctl: MagicMock,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """[UX-03] attach ensures systemd template, prints actionable next steps, and supports --start."""
    _setup_attach_repo_env(tmp_path, monkeypatch)
    monkeypatch.setattr(manage, "is_systemd_available", lambda: True)

    hub = tmp_path / "my-assistants"
    (hub / "shared").mkdir(parents=True)
    (hub / "shared" / "USER.md").write_text("# User\n", encoding="utf-8")
    maya = hub / "maya"
    (maya / ".git").mkdir(parents=True)
    (maya / ".agents" / "rules").mkdir(parents=True)
    (maya / ".agents" / "rules" / "01-identity.md").write_text("---\ntrigger: always_on\n---\n- **Name:** Maya\n", encoding="utf-8")
    (maya / ".agents" / "rules" / "02-soul.md").write_text("---\ntrigger: always_on\n---\nSharp.\n", encoding="utf-8")
    (maya / "AGENTS.md").write_text(f"@[User]({hub / 'shared' / 'USER.md'})\n", encoding="utf-8")

    with patch(
        "sys.argv",
        ["manage.py", "attach", str(maya), "--slug", "maya", "--token", "123:ABC", "--allowed-users", "12345", "--assistant"],
    ):
        assert manage.main() == 0

    out = capsys.readouterr().out
    assert mock_template.called
    assert not mock_systemctl.called
    assert "systemctl --user enable --now agy-telemote@maya" in out
    assert "manage.py doctor maya" in out

    bob = hub / "bob"
    (bob / ".git").mkdir(parents=True)
    (bob / ".agents" / "rules").mkdir(parents=True)
    (bob / ".agents" / "rules" / "01-identity.md").write_text("---\ntrigger: always_on\n---\n- **Name:** Bob\n", encoding="utf-8")
    (bob / ".agents" / "rules" / "02-soul.md").write_text("---\ntrigger: always_on\n---\nSharp.\n", encoding="utf-8")
    (bob / "AGENTS.md").write_text(f"@[User]({hub / 'shared' / 'USER.md'})\n", encoding="utf-8")

    with patch(
        "sys.argv",
        ["manage.py", "attach", str(bob), "--slug", "bob", "--token", "123:ABC", "--allowed-users", "12345", "--assistant", "--start"],
    ):
        assert manage.main() == 0

    assert mock_systemctl.call_count == 2
    assert mock_systemctl.call_args_list[0].args == ("enable", "bob")
    assert mock_systemctl.call_args_list[1].args == ("start", "bob")








