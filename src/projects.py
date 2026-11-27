import json
import uuid
from pathlib import Path
from urllib.parse import unquote
from . import config

_PROJECT_ID_CACHE: dict[str, str] = {}


def clear_project_cache() -> None:
    """Clears the in-memory project ID cache."""
    _PROJECT_ID_CACHE.clear()


def _normalize_uri(uri: str) -> str:
    """Normalizes a URI by stripping trailing slashes while preserving root 'file:///'."""
    if not uri or uri == "file://":
        return ""
    stripped = uri.rstrip("/")
    if stripped == "file:" and uri.startswith("file:///"):
        return "file:///"
    return stripped


def _uri_matches(candidate: str, norm_target: str) -> bool:
    """Checks whether candidate matches norm_target, handling trailing slashes and percent-encoding."""
    if not candidate or not norm_target:
        return False
    if _normalize_uri(candidate) == norm_target:
        return True
    if "%" in candidate and _normalize_uri(unquote(candidate)) == norm_target:
        return True
    return False


def _matches_project_uri(res: object, target_uri: str) -> bool:
    """Checks if a project resource item matches the target URI, tolerating variations."""
    if not isinstance(res, dict):
        return False
    norm_target = _normalize_uri(target_uri)

    # Check folderUri
    folder_uri = res.get("folderUri")
    if isinstance(folder_uri, str) and _uri_matches(folder_uri, norm_target):
        return True

    # Check gitFolder (can be dict, str, or None)
    git_folder = res.get("gitFolder")
    if isinstance(git_folder, dict):
        git_uri = git_folder.get("folderUri")
        if isinstance(git_uri, str) and _uri_matches(git_uri, norm_target):
            return True
    elif isinstance(git_folder, str) and git_folder.strip():
        if _uri_matches(git_folder, norm_target):
            return True
        if not git_folder.startswith("file://") and _uri_matches(f"file://{git_folder}", norm_target):
            return True

    return False


def _build_project_resource(path_resolved: Path, target_uri: str) -> dict[str, object]:
    """Builds native gitFolder resource for Git-backed workspaces, flat folderUri otherwise."""
    if (path_resolved / ".git").exists():
        return {"gitFolder": {"folderUri": target_uri}}
    return {"folderUri": target_uri}


def get_or_create_project_id(workspace_path: str | Path | None = None) -> str:
    raw_ws = str(workspace_path).strip() if workspace_path is not None else ""
    ws_str = raw_ws
    if ws_str.startswith("file://localhost/"):
        ws_str = ws_str[len("file://localhost"):]
    elif ws_str.startswith("file://"):
        ws_str = ws_str[7:]
    if raw_ws.startswith("file://") and "%" in ws_str and not Path(ws_str).exists():
        ws_str = unquote(ws_str)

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

    # 1. Search existing project files in deterministic order
    for p_file in sorted(projects_dir.glob("*.json")):
        if not p_file.is_file():
            continue
        try:
            data = json.loads(p_file.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                continue
            raw_id = data.get("id")
            p_id = raw_id.strip() if isinstance(raw_id, str) and raw_id.strip() else p_file.stem
            resources = data.get("projectResources")
            if isinstance(resources, dict):
                raw_entries = resources.get("resources")
                if isinstance(raw_entries, list):
                    for res in raw_entries:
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
    proj_data: dict[str, object] = {
        "id": new_id,
        "name": folder_name,
        "projectResources": {
            "resources": [_build_project_resource(path_resolved, target_uri)]
        },
        "settings": {},
        "isWorkspaceOnly": False,
    }
    new_proj_file = projects_dir / f"{new_id}.json"
    new_proj_file.write_text(json.dumps(proj_data, indent=2), encoding="utf-8")
    config.logger.info("Created new Antigravity project '%s' (id=%s) for %s", folder_name, new_id, target_uri)
    _PROJECT_ID_CACHE[path_str] = new_id
    return new_id
