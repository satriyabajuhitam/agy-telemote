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
