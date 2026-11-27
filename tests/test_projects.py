import json
import logging
from pathlib import Path
from unittest.mock import patch
import pytest
from src import config, projects

def test_get_or_create_project_id_defaults(tmp_path, monkeypatch):
    default_dir = tmp_path / "default_proj"
    default_dir.mkdir()
    monkeypatch.setattr(config, "PROJECT_DIR", default_dir)
    monkeypatch.setattr(config, "GATEWAY_DIR", default_dir / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", default_dir / ".gateway" / "uploads")

    projects._PROJECT_ID_CACHE.clear()

    # 1. No arguments
    id1 = projects.get_or_create_project_id()
    assert isinstance(id1, str) and len(id1) > 0

    # 2. None
    id2 = projects.get_or_create_project_id(None)
    assert id2 == id1

    # 3. Empty string
    id3 = projects.get_or_create_project_id("")
    assert id3 == id1

    # 4. Whitespace string
    id4 = projects.get_or_create_project_id("   ")
    assert id4 == id1

    # 5. "outside-of-project" string
    id5 = projects.get_or_create_project_id("outside-of-project")
    assert id5 == id1


def test_get_or_create_project_id_in_memory_caching(tmp_path, monkeypatch):
    mock_home = tmp_path / "user_home"
    projects_dir = mock_home / ".gemini/config/projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "USER_HOME_DIR", mock_home)

    test_ws = tmp_path / "test_workspace"
    test_ws.mkdir()
    ws_str = str(test_ws.resolve())

    projects._PROJECT_ID_CACHE.clear()
    assert ws_str not in projects._PROJECT_ID_CACHE

    # First call: populates cache from creation/disk
    first_id = projects.get_or_create_project_id(test_ws)
    assert ws_str in projects._PROJECT_ID_CACHE
    assert projects._PROJECT_ID_CACHE[ws_str] == first_id

    # Second call: must use in-memory cache without hitting disk
    with patch.object(Path, "glob", side_effect=AssertionError("Disk glob should not be called when cached")):
        second_id = projects.get_or_create_project_id(test_ws)
        assert second_id == first_id


def test_get_or_create_project_id_finds_existing_file(tmp_path, monkeypatch):
    mock_home = tmp_path / "user_home_existing"
    projects_dir = mock_home / ".gemini/config/projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "USER_HOME_DIR", mock_home)

    test_ws = tmp_path / "existing_workspace"
    test_ws.mkdir()
    ws_str = str(test_ws.resolve())

    # Pre-populate project file on disk
    existing_id = "pre-existing-uuid-1234"
    proj_data = {
        "id": existing_id,
        "name": test_ws.name,
        "projectResources": {
            "resources": [{"folderUri": f"file://{ws_str}"}]
        }
    }
    (projects_dir / f"{existing_id}.json").write_text(json.dumps(proj_data), encoding="utf-8")

    projects._PROJECT_ID_CACHE.clear()

    retrieved_id = projects.get_or_create_project_id(test_ws)
    assert retrieved_id == existing_id
    assert projects._PROJECT_ID_CACHE[ws_str] == existing_id


def test_get_or_create_project_id_corrupt_json_tolerated(tmp_path, monkeypatch):
    mock_home = tmp_path / "user_home_corrupt"
    projects_dir = mock_home / ".gemini/config/projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "USER_HOME_DIR", mock_home)

    # Place a malformed/corrupt json file
    (projects_dir / "broken.json").write_text("invalid json content {{{", encoding="utf-8")

    test_ws = tmp_path / "valid_workspace"
    test_ws.mkdir()

    projects._PROJECT_ID_CACHE.clear()

    # Should gracefully skip broken.json and create/return a valid project ID
    proj_id = projects.get_or_create_project_id(test_ws)
    assert isinstance(proj_id, str) and len(proj_id) > 0


def test_get_or_create_project_id_user_home_fallback(tmp_path, monkeypatch):
    mock_home = tmp_path / "user_home_base"
    mock_home.mkdir(parents=True, exist_ok=True)
    target_project = tmp_path / "target_project"
    target_project.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "USER_HOME_DIR", mock_home)
    monkeypatch.setattr(config, "PROJECT_DIR", target_project)
    monkeypatch.setattr(config, "GATEWAY_DIR", target_project / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", target_project / ".gateway" / "uploads")

    projects._PROJECT_ID_CACHE.clear()

    expected_id = projects.get_or_create_project_id(target_project)
    # Passing USER_HOME_DIR should safely resolve to PROJECT_DIR
    home_id = projects.get_or_create_project_id(mock_home)
    assert home_id == expected_id


def test_get_or_create_project_id_trailing_slash_normalization(tmp_path, monkeypatch):
    target_dir = tmp_path / "trailing_slash_proj"
    target_dir.mkdir()
    monkeypatch.setattr(config, "PROJECT_DIR", target_dir)
    monkeypatch.setattr(config, "GATEWAY_DIR", target_dir / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", target_dir / ".gateway" / "uploads")

    projects._PROJECT_ID_CACHE.clear()

    id_without_slash = projects.get_or_create_project_id(str(target_dir))
    id_with_slash = projects.get_or_create_project_id(str(target_dir) + "/")

    assert id_with_slash == id_without_slash


def test_get_or_create_project_id_null_and_string_gitfolder(tmp_path, monkeypatch):
    mock_home = tmp_path / "user_home_git"
    projects_dir = mock_home / ".gemini/config/projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "USER_HOME_DIR", mock_home)

    ws_1 = tmp_path / "ws_1"
    ws_1.mkdir()
    ws_2 = tmp_path / "ws_2"
    ws_2.mkdir()
    ws_3 = tmp_path / "ws_3"
    ws_3.mkdir()

    # 1. File with gitFolder: None alongside another resource
    proj_data_1 = {
        "id": "proj-null-gitfolder",
        "name": "ws_1",
        "projectResources": {
            "resources": [
                {"folderUri": "file:///irrelevant/first", "gitFolder": None},
                {"folderUri": f"file://{ws_1.resolve()}"}
            ]
        }
    }
    (projects_dir / "proj-null-gitfolder.json").write_text(json.dumps(proj_data_1), encoding="utf-8")

    # 2. File with string gitFolder
    proj_data_2 = {
        "id": "proj-str-gitfolder",
        "name": "ws_2",
        "projectResources": {
            "resources": [
                {"gitFolder": f"file://{ws_2.resolve()}"}
            ]
        }
    }
    (projects_dir / "proj-str-gitfolder.json").write_text(json.dumps(proj_data_2), encoding="utf-8")

    # 3. File with missing "id" key (should use file stem)
    proj_data_3 = {
        "name": "ws_3",
        "projectResources": {
            "resources": [
                {"folderUri": f"file://{ws_3.resolve()}"}
            ]
        }
    }
    (projects_dir / "proj-stem-fallback-id.json").write_text(json.dumps(proj_data_3), encoding="utf-8")

    projects.clear_project_cache()

    # Verify resource matching with null gitFolder doesn't crash or skip
    assert projects.get_or_create_project_id(ws_1) == "proj-null-gitfolder"

    # Verify matching string gitFolder
    assert projects.get_or_create_project_id(ws_2) == "proj-str-gitfolder"

    # Verify fallback to file stem when id is omitted
    assert projects.get_or_create_project_id(ws_3) == "proj-stem-fallback-id"


def test_get_or_create_project_id_file_uri_and_clear_cache(tmp_path, monkeypatch):
    mock_home = tmp_path / "user_home_cache"
    projects_dir = mock_home / ".gemini/config/projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "USER_HOME_DIR", mock_home)

    test_ws = tmp_path / "test_uri_ws"
    test_ws.mkdir()
    ws_uri = f"file://{test_ws.resolve()}"

    projects.clear_project_cache()
    proj_id_from_uri = projects.get_or_create_project_id(ws_uri)
    proj_id_from_path = projects.get_or_create_project_id(test_ws)

    # Calling with file:// URI or Path object returns identical cached ID
    assert proj_id_from_uri == proj_id_from_path
    assert str(test_ws.resolve()) in projects._PROJECT_ID_CACHE

    # Clear cache and verify it empties dictionary
    projects.clear_project_cache()
    assert len(projects._PROJECT_ID_CACHE) == 0


def test_proj_ln_01_git_backed_workspaces_emit_native_gitfolder_schema(tmp_path, monkeypatch):
    """[PROJ-LN-01] Git dir and .git worktree pointer emit gitFolder.folderUri without permissionGrants."""
    mock_home = tmp_path / "home_proj_ln_01"
    projects_dir = mock_home / ".gemini/config/projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "USER_HOME_DIR", mock_home)

    maya = tmp_path / "hub" / "maya"
    (maya / ".git").mkdir(parents=True)

    maya_wt = tmp_path / "hub" / "maya-wt"
    maya_wt.mkdir(parents=True)
    (maya_wt / ".git").write_text(
        f"gitdir: {maya / '.git' / 'worktrees' / 'maya-wt'}\n",
        encoding="utf-8",
    )

    projects.clear_project_cache()
    id_git_dir = projects.get_or_create_project_id(maya)
    id_git_wt = projects.get_or_create_project_id(maya_wt)

    assert id_git_dir != id_git_wt
    written_files = sorted(p.name for p in projects_dir.glob("*.json"))
    assert written_files == sorted([f"{id_git_dir}.json", f"{id_git_wt}.json"])

    for proj_id, ws_path in [(id_git_dir, maya), (id_git_wt, maya_wt)]:
        payload = json.loads((projects_dir / f"{proj_id}.json").read_text(encoding="utf-8"))
        assert payload["projectResources"]["resources"] == [
            {"gitFolder": {"folderUri": f"file://{ws_path.resolve()}"}}
        ]
        assert "permissionGrants" not in payload


def test_proj_ln_02_non_git_workspace_retains_flat_folderuri_schema(tmp_path, monkeypatch):
    """[PROJ-LN-02] Non-Git workspace emits flat folderUri without permissionGrants."""
    mock_home = tmp_path / "home_proj_ln_02"
    projects_dir = mock_home / ".gemini/config/projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "USER_HOME_DIR", mock_home)

    scratch = tmp_path / "ws" / "scratch-notes"
    scratch.mkdir(parents=True)

    projects.clear_project_cache()
    proj_id = projects.get_or_create_project_id(scratch)

    proj_file = projects_dir / f"{proj_id}.json"
    assert proj_file.is_file()
    payload = json.loads(proj_file.read_text(encoding="utf-8"))
    assert payload["projectResources"]["resources"] == [
        {"folderUri": f"file://{scratch.resolve()}"}
    ]
    assert "permissionGrants" not in payload


def test_edge_proj_ln_01_reuses_legacy_and_native_records_without_mutating_permission_grants(
    tmp_path, monkeypatch
):
    """[EDGE-PROJ-LN-01] Existing legacy/native JSONs are reused idempotently and stay byte-for-byte unchanged."""
    mock_home = tmp_path / "home_edge_proj_ln_01"
    projects_dir = mock_home / ".gemini/config/projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "USER_HOME_DIR", mock_home)

    alpha = tmp_path / "hub" / "alpha"
    alpha.mkdir(parents=True)
    beta = tmp_path / "hub" / "beta"
    (beta / ".git").mkdir(parents=True)
    shared_knowledge = tmp_path / "hub" / "shared" / "knowledge"

    legacy_file = projects_dir / "legacy-id.json"
    legacy_payload = {
        "id": "legacy-id",
        "name": "alpha",
        "projectResources": {
            "resources": [{"folderUri": f"file://{alpha.resolve()}/"}]
        },
        "permissionGrants": {"folders": [str(shared_knowledge)]},
    }
    legacy_file.write_text(json.dumps(legacy_payload, indent=2), encoding="utf-8")
    legacy_bytes_before = legacy_file.read_bytes()

    native_file = projects_dir / "native-id.json"
    native_payload = {
        "id": "native-id",
        "name": "beta",
        "projectResources": {
            "resources": [{"gitFolder": {"folderUri": f"file://{beta.resolve()}"}}]
        },
    }
    native_file.write_text(json.dumps(native_payload, indent=2), encoding="utf-8")
    native_bytes_before = native_file.read_bytes()

    projects.clear_project_cache()
    assert projects.get_or_create_project_id(alpha) == "legacy-id"
    assert projects.get_or_create_project_id(alpha) == "legacy-id"
    assert projects.get_or_create_project_id(beta) == "native-id"
    assert projects.get_or_create_project_id(beta) == "native-id"

    projects.clear_project_cache()
    assert projects.get_or_create_project_id(alpha) == "legacy-id"
    assert projects.get_or_create_project_id(beta) == "native-id"

    assert sorted(p.name for p in projects_dir.glob("*.json")) == [
        "legacy-id.json",
        "native-id.json",
    ]
    assert legacy_file.read_bytes() == legacy_bytes_before
    assert native_file.read_bytes() == native_bytes_before
    assert json.loads(legacy_file.read_text(encoding="utf-8"))["permissionGrants"] == {
        "folders": [str(shared_knowledge)]
    }


def test_edge_proj_ln_02_trailing_slash_file_uri_and_null_or_string_gitfolder(
    tmp_path, monkeypatch
):
    """[EDGE-PROJ-LN-02] Trailing-slash/file:// URI variants resolve idempotently; null skipped, string gitFolder matched."""
    mock_home = tmp_path / "home_edge_proj_ln_02"
    projects_dir = mock_home / ".gemini/config/projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "USER_HOME_DIR", mock_home)

    maya = tmp_path / "hub" / "maya"
    (maya / ".git").mkdir(parents=True)
    str_legacy = tmp_path / "hub" / "str-legacy"
    str_legacy.mkdir(parents=True)

    (projects_dir / "null-gitfolder.json").write_text(
        json.dumps(
            {
                "id": "null-gitfolder",
                "name": "broken-null",
                "projectResources": {"resources": [{"gitFolder": None}]},
            }
        ),
        encoding="utf-8",
    )
    (projects_dir / "str-legacy.json").write_text(
        json.dumps(
            {
                "id": "str-legacy",
                "name": "str-legacy",
                "projectResources": {
                    "resources": [{"gitFolder": f"file://{str_legacy.resolve()}"}]
                },
            }
        ),
        encoding="utf-8",
    )

    maya_variants = [str(maya), f"{maya}/", f"file://{maya}"]
    projects.clear_project_cache()
    first_maya_ids = [projects.get_or_create_project_id(v) for v in maya_variants]
    projects.clear_project_cache()
    second_maya_ids = [projects.get_or_create_project_id(v) for v in maya_variants]

    all_maya_ids = set(first_maya_ids + second_maya_ids)
    assert len(all_maya_ids) == 1
    maya_id = first_maya_ids[0]
    assert maya_id not in ("null-gitfolder", "str-legacy")

    assert projects.get_or_create_project_id(str_legacy) == "str-legacy"
    projects.clear_project_cache()
    assert projects.get_or_create_project_id(f"file://{str_legacy}/") == "str-legacy"

    assert sorted(p.name for p in projects_dir.glob("*.json")) == sorted(
        ["null-gitfolder.json", "str-legacy.json", f"{maya_id}.json"]
    )


def test_err_proj_ln_01_corrupt_json_skipped_and_unwritable_dir_does_not_cache_unpersisted_id(
    tmp_path, monkeypatch, caplog
):
    """[ERR-PROJ-LN-01] Corrupt JSON logs debug and skips; PermissionError/OSError propagates without caching."""
    mock_home = tmp_path / "home_err_proj_ln_01"
    projects_dir = mock_home / ".gemini/config/projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "USER_HOME_DIR", mock_home)

    maya = tmp_path / "hub" / "maya"
    (maya / ".git").mkdir(parents=True)
    unwritable = tmp_path / "hub" / "unwritable"
    (unwritable / ".git").mkdir(parents=True)

    corrupt_file = projects_dir / "corrupt.json"
    corrupt_file.write_text("{bad json", encoding="utf-8")
    (projects_dir / "valid-maya.json").write_text(
        json.dumps(
            {
                "id": "valid-maya",
                "name": "maya",
                "projectResources": {
                    "resources": [{"gitFolder": {"folderUri": f"file://{maya.resolve()}"}}]
                },
            }
        ),
        encoding="utf-8",
    )

    projects.clear_project_cache()
    with caplog.at_level(logging.DEBUG, logger="agy-telemote"):
        resolved_maya_id = projects.get_or_create_project_id(maya)

    assert resolved_maya_id == "valid-maya"
    assert any(
        record.levelno == logging.DEBUG and "corrupt.json" in record.getMessage()
        for record in caplog.records
    )

    # Simulate PermissionError / OSError when persisting a new project file
    original_write_text = Path.write_text
    error_to_raise: list[OSError] = [PermissionError("read-only projects dir")]

    def failing_write_text(self: Path, *args, **kwargs):
        if self.parent == projects_dir and error_to_raise:
            raise error_to_raise[0]
        return original_write_text(self, *args, **kwargs)

    with patch.object(Path, "write_text", failing_write_text):
        with pytest.raises(PermissionError):
            projects.get_or_create_project_id(unwritable)

        error_to_raise[0] = OSError("disk full")
        with pytest.raises(OSError):
            projects.get_or_create_project_id(unwritable)

    # Neither failure may leave a JSON file or cache an unpersisted ID
    assert sorted(p.name for p in projects_dir.glob("*.json")) == [
        "corrupt.json",
        "valid-maya.json",
    ]

    # Once writable again, a subsequent call must persist a new <uuid>.json on disk
    persisted_id = projects.get_or_create_project_id(unwritable)
    persisted_file = projects_dir / f"{persisted_id}.json"
    assert persisted_file.is_file()
    persisted_payload = json.loads(persisted_file.read_text(encoding="utf-8"))
    assert persisted_payload["projectResources"]["resources"] == [
        {"gitFolder": {"folderUri": f"file://{unwritable.resolve()}"}}
    ]


def test_edge_proj_ln_adversarial_uri_and_malformed_record_boundaries(tmp_path, monkeypatch):
    """Adversarial edge cases: root '/', encoded spaces, broken .git symlink, malformed JSON shapes."""
    mock_home = tmp_path / "home_adv"
    projects_dir = mock_home / ".gemini/config/projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "USER_HOME_DIR", mock_home)
    default_proj = tmp_path / "default_proj"
    default_proj.mkdir()
    monkeypatch.setattr(config, "PROJECT_DIR", default_proj)

    # Empty JSON file, non-dict JSON root, missing/invalid projectResources, malformed gitFolder, broken symlink
    (projects_dir / "00-empty.json").write_text("", encoding="utf-8")
    (projects_dir / "01-list-root.json").write_text("[]", encoding="utf-8")
    (projects_dir / "02-bad-pr.json").write_text(json.dumps({"id": "bad-pr", "projectResources": "nope"}), encoding="utf-8")
    (projects_dir / "03-bad-res.json").write_text(json.dumps({"id": "bad-res", "projectResources": {"resources": "nope"}}), encoding="utf-8")
    (projects_dir / "04-empty-gitfolder.json").write_text(
        json.dumps({"id": "empty-gf", "projectResources": {"resources": [{"gitFolder": ""}, {"folderUri": "file://"}, {"gitFolder": {"folderUri": 123}}, {}]}}),
        encoding="utf-8",
    )
    (projects_dir / "05-dangling.json").symlink_to(tmp_path / "does-not-exist.json")

    # Root '/' must not falsely match {"gitFolder": ""} or {"folderUri": "file://"}
    projects.clear_project_cache()
    root_id = projects.get_or_create_project_id("/")
    assert root_id != "empty-gf"
    projects.clear_project_cache()
    assert projects.get_or_create_project_id("file:///") == root_id

    # Whitespace-only id falls back to file stem; percent-encoded file:// URI matches spaces on disk
    space_ws = tmp_path / "hub" / "my workspace"
    space_ws.mkdir(parents=True)
    (projects_dir / "ws-stem-id.json").write_text(
        json.dumps(
            {
                "id": "   ",
                "projectResources": {"resources": [{"folderUri": f"file://{space_ws.resolve()}".replace(" ", "%20") + "/"}]},
            }
        ),
        encoding="utf-8",
    )
    projects.clear_project_cache()
    assert projects.get_or_create_project_id(space_ws) == "ws-stem-id"
    projects.clear_project_cache()
    assert projects.get_or_create_project_id(f"file://{space_ws}".replace(" ", "%20") + "/") == "ws-stem-id"

    # Broken .git symlink falls back to flat folderUri; symlinked workspace resolves canonical path
    broken_git_ws = tmp_path / "hub" / "broken-git-symlink"
    broken_git_ws.mkdir(parents=True)
    (broken_git_ws / ".git").symlink_to(tmp_path / "missing-git-target")
    projects.clear_project_cache()
    broken_id = projects.get_or_create_project_id(broken_git_ws)
    broken_payload = json.loads((projects_dir / f"{broken_id}.json").read_text(encoding="utf-8"))
    assert broken_payload["projectResources"]["resources"] == [
        {"folderUri": f"file://{broken_git_ws.resolve()}"}
    ]
    assert "permissionGrants" not in broken_payload

    real_git_ws = tmp_path / "hub" / "real-git"
    (real_git_ws / ".git").mkdir(parents=True)
    alias_ws = tmp_path / "hub" / "alias-git"
    alias_ws.symlink_to(real_git_ws)
    projects.clear_project_cache()
    alias_id = projects.get_or_create_project_id(alias_ws)
    projects.clear_project_cache()
    assert projects.get_or_create_project_id(real_git_ws) == alias_id
    alias_payload = json.loads((projects_dir / f"{alias_id}.json").read_text(encoding="utf-8"))
    assert alias_payload["projectResources"]["resources"] == [
        {"gitFolder": {"folderUri": f"file://{real_git_ws.resolve()}"}}
    ]


