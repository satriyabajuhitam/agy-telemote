import os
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
TELEGRAM_ALLOWED_USERS = set()
for item in _raw_allowed.split(","):
    item = item.strip()
    if item.isdigit() or (item.startswith("-") and item[1:].isdigit()):
        TELEGRAM_ALLOWED_USERS.add(int(item))

def is_user_allowed(user_id: int) -> bool:
    if not TELEGRAM_ALLOWED_USERS:
        return False
    return user_id in TELEGRAM_ALLOWED_USERS

# Antigravity Settings
USER_HOME_DIR = Path(os.getenv("HOME", str(Path.home())))
_default_ws = Path("/srv/agy-workspaces") if Path("/srv/agy-workspaces").is_dir() else (USER_HOME_DIR / "agy-workspaces")
DEFAULT_WORKSPACE_ROOT = Path(os.getenv("DEFAULT_WORKSPACE_ROOT", str(_default_ws)))
NO_PROJECT_ID = "outside-of-project"

DEFAULT_MODEL = os.getenv("DEFAULT_MODEL", "flash").strip().lower()
ALLOWED_MODELS = {"flash_lite", "flash", "pro"}
if DEFAULT_MODEL not in ALLOWED_MODELS:
    DEFAULT_MODEL = "flash"

AGY_BIN = Path(os.getenv("AGY_BIN", str(USER_HOME_DIR / ".local/bin/agy")))
AGENTAPI_BIN = AGY_BIN
BRAIN_DIR = Path(os.getenv("BRAIN_DIR", str(USER_HOME_DIR / ".gemini/antigravity-cli/brain")))

# Antigravity Auth / Daemon Environment
ANTIGRAVITY_LS_ADDRESS = os.getenv("ANTIGRAVITY_LS_ADDRESS", "").strip()
ANTIGRAVITY_CSRF_TOKEN = os.getenv("ANTIGRAVITY_CSRF_TOKEN", "").strip()

# Local STT Settings
WHISPER_MODEL = os.getenv("WHISPER_MODEL", "base").strip()
WHISPER_DEVICE = os.getenv("WHISPER_DEVICE", "cpu").strip()
WHISPER_COMPUTE_TYPE = os.getenv("WHISPER_COMPUTE_TYPE", "int8").strip()
STT_IDLE_TTL = int(os.getenv("STT_IDLE_TTL", "1200"))

# Database
DB_PATH = Path(os.getenv("DB_PATH", str(BASE_DIR / "gateway.db")))

# Logging
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").strip().upper()
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=getattr(logging, LOG_LEVEL, logging.INFO),
)
logger = logging.getLogger("tele-gateway")
