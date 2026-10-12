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

@patch('manage.print')
def test_new_invalid_slug(mock_print):
    args = MagicMock()
    args.slug = "invalid slug"
    with pytest.raises(SystemExit) as exc:
        manage.cmd_new(args)
    assert exc.value.code == 1
    mock_print.assert_called_once_with("Error: Invalid slug 'invalid slug'. Must match ^[a-zA-Z0-9_-]+$")

@patch('manage.run_systemctl')
@patch('manage.ensure_gateway_directory')
def test_new_non_interactive(mock_ensure, mock_systemctl, tmp_path, monkeypatch):
    # Setup tmp environments dir
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(manage, 'BASE_DIR', tmp_path)
    monkeypatch.setattr(manage, 'USER_HOME_DIR', tmp_path)

    args = MagicMock()
    args.slug = "test-agent"
    args.token = "123:ABC"
    args.project_dir = str(tmp_path / "project")
    args.allowed_users = "123,456"
    args.model = "pro"

    manage.cmd_new(args)

    env_file = tmp_path / "environments" / "test-agent.env"
    assert env_file.exists()
    content = env_file.read_text()
    assert "TELEGRAM_BOT_TOKEN=123:ABC" in content
    assert f"PROJECT_DIR={args.project_dir}" in content
    assert "TELEGRAM_ALLOWED_USERS=123,456" in content
    assert "DEFAULT_MODEL=pro" in content

    mock_ensure.assert_called_once()
    assert mock_systemctl.call_count == 2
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
    args = MagicMock()
    args.command = "restart"
    args.slug = "test-agent"

    manage.cmd_lifecycle(args)

    mock_run.assert_called_once_with(["systemctl", "--user", "restart", "agy-telemote@test-agent"])

@patch('manage.subprocess.run')
def test_lifecycle_logs(mock_run):
    args = MagicMock()
    args.command = "logs"
    args.slug = "test-agent"

    manage.cmd_lifecycle(args)

    mock_run.assert_called_once_with(["journalctl", "--user", "-u", "agy-telemote@test-agent"])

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
