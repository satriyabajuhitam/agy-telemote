import os
import json
import uuid
import logging
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

# Load environment variables
env_file = BASE_DIR / ".env"
if env_file.exists():
    load_dotenv(env_file)
else:
    load_dotenv()

# Telegram Settings
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
_raw_allowed = os.getenv("TELEGRAM_ALLOWED_USERS", "").strip()
TELEGRAM_ALLOWED_USERS: set[int] = set()
for item in _raw_allowed.split(","):
    item = item.strip()
    if item.isdigit() or (item.startswith("-") and item[1:].isdigit()):
        TELEGRAM_ALLOWED_USERS.add(int(item))

# Antigravity Settings
DEFAULT_WORKSPACE_ROOT = Path(os.getenv("DEFAULT_WORKSPACE_ROOT", "/srv/agy-workspaces"))
DEFAULT_MODEL = os.getenv("DEFAULT_MODEL", "flash").strip().lower()
ALLOWED_MODELS = {"flash_lite", "flash", "pro"}
if DEFAULT_MODEL not in ALLOWED_MODELS:
    DEFAULT_MODEL = "flash"

AGENTAPI_BIN = Path(os.getenv("AGENTAPI_BIN", "/home/agyuser/.gemini/antigravity-cli/bin/agentapi"))
BRAIN_DIR = Path(os.getenv("BRAIN_DIR", "/home/agyuser/.gemini/antigravity-cli/brain"))

# Antigravity Auth / Daemon Environment
ANTIGRAVITY_LS_ADDRESS = os.getenv("ANTIGRAVITY_LS_ADDRESS", "").strip()
ANTIGRAVITY_CSRF_TOKEN = os.getenv("ANTIGRAVITY_CSRF_TOKEN", "").strip()

# Local STT Settings
WHISPER_MODEL = os.getenv("WHISPER_MODEL", "base").strip()
WHISPER_DEVICE = os.getenv("WHISPER_DEVICE", "cpu").strip()
WHISPER_COMPUTE_TYPE = os.getenv("WHISPER_COMPUTE_TYPE", "int8").strip()

# Database
DB_PATH = Path(os.getenv("DB_PATH", str(BASE_DIR / "gateway.db")))

# Logging
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").strip().upper()
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=getattr(logging, LOG_LEVEL, logging.INFO),
)
logger = logging.getLogger("tele-gateway")

def is_user_allowed(user_id: int) -> bool:
    """Check if user_id is in allowed list."""
    if not TELEGRAM_ALLOWED_USERS:
        return False
    return user_id in TELEGRAM_ALLOWED_USERS

def get_or_create_project_id(workspace_path: str | Path) -> str:
    """
    Finds or creates a project ID JSON file in ~/.gemini/config/projects/
    corresponding to the workspace path.
    """
    path_str = str(Path(workspace_path).resolve())
    target_uri = f"file://{path_str}"
    projects_dir = Path("/home/agyuser/.gemini/config/projects")
    projects_dir.mkdir(parents=True, exist_ok=True)

    # 1. Search existing project files for matching folderUri
    for p_file in projects_dir.glob("*.json"):
        try:
            data = json.loads(p_file.read_text(encoding="utf-8"))
            p_id = data.get("id")
            resources = data.get("projectResources", {})
            for res in resources.get("resources", []):
                if res.get("folderUri") == target_uri or res.get("gitFolder", {}).get("folderUri") == target_uri:
                    return p_id
        except Exception:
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
    logger.info("Created new Antigravity project '%s' (id=%s) for %s", folder_name, new_id, target_uri)
    return new_id

def get_antigravity_env(workspace_path: str | Path | None = None) -> dict:
    """
    Returns clean environment dictionary required for agentapi CLI.
    Dynamically maps workspace_path to its corresponding Antigravity project ID.
    """
    env = {
        "HOME": "/home/agyuser",
        "USER": "agyuser",
        "PATH": f"/home/agyuser/.local/bin:/home/agyuser/.gemini/antigravity-cli/bin:{os.environ.get('PATH', '/usr/local/bin:/usr/bin:/bin')}",
    }

    ls_addr = ANTIGRAVITY_LS_ADDRESS
    csrf_token = ANTIGRAVITY_CSRF_TOKEN

    # Auto-detect LS address & CSRF token from running /proc/*/environ if missing
    if not (ls_addr and csrf_token):
        for pid_dir in Path("/proc").glob("[0-9]*"):
            try:
                env_path = pid_dir / "environ"
                if env_path.exists():
                    data = env_path.read_bytes().split(b"\x00")
                    for item in data:
                        if b"=" in item:
                            k, v = item.decode("utf-8", errors="ignore").split("=", 1)
                            if k == "ANTIGRAVITY_LS_ADDRESS" and not ls_addr:
                                ls_addr = v
                            elif k == "ANTIGRAVITY_CSRF_TOKEN" and not csrf_token:
                                csrf_token = v
                    if ls_addr and csrf_token:
                        break
            except Exception:
                continue

    env["ANTIGRAVITY_LS_ADDRESS"] = ls_addr or "localhost:43537"
    env["ANTIGRAVITY_CSRF_TOKEN"] = csrf_token or "b7564efb-2bf6-453f-87ad-7a4bd242d6d6"

    # Resolve project ID for the target workspace
    if workspace_path:
        env["ANTIGRAVITY_PROJECT_ID"] = get_or_create_project_id(workspace_path)
    else:
        env["ANTIGRAVITY_PROJECT_ID"] = get_or_create_project_id(DEFAULT_WORKSPACE_ROOT)

    return env
