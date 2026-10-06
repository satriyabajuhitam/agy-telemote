import logging
import os
import sys
import types
import warnings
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
_default_ws_root = Path("/srv/agy-workspaces") if Path("/srv/agy-workspaces").is_dir() else (USER_HOME_DIR / "agy-workspaces")
_raw_project_dir = os.getenv("PROJECT_DIR", "").strip()
PROJECT_DIR = Path(_raw_project_dir if _raw_project_dir else str(_default_ws_root / "default")).resolve()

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
STT_IDLE_TTL = int(os.getenv("STT_IDLE_TTL", "300"))
ENABLE_VOICE = os.getenv("ENABLE_VOICE", "true").strip().lower() == "true"

# Gateway State
GATEWAY_DIR = PROJECT_DIR / ".gateway"
DB_PATH = Path(os.getenv("DB_PATH", str(GATEWAY_DIR / "state.db")))
UPLOADS_DIR = GATEWAY_DIR / "uploads"

# Logging
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").strip().upper()
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=getattr(logging, LOG_LEVEL, logging.INFO),
)
logger = logging.getLogger("agy-telemote")


class _ConfigModule(types.ModuleType):
    @property
    def DEFAULT_WORKSPACE_ROOT(self):
        warnings.warn("DEFAULT_WORKSPACE_ROOT is deprecated and will be removed in Phase 3", DeprecationWarning, stacklevel=2)
        val = self.__dict__.get("_custom_DEFAULT_WORKSPACE_ROOT")
        if val is not None:
            return val
        return PROJECT_DIR.parent if PROJECT_DIR.parent.name else _default_ws_root

    @DEFAULT_WORKSPACE_ROOT.setter
    def DEFAULT_WORKSPACE_ROOT(self, value):
        self._custom_DEFAULT_WORKSPACE_ROOT = value

    @DEFAULT_WORKSPACE_ROOT.deleter
    def DEFAULT_WORKSPACE_ROOT(self):
        self.__dict__.pop("_custom_DEFAULT_WORKSPACE_ROOT", None)

    @property
    def NO_PROJECT_ID(self):
        warnings.warn("NO_PROJECT_ID is deprecated and will be removed in Phase 2", DeprecationWarning, stacklevel=2)
        val = self.__dict__.get("_custom_NO_PROJECT_ID")
        if val is not None:
            return val
        return "outside-of-project"

    @NO_PROJECT_ID.setter
    def NO_PROJECT_ID(self, value):
        self._custom_NO_PROJECT_ID = value

    @NO_PROJECT_ID.deleter
    def NO_PROJECT_ID(self):
        self.__dict__.pop("_custom_NO_PROJECT_ID", None)

sys.modules[__name__].__class__ = _ConfigModule
