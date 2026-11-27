from collections.abc import Iterator
import os
from pathlib import Path
import socket
from typing import Optional
import unicodedata

import pytest
from src import config
from src.identity import AgentProfile
from src.workspace import (
    RESERVED_HUB_DIRECTORIES,
    HubAssistantEntry,
    PendingBindRequest,
    PendingBindTracker,
    ResolvedWorkspace,
    WorkspaceContainmentError,
    ensure_project_gateway_gitignore,
    get_allowed_containment_roots,
    is_assistant_hub,
    is_reserved_hub_directory,
    is_workspace_contained,
    list_hub_assistants,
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


def test_jail_01_shorthand_tilde_configured_workspace_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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


def test_jail_02_allowed_roots_and_home_anchor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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


def test_edge_jail_01_symbolic_link_inside_workspace_root_to_allowed_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[EDGE-JAIL-01] Symbolic link inside WORKSPACE_ROOT pointing to ALLOWED_WORKSPACE_ROOTS resolves canonically."""
    fake_home = tmp_path / "home"
    fake_home.mkdir(parents=True)
    monkeypatch.setattr(config, "USER_HOME_DIR", fake_home)

    ws_root = fake_home / "agy-workspaces"
    ws_root.mkdir(parents=True)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)

    allowed_dir = tmp_path / "var_www"
    allowed_dir.mkdir(parents=True)
    client_b = allowed_dir / "client-b"
    client_b.mkdir(parents=True)
    monkeypatch.setattr(config, "ALLOWED_WORKSPACE_ROOTS", (allowed_dir,))

    # Create symlink: ${WORKSPACE_ROOT}/linked-client -> /var/www/client-b
    symlink = ws_root / "linked-client"
    symlink.symlink_to(client_b)

    # 1. Shorthand resolution from symlink name
    res = resolve_workspace_target("linked-client")
    assert isinstance(res, ResolvedWorkspace)
    assert res.path == client_b.resolve()
    assert res.matched_root == allowed_dir.resolve()
    assert res.is_home_anchor is False
    assert res.exists is True
    assert res.raw_input == "linked-client"

    # 2. Tilde path resolution through symlink
    res_tilde = resolve_workspace_target("~/agy-workspaces/linked-client")
    assert res_tilde.path == client_b.resolve()
    assert res_tilde.matched_root == allowed_dir.resolve()
    assert res_tilde.exists is True

    # 3. Path object resolution through symlink
    res_path = resolve_workspace_target(symlink)
    assert res_path.path == client_b.resolve()
    assert res_path.matched_root == allowed_dir.resolve()
    assert res_path.exists is True

    # 4. Nested subdirectory inside symlink (existing on disk)
    sub_dir = client_b / "sub-dir"
    sub_dir.mkdir(parents=True)
    res_sub = resolve_workspace_target("linked-client/sub-dir")
    assert res_sub.path == sub_dir.resolve()
    assert res_sub.matched_root == allowed_dir.resolve()
    assert res_sub.exists is True

    # 5. Nested prospective subdirectory inside symlink (non-existent on disk)
    res_new = resolve_workspace_target("linked-client/new-project")
    assert res_new.path == (client_b / "new-project").resolve()
    assert res_new.matched_root == allowed_dir.resolve()
    assert res_new.exists is False

    # 6. Chained symbolic link resolution
    chained_symlink = ws_root / "chained-link"
    chained_symlink.symlink_to(symlink)
    res_chained = resolve_workspace_target("chained-link")
    assert res_chained.path == client_b.resolve()
    assert res_chained.matched_root == allowed_dir.resolve()
    assert res_chained.exists is True


def test_edge_jail_02_spaces_unicode_mixed_casing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[EDGE-JAIL-02] Folder names containing spaces, Unicode, and mixed case inside WORKSPACE_ROOT resolve and normalize cleanly."""
    fake_home = tmp_path / "home"
    fake_home.mkdir(parents=True)
    monkeypatch.setattr(config, "USER_HOME_DIR", fake_home)

    # Configure WORKSPACE_ROOT as tilde path (~/agy-workspaces) to verify normalization
    ws_root = fake_home / "agy-workspaces"
    ws_root.mkdir(parents=True)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", Path("~/agy-workspaces"))

    # Create target directories on disk
    dir_spaces = ws_root / "Marketing Dept" / "Q4 Launch"
    dir_spaces.mkdir(parents=True)

    dir_unicode = ws_root / "proyék" / "fitur-utama"
    dir_unicode.mkdir(parents=True)

    dir_mixed_case = ws_root / "BackendServices" / "API"
    dir_mixed_case.mkdir(parents=True)

    dir_alpha = ws_root / "Project Alpha"
    dir_alpha.mkdir(parents=True)

    dir_sprint = ws_root / "team" / "Design Sprint"
    dir_sprint.mkdir(parents=True)

    # 1. Spaces in path segments
    res_spaces = resolve_workspace_target("Marketing Dept/Q4 Launch")
    assert res_spaces.path == dir_spaces.resolve()
    assert res_spaces.matched_root == ws_root.resolve()
    assert res_spaces.exists is True
    assert res_spaces.path.name == "Q4 Launch"
    assert res_spaces.path.parent.name == "Marketing Dept"

    # Leading/trailing spaces on input string are stripped without corrupting internal spaces
    res_spaces_padded = resolve_workspace_target("  Marketing Dept/Q4 Launch  ")
    assert res_spaces_padded.path == dir_spaces.resolve()
    assert res_spaces_padded.exists is True

    # 2. Unicode characters (NFC and decomposed NFD)
    res_unicode = resolve_workspace_target("proyék/fitur-utama")
    assert res_unicode.path == dir_unicode.resolve()
    assert res_unicode.matched_root == ws_root.resolve()
    assert res_unicode.exists is True

    # Decomposed NFD input resolves to the NFC directory without encoding corruption
    nfd_input = unicodedata.normalize("NFD", "proyék/fitur-utama")
    res_nfd = resolve_workspace_target(nfd_input)
    assert res_nfd.path == dir_unicode.resolve()
    assert res_nfd.exists is True

    # 3. Mixed casing preserved exactly
    res_casing = resolve_workspace_target("BackendServices/API")
    assert res_casing.path == dir_mixed_case.resolve()
    assert res_casing.matched_root == ws_root.resolve()
    assert res_casing.exists is True
    assert res_casing.path.name == "API"
    assert res_casing.path.parent.name == "BackendServices"

    res_alpha = resolve_workspace_target("Project Alpha")
    assert res_alpha.path == dir_alpha.resolve()
    assert res_alpha.exists is True
    assert res_alpha.path.name == "Project Alpha"

    res_sprint = resolve_workspace_target("team/Design Sprint")
    assert res_sprint.path == dir_sprint.resolve()
    assert res_sprint.exists is True

    # 4. Non-existent path with spaces still resolves without corruption
    res_nonexistent = resolve_workspace_target("Marketing Dept/Future Campaign")
    assert res_nonexistent.path == (ws_root / "Marketing Dept" / "Future Campaign").resolve()
    assert res_nonexistent.exists is False

    # 5. Mixed NFD on disk for parent and NFC for child (with accents)
    p_nfd = ws_root / unicodedata.normalize("NFD", "Café")
    p_nfd.mkdir(parents=True)
    c_nfc = p_nfd / unicodedata.normalize("NFC", "Crème")
    c_nfc.mkdir(parents=True)
    res_mixed_unicode = resolve_workspace_target("Café/Crème")
    assert res_mixed_unicode.path == c_nfc.resolve()
    assert res_mixed_unicode.exists is True

    # 6. Diverse international scripts and emoji directory names
    dir_i18n = ws_root / "🚀-launch" / "プロジェクト"
    dir_i18n.mkdir(parents=True)
    res_i18n = resolve_workspace_target("🚀-launch/プロジェクト")
    assert res_i18n.path == dir_i18n.resolve()
    assert res_i18n.exists is True

    # 7. Path object and trailing slash inputs
    res_path_input = resolve_workspace_target(Path("Marketing Dept/Q4 Launch/"))
    assert res_path_input.path == dir_spaces.resolve()
    assert res_path_input.exists is True


def test_err_jail_03_symlink_escape_and_file_target_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[ERR-JAIL-03] Escaping symbolic links, broken symbolic links, and regular files fail closed."""
    fake_home = tmp_path / "home"
    fake_home.mkdir(parents=True)
    monkeypatch.setattr(config, "USER_HOME_DIR", fake_home)

    ws_root = fake_home / "agy-workspaces"
    ws_root.mkdir(parents=True)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "ALLOWED_WORKSPACE_ROOTS", ())
    monkeypatch.setattr(config, "PROJECT_DIR", ws_root / "default")

    # 1. Existing symbolic link pointing to /etc (or directory outside containment roots)
    escape_link = ws_root / "escape"
    escape_link.symlink_to("/etc")

    # 2. Broken symbolic link pointing to missing target
    dangling_link = ws_root / "dangling"
    dangling_link.symlink_to(ws_root / "missing-target")

    # 3. Regular file
    readme_file = ws_root / "README.md"
    readme_file.write_text("# Test Readme\n", encoding="utf-8")

    # 4. Escaping symlink to outside directory not in PROTECTED_SYSTEM_ROOTS
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir(parents=True)
    outside_link = ws_root / "outside-link"
    outside_link.symlink_to(outside_dir)

    # 5. Symlink pointing to regular file
    file_link = ws_root / "file-link"
    file_link.symlink_to(readme_file)

    # THEN "escape" and "escape/sub" MUST raise WorkspaceContainmentError
    with pytest.raises(WorkspaceContainmentError, match="protected system path|outside allowed"):
        resolve_workspace_target("escape")

    with pytest.raises(WorkspaceContainmentError, match="protected system path|outside allowed"):
        resolve_workspace_target("escape/sub")

    # THEN "outside-link" and "outside-link/sub" MUST raise WorkspaceContainmentError
    with pytest.raises(WorkspaceContainmentError, match="outside allowed"):
        resolve_workspace_target("outside-link")

    with pytest.raises(WorkspaceContainmentError, match="outside allowed"):
        resolve_workspace_target("outside-link/sub")

    # AND "dangling" and "README.md" MUST raise WorkspaceContainmentError
    with pytest.raises(WorkspaceContainmentError):
        resolve_workspace_target("dangling")

    with pytest.raises(WorkspaceContainmentError):
        resolve_workspace_target("dangling/sub")

    with pytest.raises(WorkspaceContainmentError):
        resolve_workspace_target("README.md")

    with pytest.raises(WorkspaceContainmentError):
        resolve_workspace_target("file-link")

    with pytest.raises(WorkspaceContainmentError):
        resolve_workspace_target("README.md/sub")

    with pytest.raises(WorkspaceContainmentError):
        resolve_workspace_target("file-link/sub")

    # Trailing slashes on non-directory or escaping targets
    with pytest.raises(WorkspaceContainmentError):
        resolve_workspace_target("escape/")

    with pytest.raises(WorkspaceContainmentError):
        resolve_workspace_target("outside-link/")

    with pytest.raises(WorkspaceContainmentError):
        resolve_workspace_target("dangling/")

    with pytest.raises(WorkspaceContainmentError):
        resolve_workspace_target("README.md/")

    with pytest.raises(WorkspaceContainmentError):
        resolve_workspace_target("file-link/")

    # Absolute / tilde forms
    with pytest.raises(WorkspaceContainmentError):
        resolve_workspace_target(str(readme_file))

    with pytest.raises(WorkspaceContainmentError):
        resolve_workspace_target(str(dangling_link))

    with pytest.raises(WorkspaceContainmentError):
        resolve_workspace_target("~/agy-workspaces/README.md")

    with pytest.raises(WorkspaceContainmentError):
        resolve_workspace_target("~/agy-workspaces/dangling")

    # Verify helper is_workspace_contained fails closed
    assert is_workspace_contained("escape") is False
    assert is_workspace_contained("escape/sub") is False
    assert is_workspace_contained("escape/") is False
    assert is_workspace_contained("outside-link") is False
    assert is_workspace_contained("outside-link/sub") is False
    assert is_workspace_contained("outside-link/") is False
    assert is_workspace_contained("dangling") is False
    assert is_workspace_contained("dangling/sub") is False
    assert is_workspace_contained("dangling/") is False
    assert is_workspace_contained("README.md") is False
    assert is_workspace_contained("README.md/") is False
    assert is_workspace_contained("README.md/sub") is False
    assert is_workspace_contained("file-link") is False
    assert is_workspace_contained("file-link/") is False
    assert is_workspace_contained("file-link/sub") is False


def test_err_jail_03_chained_symlinks_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[ERR-JAIL-03] Chained symbolic links pointing outside containment or to broken targets fail closed."""
    fake_home = tmp_path / "home"
    fake_home.mkdir(parents=True)
    monkeypatch.setattr(config, "USER_HOME_DIR", fake_home)

    ws_root = fake_home / "agy-workspaces"
    ws_root.mkdir(parents=True)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "ALLOWED_WORKSPACE_ROOTS", ())
    monkeypatch.setattr(config, "PROJECT_DIR", ws_root / "default")

    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir(parents=True)

    # 1. Chained link to protected /etc
    escape_link = ws_root / "escape"
    escape_link.symlink_to("/etc")
    chained_escape = ws_root / "chained-escape"
    chained_escape.symlink_to(escape_link)

    # 2. Chained link to outside directory
    outside_link = ws_root / "outside-link"
    outside_link.symlink_to(outside_dir)
    chained_outside = ws_root / "chained-outside"
    chained_outside.symlink_to(outside_link)

    # 3. Chained link to broken target
    dangling_link = ws_root / "dangling"
    dangling_link.symlink_to(ws_root / "missing-target")
    chained_dangling = ws_root / "chained-dangling"
    chained_dangling.symlink_to(dangling_link)

    # 4. Chained link to regular file
    readme = ws_root / "README.md"
    readme.write_text("# Readme\n", encoding="utf-8")
    file_link = ws_root / "file-link"
    file_link.symlink_to(readme)
    chained_file = ws_root / "chained-file"
    chained_file.symlink_to(file_link)

    # 5. Relative symlink escaping containment roots via parent segment
    rel_escape = ws_root / "rel-escape"
    rel_escape.symlink_to("../outside_dir")

    chained_cases = [
        "chained-escape",
        "chained-escape/sub",
        "chained-escape/",
        "chained-outside",
        "chained-outside/sub",
        "chained-outside/",
        "chained-dangling",
        "chained-dangling/sub",
        "chained-dangling/",
        "chained-file",
        "chained-file/sub",
        "chained-file/",
        "rel-escape",
        "rel-escape/sub",
        "rel-escape/",
    ]

    for case in chained_cases:
        with pytest.raises(WorkspaceContainmentError):
            resolve_workspace_target(case)
        assert is_workspace_contained(case) is False


def test_err_jail_03_non_directory_special_files_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[ERR-JAIL-03] FIFO and Unix domain socket files reject fail closed."""
    fake_home = tmp_path / "home"
    fake_home.mkdir(parents=True)
    monkeypatch.setattr(config, "USER_HOME_DIR", fake_home)

    ws_root = fake_home / "agy-workspaces"
    ws_root.mkdir(parents=True)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "ALLOWED_WORKSPACE_ROOTS", ())
    monkeypatch.setattr(config, "PROJECT_DIR", ws_root / "default")

    fifo_path = ws_root / "stream.fifo"
    os.mkfifo(fifo_path)
    fifo_link = ws_root / "fifo-link"
    fifo_link.symlink_to(fifo_path)

    sock_path = ws_root / "agent.sock"
    server_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        server_sock.bind(str(sock_path))
    except OSError:
        server_sock.close()
        pytest.skip("Host does not support Unix domain socket binding in tmp_path")

    sock_link = ws_root / "sock-link"
    sock_link.symlink_to(sock_path)

    special_cases = [
        "stream.fifo",
        "stream.fifo/sub",
        "stream.fifo/",
        "fifo-link",
        "fifo-link/sub",
        "fifo-link/",
        "agent.sock",
        "agent.sock/sub",
        "agent.sock/",
        "sock-link",
        "sock-link/sub",
        "sock-link/",
    ]

    try:
        for case in special_cases:
            with pytest.raises(WorkspaceContainmentError):
                resolve_workspace_target(case)
            assert is_workspace_contained(case) is False
    finally:
        server_sock.close()


def test_err_jail_03_symlink_loops_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[ERR-JAIL-03] Circular symbolic link references reject fail closed without recursion hang."""
    fake_home = tmp_path / "home"
    fake_home.mkdir(parents=True)
    monkeypatch.setattr(config, "USER_HOME_DIR", fake_home)

    ws_root = fake_home / "agy-workspaces"
    ws_root.mkdir(parents=True)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "ALLOWED_WORKSPACE_ROOTS", ())
    monkeypatch.setattr(config, "PROJECT_DIR", ws_root / "default")

    loop_a = ws_root / "loop-a"
    loop_b = ws_root / "loop-b"
    loop_a.symlink_to(loop_b)
    loop_b.symlink_to(loop_a)

    loop_cases = [
        "loop-a",
        "loop-a/sub",
        "loop-a/",
        "loop-b",
        "loop-b/sub",
        "loop-b/",
    ]

    for case in loop_cases:
        with pytest.raises(WorkspaceContainmentError):
            resolve_workspace_target(case)
        assert is_workspace_contained(case) is False


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    "invalid_input",
    [
        "../",
        "..",
        "../secret",
        "marketing/../../etc",
        "~/agy-workspaces/../.ssh",
        "~root/.ssh",
        "~otheruser/ws",
        "~",
        "~/",
        "~/.",
        "~//",
        ".",
        "./",
        ".//",
        " . ",
        "",
        "   ",
        "\t\n",
        "marketing\x00",
        "proj\x00dir",
        Path(".."),
        Path("../secret"),
        Path("."),
        Path(""),
    ],
)
def test_err_jail_01_traversal_and_escape_rejection(
    invalid_input: str | Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """[ERR-JAIL-01] Path traversal, control bytes, foreign tildes, empty strings, and dot shorthand are rejected without touching disk."""

    def forbidden_call(*args: object, **kwargs: object) -> None:
        pytest.fail(f"Filesystem resolution invoked for input {invalid_input!r}!")

    monkeypatch.setattr("src.workspace._normalize_root", forbidden_call)
    monkeypatch.setattr("src.workspace.Path.resolve", forbidden_call)

    with pytest.raises(WorkspaceContainmentError):
        resolve_workspace_target(invalid_input)

    assert is_workspace_contained(invalid_input) is False


def test_err_jail_02_system_roots_and_containment_rejection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """[ERR-JAIL-02] Out-of-bounds paths, bare WORKSPACE_ROOT, and protected system roots are rejected."""
    fake_home = tmp_path / "home"
    fake_home.mkdir(parents=True)
    monkeypatch.setattr(config, "USER_HOME_DIR", fake_home)

    ws_root = fake_home / "agy-workspaces"
    ws_root.mkdir(parents=True)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)

    anchor_dir = ws_root / "default"
    anchor_dir.mkdir(parents=True)
    monkeypatch.setattr(config, "PROJECT_DIR", anchor_dir)

    monkeypatch.setattr(config, "ALLOWED_WORKSPACE_ROOTS", ())

    out_of_bounds_inputs: list[str | Path] = [
        "/etc/systemd",
        "/",
        "/var",
        "/tmp/unlisted",
        str(fake_home),
        str(ws_root),
        ws_root,
        "/opt/secret",
        "/home/other",
        "/usr",
        "/root",
        Path("/etc/systemd"),
        Path("/"),
        Path("/var"),
        fake_home,
    ]

    for target in out_of_bounds_inputs:
        with pytest.raises(WorkspaceContainmentError) as exc_info:
            resolve_workspace_target(target)
        err_msg = str(exc_info.value).lower()
        assert any(
            phrase in err_msg
            for phrase in [
                "outside allowed workspace containment roots",
                "protected system path",
                "bare workspace_root",
                "user home directory",
            ]
        ), f"Expected containment violation explanation for {target!r}, got: {exc_info.value}"
        assert is_workspace_contained(target) is False


def test_pending_bind_tracker_registration_and_get(tmp_path: Path) -> None:
    """PendingBindTracker registers, retrieves, and checks existence of requests."""
    PendingBindTracker.clear()
    target = tmp_path / "my-project"
    req = PendingBindTracker.register(
        chat_id=-1001,
        thread_id=55,
        user_id=123,
        target_path=target,
    )
    assert isinstance(req, PendingBindRequest)
    assert len(req.token) >= 16
    assert req.chat_id == -1001
    assert req.thread_id == 55
    assert req.user_id == 123
    assert req.target_path == target

    fetched = PendingBindTracker.get(req.token)
    assert fetched == req

    assert PendingBindTracker.get("non-existent-token") is None
    by_topic = PendingBindTracker.get_pending(-1001, 55)
    assert by_topic == req
    assert PendingBindTracker.get_pending(-1001, 999) is None


def test_pending_bind_tracker_atomic_consume(tmp_path: Path) -> None:
    """PendingBindTracker.consume removes token atomically on first consumption."""
    PendingBindTracker.clear()
    target = tmp_path / "project-a"
    req = PendingBindTracker.register(
        chat_id=-1001,
        thread_id=10,
        user_id=456,
        target_path=target,
    )
    # First consume succeeds
    consumed = PendingBindTracker.consume(req.token)
    assert consumed == req

    # Second consume returns None
    assert PendingBindTracker.consume(req.token) is None
    assert PendingBindTracker.get(req.token) is None


def test_pending_bind_tracker_ttl_expiration(tmp_path: Path) -> None:
    """PendingBindTracker respects TTL and prunes expired tokens."""
    current_time = 1000.0

    def fake_clock() -> float:
        return current_time

    tracker = PendingBindTracker(ttl=300.0, clock_fn=fake_clock)
    target = tmp_path / "expiring-proj"
    req = tracker.register(
        chat_id=-1001,
        thread_id=20,
        user_id=789,
        target_path=target,
    )

    # At 299s, still valid
    current_time = 1299.0
    assert tracker.get(req.token) is not None

    # At 301s, expired
    current_time = 1301.0
    assert tracker.get(req.token) is None
    assert tracker.consume(req.token) is None


def test_pending_bind_tracker_remove_and_clear(tmp_path: Path) -> None:
    """PendingBindTracker remove and clear functionality."""
    PendingBindTracker.clear()
    target = tmp_path / "proj-b"
    req = PendingBindTracker.register(-1001, 30, 111, target)
    assert PendingBindTracker.get(req.token) is not None

    removed = PendingBindTracker.remove(req.token)
    assert removed == req
    assert PendingBindTracker.get(req.token) is None

    PendingBindTracker.register(-1001, 31, 111, target)
    PendingBindTracker.clear()
    assert PendingBindTracker.get_pending(-1001, 31) is None


def test_pending_bind_tracker_edge_gate_02_concurrent_consumption_thread_safety(tmp_path: Path) -> None:
    """[EDGE-GATE-02] Concurrent consumption of the same token across threads executes atomically once."""
    import concurrent.futures

    PendingBindTracker.clear()
    target = tmp_path / "concurrent-proj"
    req = PendingBindTracker.register(
        chat_id=-1001,
        thread_id=55,
        user_id=123,
        target_path=target,
    )

    results: list[Optional[PendingBindRequest]] = []

    def consume_worker() -> Optional[PendingBindRequest]:
        return PendingBindTracker.consume(req.token)

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as executor:
        futures = [executor.submit(consume_worker) for _ in range(20)]
        for f in concurrent.futures.as_completed(futures):
            results.append(f.result())

    successful_consumes = [r for r in results if r is not None]
    failed_consumes = [r for r in results if r is None]

    # Exactly ONE thread successfully consumed the token
    assert len(successful_consumes) == 1
    assert successful_consumes[0] == req
    assert len(failed_consumes) == 19

    # Token is marked as consumed
    assert PendingBindTracker.is_consumed(req.token) is True
    # Further consume and get return None
    assert PendingBindTracker.consume(req.token) is None
    assert PendingBindTracker.get(req.token) is None


setattr(test_pending_bind_tracker_edge_gate_02_concurrent_consumption_thread_safety, "EDGE-GATE-02", True)
setattr(test_pending_bind_tracker_edge_gate_02_concurrent_consumption_thread_safety, "EDGE_GATE_02", True)


def test_pending_bind_tracker_edge_gate_03_ttl_expiration_purges_memory(tmp_path: Path) -> None:
    """[EDGE-GATE-03] Tokens exceeding 5-minute TTL are rejected, purged from memory, and not marked consumed."""
    current_time = 1000.0

    def fake_clock() -> float:
        return current_time

    tracker = PendingBindTracker(ttl=300.0, clock_fn=fake_clock)
    target = tmp_path / "expiring-gate-proj"
    req = tracker.register(
        chat_id=-1001,
        thread_id=55,
        user_id=123,
        target_path=target,
    )

    # Within 300s TTL (e.g. at T0 + 299s), token remains active
    current_time = 1299.0
    assert tracker.get(req.token) is not None
    assert tracker.is_consumed(req.token) is False

    # Exceeding TTL: at T0 + 301s
    current_time = 1301.0
    # Token must be evaluated as expired and purged from memory
    assert tracker.get(req.token) is None
    # Underlying dictionary must no longer hold the token
    assert req.token not in tracker._requests
    # consume returns None
    assert tracker.consume(req.token) is None
    # Expired token was not successfully consumed
    assert tracker.is_consumed(req.token) is False


setattr(test_pending_bind_tracker_edge_gate_03_ttl_expiration_purges_memory, "EDGE-GATE-03", True)
setattr(test_pending_bind_tracker_edge_gate_03_ttl_expiration_purges_memory, "EDGE_GATE_03", True)


def test_ensure_project_gateway_gitignore_UPLOAD_03_case_a_creates_gitignore_when_missing(
    tmp_path: Path,
) -> None:
    """[UPLOAD-03] Case (a): Bound Target Project without .gitignore creates .gitignore containing '.gateway/\n'."""
    proj = tmp_path / "proj_a"
    proj.mkdir()
    gitignore_file = proj / ".gitignore"
    assert not gitignore_file.exists()

    ensure_project_gateway_gitignore(proj)

    assert gitignore_file.exists()
    assert gitignore_file.read_text(encoding="utf-8") == ".gateway/\n"


setattr(test_ensure_project_gateway_gitignore_UPLOAD_03_case_a_creates_gitignore_when_missing, "UPLOAD-03", True)
setattr(test_ensure_project_gateway_gitignore_UPLOAD_03_case_a_creates_gitignore_when_missing, "UPLOAD_03", True)


def test_ensure_project_gateway_gitignore_UPLOAD_03_case_b_preserves_rules_without_trailing_newline(
    tmp_path: Path,
) -> None:
    """[UPLOAD-03] Case (b): Preserves existing rules without trailing newline and appends '.gateway/\n' cleanly."""
    proj = tmp_path / "proj_b"
    proj.mkdir()
    gitignore_file = proj / ".gitignore"

    # Sub-case: no trailing newline
    gitignore_file.write_text("node_modules/\n.env", encoding="utf-8")
    ensure_project_gateway_gitignore(proj)

    expected = "node_modules/\n.env\n.gateway/\n"
    assert gitignore_file.read_text(encoding="utf-8") == expected

    # Sub-case: with trailing newline
    proj_b2 = tmp_path / "proj_b2"
    proj_b2.mkdir()
    gi_b2 = proj_b2 / ".gitignore"
    gi_b2.write_text("node_modules/\n.env\n", encoding="utf-8")
    ensure_project_gateway_gitignore(proj_b2)
    assert gi_b2.read_text(encoding="utf-8") == expected

    # Sub-case: empty file
    proj_b3 = tmp_path / "proj_b3"
    proj_b3.mkdir()
    gi_b3 = proj_b3 / ".gitignore"
    gi_b3.write_text("", encoding="utf-8")
    ensure_project_gateway_gitignore(proj_b3)
    assert gi_b3.read_text(encoding="utf-8") == ".gateway/\n"


setattr(test_ensure_project_gateway_gitignore_UPLOAD_03_case_b_preserves_rules_without_trailing_newline, "UPLOAD-03", True)
setattr(test_ensure_project_gateway_gitignore_UPLOAD_03_case_b_preserves_rules_without_trailing_newline, "UPLOAD_03", True)


@pytest.mark.parametrize(
    "existing_content",
    [
        ".gateway/\n",
        ".gateway\n",
        "/.gateway/\n",
        "/.gateway\n",
        "**/.gateway/\n",
        "**/.gateway\n",
        ".gateway/*\n",
        "/.gateway/*\n",
        "node_modules/\n.gateway/\n.env\n",
        "# Ignored dirs\n.gateway/ # local gateway storage\n",
        "dist/\n  .gateway/  \n",
    ],
)
def test_ensure_project_gateway_gitignore_UPLOAD_03_case_c_already_ignored_byte_for_byte_unchanged(
    tmp_path: Path, existing_content: str
) -> None:
    """[UPLOAD-03] Case (c): Existing .gitignore already ignoring .gateway is left byte-for-byte unchanged."""
    proj = tmp_path / "proj_c"
    proj.mkdir()
    gitignore_file = proj / ".gitignore"
    gitignore_file.write_text(existing_content, encoding="utf-8")
    expected_bytes = gitignore_file.read_bytes()

    ensure_project_gateway_gitignore(proj)

    # Must be byte-for-byte identical without extra lines or duplicate entries
    assert gitignore_file.read_bytes() == expected_bytes


setattr(test_ensure_project_gateway_gitignore_UPLOAD_03_case_c_already_ignored_byte_for_byte_unchanged, "UPLOAD-03", True)
setattr(test_ensure_project_gateway_gitignore_UPLOAD_03_case_c_already_ignored_byte_for_byte_unchanged, "UPLOAD_03", True)


def test_ensure_project_gateway_gitignore_UPLOAD_03_permission_error_logs_warning_without_raising(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """[UPLOAD-03] PermissionError / OSError on write logs warning and does not raise."""
    import logging

    proj = tmp_path / "proj_err"
    proj.mkdir()
    gitignore_file = proj / ".gitignore"
    gitignore_file.write_text("existing_rule\n", encoding="utf-8")

    def failing_write_text(*args: object, **kwargs: object) -> None:
        raise PermissionError("Permission denied: .gitignore is read-only")

    monkeypatch.setattr(Path, "write_text", failing_write_text)

    with caplog.at_level(logging.WARNING):
        ensure_project_gateway_gitignore(proj)

    assert "Failed to ensure .gateway/ in .gitignore" in caplog.text
    assert "Permission denied" in caplog.text
    # Should not raise exception


setattr(test_ensure_project_gateway_gitignore_UPLOAD_03_permission_error_logs_warning_without_raising, "UPLOAD-03", True)
setattr(test_ensure_project_gateway_gitignore_UPLOAD_03_permission_error_logs_warning_without_raising, "UPLOAD_03", True)


def test_ensure_project_gateway_gitignore_UPLOAD_03_symlink_preserves_link_and_updates_target(
    tmp_path: Path,
) -> None:
    """[UPLOAD-03] Symlinked .gitignore updates target file in-place and preserves symlink."""
    proj = tmp_path / "proj_symlink"
    proj.mkdir()
    real_gi = tmp_path / "shared.gitignore"
    real_gi.write_text("existing_rule\n", encoding="utf-8")

    link_gi = proj / ".gitignore"
    link_gi.symlink_to(real_gi)

    assert link_gi.is_symlink()
    ensure_project_gateway_gitignore(proj)

    assert link_gi.is_symlink()
    assert real_gi.read_text(encoding="utf-8") == "existing_rule\n.gateway/\n"
    assert link_gi.read_text(encoding="utf-8") == "existing_rule\n.gateway/\n"


setattr(test_ensure_project_gateway_gitignore_UPLOAD_03_symlink_preserves_link_and_updates_target, "UPLOAD-03", True)
setattr(test_ensure_project_gateway_gitignore_UPLOAD_03_symlink_preserves_link_and_updates_target, "UPLOAD_03", True)


def test_ensure_project_gateway_gitignore_UPLOAD_03_nonexistent_project_directory_logs_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """[UPLOAD-03] Nonexistent project directory logs warning on OSError and does not raise."""
    import logging

    missing_proj = tmp_path / "does_not_exist"
    with caplog.at_level(logging.WARNING):
        ensure_project_gateway_gitignore(missing_proj)

    assert "Failed to ensure .gateway/ in .gitignore" in caplog.text


setattr(test_ensure_project_gateway_gitignore_UPLOAD_03_nonexistent_project_directory_logs_warning, "UPLOAD-03", True)
setattr(test_ensure_project_gateway_gitignore_UPLOAD_03_nonexistent_project_directory_logs_warning, "UPLOAD_03", True)


def _write_identity_rule(assistant_dir: Path, name: str, role: str, emoji: str) -> None:
    rules_dir = assistant_dir / ".agents" / "rules"
    rules_dir.mkdir(parents=True, exist_ok=True)
    (rules_dir / "01-identity.md").write_text(
        f"---\ntrigger: always_on\n---\n- Name: {name}\n- Role: {role}\n- Emoji: {emoji}\n",
        encoding="utf-8",
    )


def test_hub_jail_01_structural_hub_detection_and_assistant_discovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[HUB-JAIL-01] Structural Assistant Hub detection identifies hubs and lists valid assistants excluding Reserved Hub Directories."""
    hub_root = tmp_path / "my-assistants"
    (hub_root / "shared").mkdir(parents=True)
    (hub_root / "shared" / "USER.md").write_text("# User Profile\n", encoding="utf-8")
    (hub_root / "exchange").mkdir(parents=True)
    (hub_root / ".git").mkdir(parents=True)
    (hub_root / "README.md").write_text("# My Assistants Hub\n", encoding="utf-8")

    maya_dir = hub_root / "maya"
    _write_identity_rule(maya_dir, name="Maya", role="Operations Strategist", emoji="🧭")

    dev_dir = hub_root / "dev-buddy"
    _write_identity_rule(dev_dir, name="Dev Buddy", role="Systems Engineer", emoji="🛠️")

    monkeypatch.setattr(config, "WORKSPACE_ROOT", hub_root)
    monkeypatch.setattr(config, "ASSISTANT_HUB_ROOT", None)
    monkeypatch.setattr(config, "EXCHANGE_DIR", None)

    assert RESERVED_HUB_DIRECTORIES == frozenset({"shared", "exchange"})
    assert is_assistant_hub(hub_root) is True

    entries = list_hub_assistants(hub_root)
    assert [e.slug for e in entries] == ["dev-buddy", "maya"]
    assert all(isinstance(e, HubAssistantEntry) for e in entries)

    dev_entry, maya_entry = entries
    assert dev_entry.path == dev_dir.resolve()
    assert isinstance(dev_entry.profile, AgentProfile)
    assert dev_entry.profile.name == "Dev Buddy"
    assert dev_entry.profile.archetype == "Systems Engineer"
    assert dev_entry.profile.emoji == "🛠️"
    assert dev_entry.profile.source == "identity_rule"

    assert maya_entry.path == maya_dir.resolve()
    assert isinstance(maya_entry.profile, AgentProfile)
    assert maya_entry.profile.name == "Maya"
    assert maya_entry.profile.archetype == "Operations Strategist"
    assert maya_entry.profile.emoji == "🧭"
    assert maya_entry.profile.source == "identity_rule"

    # Frozen dataclass check
    with pytest.raises(AttributeError):
        maya_entry.slug = "mutated"  # type: ignore[misc]


setattr(test_hub_jail_01_structural_hub_detection_and_assistant_discovery, "HUB-JAIL-01", True)
setattr(test_hub_jail_01_structural_hub_detection_and_assistant_discovery, "HUB_JAIL_01", True)


def test_edge_hub_jail_01_non_hub_coding_repos_named_shared_or_exchange_remain_bindable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[EDGE-HUB-JAIL-01] Non-hub coding repositories named shared or exchange remain bindable when no Assistant Hub marker exists."""
    coding_root = tmp_path / "coding-repos"
    shared_repo = coding_root / "shared"
    exchange_repo = coding_root / "exchange"
    shared_repo.mkdir(parents=True)
    exchange_repo.mkdir(parents=True)

    monkeypatch.setattr(config, "WORKSPACE_ROOT", coding_root)
    monkeypatch.setattr(config, "ASSISTANT_HUB_ROOT", None)
    monkeypatch.setattr(config, "EXCHANGE_DIR", None)
    monkeypatch.setattr(config, "ALLOWED_WORKSPACE_ROOTS", ())

    assert is_assistant_hub(coding_root) is False
    assert is_reserved_hub_directory(shared_repo) is False
    assert is_reserved_hub_directory(exchange_repo) is False
    assert is_reserved_hub_directory(shared_repo, hub_root=coding_root) is False

    res_shared = resolve_workspace_target("shared")
    assert res_shared.path == shared_repo.resolve()
    assert res_shared.matched_root == coding_root.resolve()
    assert res_shared.exists is True

    res_exchange = resolve_workspace_target("exchange")
    assert res_exchange.path == exchange_repo.resolve()
    assert res_exchange.matched_root == coding_root.resolve()
    assert res_exchange.exists is True

    assert is_workspace_contained(shared_repo) is True
    assert is_workspace_contained(exchange_repo) is True


setattr(test_edge_hub_jail_01_non_hub_coding_repos_named_shared_or_exchange_remain_bindable, "EDGE-HUB-JAIL-01", True)
setattr(test_edge_hub_jail_01_non_hub_coding_repos_named_shared_or_exchange_remain_bindable, "EDGE_HUB_JAIL_01", True)


def test_edge_hub_jail_02_explicit_assistant_hub_root_or_exchange_dir_activates_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[EDGE-HUB-JAIL-02] Explicit ASSISTANT_HUB_ROOT or EXCHANGE_DIR activates Assistant Hub guards even before shared/USER.md exists."""
    allowed_parent = tmp_path / "srv"
    custom_hub = allowed_parent / "custom-hub"
    (custom_hub / "shared").mkdir(parents=True)
    (custom_hub / "exchange").mkdir(parents=True)
    alias_exchange = custom_hub / "alias-exchange"
    alias_exchange.symlink_to(custom_hub / "exchange")

    other_ws = tmp_path / "other-ws"
    other_ws.mkdir(parents=True)

    monkeypatch.setattr(config, "WORKSPACE_ROOT", other_ws)
    monkeypatch.setattr(config, "ALLOWED_WORKSPACE_ROOTS", (allowed_parent,))

    # Mode A: Explicit ASSISTANT_HUB_ROOT without shared/USER.md
    monkeypatch.setattr(config, "ASSISTANT_HUB_ROOT", custom_hub)
    monkeypatch.setattr(config, "EXCHANGE_DIR", None)

    assert is_assistant_hub(custom_hub) is True
    for blocked in (
        str(custom_hub / "shared"),
        str(custom_hub / "exchange"),
        str(alias_exchange),
    ):
        with pytest.raises(WorkspaceContainmentError):
            resolve_workspace_target(blocked)
        assert is_workspace_contained(blocked) is False

    # Mode B: Explicit EXCHANGE_DIR whose basename is "exchange" without shared/USER.md
    monkeypatch.setattr(config, "ASSISTANT_HUB_ROOT", None)
    monkeypatch.setattr(config, "EXCHANGE_DIR", custom_hub / "exchange")

    assert is_assistant_hub(custom_hub) is True
    for blocked in (
        str(custom_hub / "shared"),
        str(custom_hub / "exchange"),
        str(alias_exchange),
    ):
        with pytest.raises(WorkspaceContainmentError):
            resolve_workspace_target(blocked)
        assert is_workspace_contained(blocked) is False

    # Mode C: Symlinked hub root path comparison and non-"exchange" EXCHANGE_DIR basename
    hub_symlink = tmp_path / "hub-link"
    hub_symlink.symlink_to(custom_hub)
    assert is_assistant_hub(hub_symlink) is True

    monkeypatch.setattr(config, "EXCHANGE_DIR", custom_hub / "custom-outbox")
    assert is_assistant_hub(custom_hub) is False


setattr(test_edge_hub_jail_02_explicit_assistant_hub_root_or_exchange_dir_activates_guard, "EDGE-HUB-JAIL-02", True)
setattr(test_edge_hub_jail_02_explicit_assistant_hub_root_or_exchange_dir_activates_guard, "EDGE_HUB_JAIL_02", True)


def test_err_hub_jail_01_reserved_hub_directories_descendants_and_aliases_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[ERR-HUB-JAIL-01] Reserved Hub Directories, nested descendants, and symlink aliases inside an Assistant Hub raise WorkspaceContainmentError."""
    fake_home = tmp_path / "home"
    fake_home.mkdir(parents=True)
    hub_root = fake_home / "my-assistants"
    (hub_root / "shared" / "knowledge").mkdir(parents=True)
    (hub_root / "shared" / "USER.md").write_text("# User\n", encoding="utf-8")
    (hub_root / "exchange" / "drafts").mkdir(parents=True)
    (hub_root / "maya").mkdir(parents=True)
    (hub_root / "alias-shared").symlink_to(hub_root / "shared")

    monkeypatch.setattr(config, "USER_HOME_DIR", fake_home)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", hub_root)
    monkeypatch.setattr(config, "ASSISTANT_HUB_ROOT", None)
    monkeypatch.setattr(config, "EXCHANGE_DIR", None)
    monkeypatch.setattr(config, "ALLOWED_WORKSPACE_ROOTS", ())

    blocked_inputs = [
        "shared",
        "exchange",
        "shared/knowledge",
        "exchange/drafts",
        "alias-shared",
        "~/my-assistants/shared",
    ]
    for target in blocked_inputs:
        with pytest.raises(WorkspaceContainmentError, match="Reserved Hub Directory"):
            resolve_workspace_target(target)
        assert is_workspace_contained(target) is False

    # Valid assistant inside the same hub remains bindable
    res_maya = resolve_workspace_target("maya")
    assert res_maya.path == (hub_root / "maya").resolve()
    assert is_workspace_contained("maya") is True

    # Direct helper checks
    assert is_reserved_hub_directory(hub_root / "shared") is True
    assert is_reserved_hub_directory(hub_root / "exchange" / "drafts") is True
    assert is_reserved_hub_directory(hub_root / "alias-shared") is True
    assert is_reserved_hub_directory(hub_root / "shared" / "knowledge", hub_root=hub_root) is True
    assert is_reserved_hub_directory(hub_root / "maya", hub_root=hub_root) is False


setattr(test_err_hub_jail_01_reserved_hub_directories_descendants_and_aliases_rejected, "ERR-HUB-JAIL-01", True)
setattr(test_err_hub_jail_01_reserved_hub_directories_descendants_and_aliases_rejected, "ERR_HUB_JAIL_01", True)


def test_err_hub_jail_02_list_hub_assistants_degrades_safely_on_broken_links_vanished_and_permission_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """[ERR-HUB-JAIL-02] Broken symlinks, mid-scan vanished dirs, and PermissionError on hub_root degrade safely in list_hub_assistants."""
    import logging

    hub_root = tmp_path / "assistants-hub"
    (hub_root / "shared").mkdir(parents=True)
    (hub_root / "shared" / "USER.md").write_text("# User\n", encoding="utf-8")
    (hub_root / "maya").mkdir(parents=True)
    (hub_root / "vanished").mkdir(parents=True)
    (hub_root / "broken-link").symlink_to(hub_root / "does-not-exist")
    (hub_root / "alias-shared").symlink_to(hub_root / "shared")

    orig_is_dir = Path.is_dir

    def flaky_is_dir(self: Path) -> bool:
        if self.name == "vanished":
            raise FileNotFoundError(f"Directory disappeared mid-scan: {self}")
        return orig_is_dir(self)

    monkeypatch.setattr(Path, "is_dir", flaky_is_dir)
    entries = list_hub_assistants(hub_root)
    assert [e.slug for e in entries] == ["maya"]

    # PermissionError scanning hub_root logs warning and returns []
    def denied_iterdir(self: Path) -> Iterator[Path]:
        if self == hub_root.resolve():
            raise PermissionError(f"Permission denied: {self}")
        return iter(())

    monkeypatch.setattr(Path, "iterdir", denied_iterdir)
    with caplog.at_level(logging.WARNING):
        empty_entries = list_hub_assistants(hub_root)

    assert empty_entries == []
    assert "Permission denied" in caplog.text


setattr(test_err_hub_jail_02_list_hub_assistants_degrades_safely_on_broken_links_vanished_and_permission_error, "ERR-HUB-JAIL-02", True)
setattr(test_err_hub_jail_02_list_hub_assistants_degrades_safely_on_broken_links_vanished_and_permission_error, "ERR_HUB_JAIL_02", True)





