import json
import uuid
from pathlib import Path
from . import config

def get_or_create_project_id(workspace_path: str | Path | None) -> str:
    if not workspace_path or str(workspace_path).strip() in ("", "outside-of-project", "None"):
        return config.NO_PROJECT_ID

    path_resolved = Path(workspace_path).resolve()
    if path_resolved == config.USER_HOME_DIR:
        return config.NO_PROJECT_ID

    path_str = str(path_resolved)
    target_uri = f"file://{path_str}"
    projects_dir = config.USER_HOME_DIR / ".gemini/config/projects"
    projects_dir.mkdir(parents=True, exist_ok=True)

    # 1. Search existing project files
    for p_file in projects_dir.glob("*.json"):
        try:
            data = json.loads(p_file.read_text(encoding="utf-8"))
            p_id = data.get("id")
            resources = data.get("projectResources", {})
            for res in resources.get("resources", []):
                if res.get("folderUri") == target_uri or res.get("gitFolder", {}).get("folderUri") == target_uri:
                    return p_id
        except Exception as e:
            config.logger.debug("Failed to parse project file %s: %s", p_file, e)
            continue

    # 2. If not found, create a new project configuration
    new_id = str(uuid.uuid4())
    folder_name = Path(path_str).name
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
    return new_id
