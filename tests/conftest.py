import pytest

@pytest.fixture
def tmp_db_path(tmp_path):
    """Provides a fresh isolated SQLite database path for testing."""
    db_file = tmp_path / "test_gateway.db"
    return db_file

@pytest.fixture
def isolated_brain(tmp_path, monkeypatch):
    """Provides an isolated brain directory simulating ~/.gemini/antigravity-cli/brain."""
    brain_dir = tmp_path / "brain"
    brain_dir.mkdir(parents=True, exist_ok=True)
    from src import config
    monkeypatch.setattr(config, "BRAIN_DIR", brain_dir)
    return brain_dir


@pytest.fixture(autouse=True)
def isolate_projects_environment(tmp_path, monkeypatch, request):
    """Isolates the project config directory, gateway DB, and cache for every test."""
    import sqlite3

    from src import config, projects
    projects.clear_project_cache()
    if "test_config" not in request.node.nodeid:
        mock_home = tmp_path / "mock_user_home"
        (mock_home / ".gemini/config/projects").mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(config, "USER_HOME_DIR", mock_home)

        gateway_dir = tmp_path / "mock_gateway"
        uploads_dir = gateway_dir / "uploads"
        uploads_dir.mkdir(parents=True, exist_ok=True)
        db_file = gateway_dir / "state.db"

        # Pre-seed an isolated schema so tests without explicit DB setup never hit host ~/agy-workspaces
        migrations_dir = config.BASE_DIR / "migrations"
        if migrations_dir.is_dir():
            with sqlite3.connect(db_file) as conn:
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS schema_migrations "
                    "(version INTEGER PRIMARY KEY, applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
                )
                for mig in sorted(migrations_dir.glob("*.sql")):
                    version = int(mig.name.split("_")[0])
                    conn.executescript(mig.read_text(encoding="utf-8"))
                    conn.execute(
                        "INSERT OR IGNORE INTO schema_migrations (version) VALUES (?)",
                        (version,),
                    )
                conn.commit()

        monkeypatch.setattr(config, "GATEWAY_DIR", gateway_dir)
        monkeypatch.setattr(config, "UPLOADS_DIR", uploads_dir)
        monkeypatch.setattr(config, "DB_PATH", db_file)
    yield
    projects.clear_project_cache()


@pytest.fixture
def make_mock_message():
    """Factory fixture returning a MagicMock with spec=telegram.Message and safe defaults.

    Prevents MagicMock from auto-instantiating child mocks for unset optional attributes
    like `quote`, `reply_to_message`, `document`, `photo`, `voice`.
    """
    from unittest.mock import MagicMock
    from telegram import Message

    def _factory(**kwargs):
        defaults = {
            "quote": None,
            "reply_to_message": None,
            "document": None,
            "photo": None,
            "voice": None,
            "caption": None,
            "text": None,
            "media_group_id": None,
            "message_id": 100,
            "message_thread_id": 0,
            "from_user": None,
        }
        defaults.update(kwargs)
        mock_msg = MagicMock(spec=Message)
        for k, v in defaults.items():
            setattr(mock_msg, k, v)
        return mock_msg

    return _factory

