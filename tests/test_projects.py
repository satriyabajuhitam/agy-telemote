import json
from pathlib import Path
from unittest.mock import patch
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


