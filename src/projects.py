import json
import uuid
from pathlib import Path
from . import config

_PROJECT_ID_CACHE: dict[str, str] = {}


def clear_project_cache() -> None:
    """Clears the in-memory project ID cache."""
    _PROJECT_ID_CACHE.clear()


def _matches_project_uri(res: dict, target_uri: str) -> bool:
    """Checks if a project resource item matches the target URI, tolerating variations."""
    if not isinstance(res, dict):
        return False
    norm_target = target_uri.rstrip("/")

    # Check folderUri
    folder_uri = res.get("folderUri")
    if isinstance(folder_uri, str) and folder_uri.rstrip("/") == norm_target:
        return True

    # Check gitFolder (can be dict, str, or None)
    git_folder = res.get("gitFolder")
    if isinstance(git_folder, dict):
        git_uri = git_folder.get("folderUri")
        if isinstance(git_uri, str) and git_uri.rstrip("/") == norm_target:
            return True
    elif isinstance(git_folder, str):
        if git_folder.rstrip("/") == norm_target or f"file://{git_folder}".rstrip("/") == norm_target:
            return True

    return False


def get_or_create_project_id(workspace_path: str | Path | None = None) -> str:
    ws_str = str(workspace_path).strip() if workspace_path is not None else ""
    if ws_str.startswith("file://"):
        ws_str = ws_str[7:]

    if not ws_str or ws_str.lower() in ("", "outside-of-project", "none", "null"):
        path_resolved = Path(config.PROJECT_DIR).resolve()
    else:
        path_resolved = Path(ws_str).resolve()

    user_home_resolved = Path(config.USER_HOME_DIR).resolve()
    project_dir_resolved = Path(config.PROJECT_DIR).resolve()
    if path_resolved == user_home_resolved and path_resolved != project_dir_resolved:
        path_resolved = project_dir_resolved

    path_str = str(path_resolved)
    if path_str in _PROJECT_ID_CACHE:
        return _PROJECT_ID_CACHE[path_str]

    target_uri = f"file://{path_str}"
    projects_dir = Path(config.USER_HOME_DIR) / ".gemini/config/projects"
    projects_dir.mkdir(parents=True, exist_ok=True)

    # 1. Search existing project files
    for p_file in projects_dir.glob("*.json"):
        try:
            data = json.loads(p_file.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                continue
            p_id = data.get("id") or p_file.stem
            resources = data.get("projectResources", {})
            if isinstance(resources, dict):
                for res in resources.get("resources", []):
                    if _matches_project_uri(res, target_uri):
                        if p_id:
                            _PROJECT_ID_CACHE[path_str] = p_id
                            return p_id
        except Exception as e:
            config.logger.debug("Failed to parse project file %s: %s", p_file, e)
            continue

    # 2. If not found, create a new project configuration
    new_id = str(uuid.uuid4())
    folder_name = path_resolved.name or "project"
    proj_data = {
        "id": new_id,
        "name": folder_name,
        "projectResources": {
            "resources": [
                {"folderUri": target_uri}
            ]
        },
        "settings": {},
        "isWorkspaceOnly": False
    }
    new_proj_file = projects_dir / f"{new_id}.json"
    new_proj_file.write_text(json.dumps(proj_data, indent=2), encoding="utf-8")
    config.logger.info("Created new Antigravity project '%s' (id=%s) for %s", folder_name, new_id, target_uri)
    _PROJECT_ID_CACHE[path_str] = new_id
    return new_id
