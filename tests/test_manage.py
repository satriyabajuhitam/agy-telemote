import pytest
from unittest.mock import patch, MagicMock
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
    monkeypatch.setattr(manage, 'BASE_DIR', tmp_path)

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

