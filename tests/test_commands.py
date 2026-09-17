from src.handlers.commands import resolve_workspace_path
from src import config

def test_resolve_workspace_path_within_root(tmp_path, monkeypatch):
    ws_root = tmp_path / "workspaces"
    ws_root.mkdir()
    project_dir = ws_root / "my-project"
    project_dir.mkdir()

    monkeypatch.setattr(config, "DEFAULT_WORKSPACE_ROOT", ws_root)

    # Relative path inside root
    resolved = resolve_workspace_path("my-project")
    assert resolved == project_dir

    # Absolute path inside root
    resolved_abs = resolve_workspace_path(str(project_dir))
    assert resolved_abs == project_dir

def test_resolve_workspace_path_traversal_blocked(tmp_path, monkeypatch):
    ws_root = tmp_path / "workspaces"
    ws_root.mkdir()
    sibling_secret = tmp_path / "workspaces-secrets"
    sibling_secret.mkdir()

    monkeypatch.setattr(config, "DEFAULT_WORKSPACE_ROOT", ws_root)

    # Sibling directory starting with same prefix must be blocked
    assert resolve_workspace_path(str(sibling_secret)) is None
    assert resolve_workspace_path("../workspaces-secrets") is None

    # Parent traversal must be blocked
    assert resolve_workspace_path("../../etc") is None

def test_resolve_workspace_path_reserved_names():
    assert resolve_workspace_path("scratch") is None
    assert resolve_workspace_path("no project") is None
    assert resolve_workspace_path("none") is None
    assert resolve_workspace_path("") is None
