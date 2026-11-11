from pathlib import Path
import pytest
from src import config
from src.workspace import (
    ResolvedWorkspace,
    WorkspaceContainmentError,
    get_allowed_containment_roots,
    is_workspace_contained,
    resolve_workspace_target,
)


def test_jail_01_shorthand_relative_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """[JAIL-01] Shorthand single-segment and nested relative paths resolve inside WORKSPACE_ROOT."""
    ws_root = tmp_path / "agy-workspaces"
    ws_root.mkdir(parents=True)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)

    # 1. Single segment shorthand: "marketing" (does not exist on disk)
    res_marketing = resolve_workspace_target("marketing")
    expected_marketing = (config.WORKSPACE_ROOT / "marketing").resolve()
    assert isinstance(res_marketing, ResolvedWorkspace)
    assert res_marketing.path == expected_marketing
    assert res_marketing.matched_root == config.WORKSPACE_ROOT.resolve()
    assert res_marketing.is_home_anchor is False
    assert res_marketing.exists is False
    assert res_marketing.raw_input == "marketing"

    # 2. Nested relative path with trailing slash: "team/app/"
    # Create the directory on disk to verify exists=True
    nested_dir = ws_root / "team" / "app"
    nested_dir.mkdir(parents=True)

    res_nested = resolve_workspace_target("team/app/")
    expected_nested = (config.WORKSPACE_ROOT / "team" / "app").resolve()
    assert res_nested.path == expected_nested
    assert res_nested.matched_root == config.WORKSPACE_ROOT.resolve()
    assert res_nested.is_home_anchor is False
    assert res_nested.exists is True
    assert res_nested.raw_input == "team/app/"


def test_jail_01_shorthand_tilde_configured_workspace_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """[JAIL-01] Verify resolution when config.WORKSPACE_ROOT is configured as ~/agy-workspaces."""
    fake_home = tmp_path / "home"
    fake_home.mkdir(parents=True)
    monkeypatch.setattr(config, "USER_HOME_DIR", fake_home)
    ws_root = fake_home / "agy-workspaces"
    ws_root.mkdir(parents=True)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)

    res = resolve_workspace_target("marketing")
    assert res.path == (ws_root / "marketing").resolve()
    assert res.matched_root == ws_root.resolve()
    assert res.exists is False


def test_jail_02_allowed_roots_and_home_anchor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """[JAIL-02] Absolute and tilde paths resolve cleanly inside ALLOWED_WORKSPACE_ROOTS and Home Anchor."""
    fake_home = tmp_path / "home"
    fake_home.mkdir(parents=True)
    monkeypatch.setattr(config, "USER_HOME_DIR", fake_home)

    ws_root = fake_home / "agy-workspaces"
    ws_root.mkdir(parents=True)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)

    anchor_dir = Path("/srv/anchors/default")
    monkeypatch.setattr(config, "PROJECT_DIR", anchor_dir)

    allowed_dir = Path("/var/www")
    monkeypatch.setattr(config, "ALLOWED_WORKSPACE_ROOTS", (allowed_dir,))

    # 1. Tilde path inside WORKSPACE_ROOT: "~/agy-workspaces/docs"
    docs_dir = ws_root / "docs"
    docs_dir.mkdir(parents=True)
    res_docs = resolve_workspace_target("~/agy-workspaces/docs")
    assert res_docs.path == docs_dir.resolve()
    assert res_docs.matched_root == ws_root.resolve()
    assert res_docs.is_home_anchor is False
    assert res_docs.exists is True

    # 2. Absolute path inside ALLOWED_WORKSPACE_ROOTS: "/var/www/client-a"
    res_client = resolve_workspace_target("/var/www/client-a")
    assert res_client.path == Path("/var/www/client-a").resolve()
    assert res_client.matched_root == allowed_dir.resolve()
    assert res_client.is_home_anchor is False

    # 3. Absolute path matching Home Anchor outside WORKSPACE_ROOT: "/srv/anchors/default"
    res_anchor = resolve_workspace_target("/srv/anchors/default")
    assert res_anchor.path == anchor_dir.resolve()
    assert res_anchor.matched_root == anchor_dir.resolve()
    assert res_anchor.is_home_anchor is True


def test_jail_helper_functions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify is_workspace_contained and get_allowed_containment_roots foundation contracts."""
    fake_home = tmp_path / "home"
    fake_home.mkdir(parents=True)
    monkeypatch.setattr(config, "USER_HOME_DIR", fake_home)

    ws_root = fake_home / "agy-workspaces"
    ws_root.mkdir(parents=True)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)

    anchor_dir = Path("/srv/anchors/default")
    monkeypatch.setattr(config, "PROJECT_DIR", anchor_dir)

    allowed_dir = Path("/var/www")
    monkeypatch.setattr(config, "ALLOWED_WORKSPACE_ROOTS", (allowed_dir,))

    # Containment roots
    roots = get_allowed_containment_roots()
    assert ws_root.resolve() in roots
    assert allowed_dir.resolve() in roots
    assert anchor_dir.resolve() in roots

    # is_workspace_contained checks
    assert is_workspace_contained(ws_root / "marketing") is True
    assert is_workspace_contained(ws_root) is False  # bare WORKSPACE_ROOT rejected
    assert is_workspace_contained(Path("/var/www/client-a")) is True
    assert is_workspace_contained(anchor_dir) is True
    assert is_workspace_contained(Path("/etc/passwd")) is False
    assert is_workspace_contained(fake_home) is False  # USER_HOME_DIR rejected

    # WorkspaceContainmentError checks
    with pytest.raises(WorkspaceContainmentError):
        resolve_workspace_target(str(ws_root))

    with pytest.raises(WorkspaceContainmentError):
        resolve_workspace_target("/etc/passwd")
