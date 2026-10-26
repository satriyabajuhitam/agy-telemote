import os
import sys
import stat
import subprocess
from pathlib import Path
import pytest
from unittest.mock import patch, MagicMock
import httpx
import manage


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


def test_new_interactive_empty_project_dir_input_rejected(tmp_path, monkeypatch, capsys):
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", tmp_path)
    monkeypatch.setattr(manage, "USER_HOME_DIR", tmp_path)
    monkeypatch.setattr(manage.sys.stdin, "isatty", lambda: True)

    monkeypatch.setattr("builtins.input", lambda prompt="": "")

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
    assert "Error: Target Project Directory is required." in captured.out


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


def test_attach_nonexistent_directory_without_create_fails(tmp_path, monkeypatch, capsys):
    """Target directory that does not exist fails without --create-project-dir."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").touch()
    monkeypatch.setattr(manage, "BASE_DIR", repo_dir)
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


