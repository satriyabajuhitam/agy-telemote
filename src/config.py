import os
import re
import json
import uuid
import socket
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
SCRATCH_WORKSPACE = Path(os.getenv("SCRATCH_WORKSPACE", str(DEFAULT_WORKSPACE_ROOT / "scratch")))
SCRATCH_PROJECT_ID = "outside-of-project"
os.makedirs(SCRATCH_WORKSPACE, exist_ok=True)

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
    path_resolved = Path(workspace_path).resolve()
    if path_resolved == SCRATCH_WORKSPACE.resolve() or path_resolved.name == "scratch":
        return SCRATCH_PROJECT_ID

    path_str = str(path_resolved)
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

def is_socket_alive(addr_str: str) -> bool:
    """Checks whether host:port has an active listening TCP socket."""
    if not addr_str or ":" not in addr_str:
        return False
    try:
        host, port_str = addr_str.strip().split(":", 1)
        with socket.create_connection((host, int(port_str)), timeout=0.2):
            return True
    except Exception:
        return False

def _save_active_credentials(addr: str, token: str) -> None:
    """Persists active LS credentials into a shared JSON cache."""
    try:
        cache_file = Path("/home/agyuser/.gemini/antigravity-cli/.active_ls.json")
        cache_file.write_text(json.dumps({"address": addr, "token": token}), encoding="utf-8")
    except Exception:
        pass

def get_active_ls_credentials() -> tuple[str, str]:
    """
    Dynamically finds active Antigravity Language Server address & CSRF token.
    Validates TCP socket connectivity and self-heals across restarts.
    """
    global ANTIGRAVITY_LS_ADDRESS, ANTIGRAVITY_CSRF_TOKEN

    # 1. Check currently cached in-memory address
    if ANTIGRAVITY_LS_ADDRESS and is_socket_alive(ANTIGRAVITY_LS_ADDRESS) and ANTIGRAVITY_CSRF_TOKEN:
        return ANTIGRAVITY_LS_ADDRESS, ANTIGRAVITY_CSRF_TOKEN

    # 2. Check cache file in ~/.gemini/antigravity-cli/.active_ls.json
    cache_file = Path("/home/agyuser/.gemini/antigravity-cli/.active_ls.json")
    if cache_file.exists():
        try:
            c_data = json.loads(cache_file.read_text(encoding="utf-8"))
            c_addr = c_data.get("address", "")
            c_token = c_data.get("token", "")
            if c_addr and c_token and is_socket_alive(c_addr):
                ANTIGRAVITY_LS_ADDRESS = c_addr
                ANTIGRAVITY_CSRF_TOKEN = c_token
                return c_addr, c_token
        except Exception:
            pass

    # 3. Scan running processes in /proc/*/environ
    my_pid = os.getpid()
    for pid_dir in Path("/proc").glob("[0-9]*"):
        if pid_dir.name == str(my_pid):
            continue
        try:
            env_bytes = (pid_dir / "environ").read_bytes()
            if b"ANTIGRAVITY_LS_ADDRESS" in env_bytes and b"ANTIGRAVITY_CSRF_TOKEN" in env_bytes:
                f_addr, f_token = None, None
                for item in env_bytes.split(b"\x00"):
                    if item.startswith(b"ANTIGRAVITY_LS_ADDRESS="):
                        f_addr = item.split(b"=", 1)[1].decode("utf-8", errors="ignore")
                    elif item.startswith(b"ANTIGRAVITY_CSRF_TOKEN="):
                        f_token = item.split(b"=", 1)[1].decode("utf-8", errors="ignore")
                if f_addr and f_token and is_socket_alive(f_addr):
                    ANTIGRAVITY_LS_ADDRESS = f_addr
                    ANTIGRAVITY_CSRF_TOKEN = f_token
                    _save_active_credentials(f_addr, f_token)
                    logger.info("Auto-discovered active Antigravity credentials: %s", f_addr)
                    return f_addr, f_token
        except Exception:
            continue

    # 4. Fallback: Scan latest daemon log file for listening port
    log_dir = Path("/home/agyuser/.gemini/antigravity-cli/log")
    if log_dir.is_dir():
        log_files = sorted(log_dir.glob("cli-*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
        for log_f in log_files[:3]:
            try:
                for line in reversed(log_f.read_text(encoding="utf-8", errors="ignore").splitlines()[-200:]):
                    m = re.search(r"Language server listening on random port at (\d+) for HTTP", line)
                    if m:
                        candidate_port = m.group(1)
                        candidate_addr = f"localhost:{candidate_port}"
                        if is_socket_alive(candidate_addr):
                            token = ANTIGRAVITY_CSRF_TOKEN or "eee8a125-131c-40f7-b40d-ed69149b82e8"
                            ANTIGRAVITY_LS_ADDRESS = candidate_addr
                            ANTIGRAVITY_CSRF_TOKEN = token
                            _save_active_credentials(candidate_addr, token)
                            logger.info("Found live Antigravity port from daemon log: %s", candidate_addr)
                            return candidate_addr, token
            except Exception:
                continue

    fallback_addr = ANTIGRAVITY_LS_ADDRESS or "localhost:37343"
    fallback_token = ANTIGRAVITY_CSRF_TOKEN or "eee8a125-131c-40f7-b40d-ed69149b82e8"
    return fallback_addr, fallback_token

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

    ls_addr, csrf_token = get_active_ls_credentials()
    env["ANTIGRAVITY_LS_ADDRESS"] = ls_addr
    env["ANTIGRAVITY_CSRF_TOKEN"] = csrf_token

    # Resolve project ID for the target workspace
    if workspace_path:
        env["ANTIGRAVITY_PROJECT_ID"] = get_or_create_project_id(workspace_path)
    else:
        env["ANTIGRAVITY_PROJECT_ID"] = SCRATCH_PROJECT_ID

    return env

