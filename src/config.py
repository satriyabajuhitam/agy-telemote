import logging
import os
import sys
import types
import warnings
from pathlib import Path
from typing import Optional
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
USER_HOME_DIR = Path(os.getenv("HOME", str(Path.home())))
AGY_AGENT = os.getenv("AGY_AGENT", "").strip()


def resolve_env_file(
    agent: Optional[str] = None,
    explicit_file: Optional[str | Path] = None,
    cli_args: Optional[list[str]] = None,
    base_dir: Optional[Path] = None,
    home_dir: Optional[Path] = None,
) -> Optional[Path]:
    """
    Resolve active environment file based on priority:
    1. Explicit --env flag or AGY_ENV_FILE environment variable (or explicit_file parameter).
    2. ~/.config/agy-telemote/<AGY_AGENT>.env (if AGY_AGENT is set).
    3. BASE_DIR / "environments" / f"{AGY_AGENT}.env" (if AGY_AGENT is set).
    4. BASE_DIR / ".env" (default / standalone fallback).
    """
    b_dir = (base_dir if base_dir is not None else BASE_DIR).resolve()
    h_dir = (home_dir if home_dir is not None else USER_HOME_DIR).resolve()

    # 1. Explicit CLI argument or explicit_file or AGY_ENV_FILE
    args = sys.argv[1:] if cli_args is None else cli_args
    cli_env: Optional[str] = None
    for i, arg in enumerate(args):
        if arg.startswith("--env="):
            cli_env = arg.split("=", 1)[1].strip()
            if cli_env:
                break
        elif arg == "--env" and i + 1 < len(args):
            cli_env = args[i + 1].strip()
            if cli_env:
                break

    if cli_env:
        return Path(cli_env).expanduser().resolve()

    if explicit_file:
        return Path(explicit_file).expanduser().resolve()

    env_var_file = os.getenv("AGY_ENV_FILE", "").strip()
    if env_var_file:
        return Path(env_var_file).expanduser().resolve()

    # 2 & 3. AGY_AGENT resolution
    agent_name = agent.strip() if agent is not None else os.getenv("AGY_AGENT", "").strip()
    if agent_name:
        user_config_file = h_dir / ".config" / "agy-telemote" / f"{agent_name}.env"
        if user_config_file.is_file():
            return user_config_file.resolve()

        agent_env_dir = b_dir / "environments" / f"{agent_name}.env"
        if agent_env_dir.is_file():
            return agent_env_dir.resolve()

    # 4. Standalone / legacy fallback
    default_env = b_dir / ".env"
    if default_env.is_file():
        return default_env.resolve()

    return None


# Load environment variables
ENV_FILE = resolve_env_file()
env_file = ENV_FILE
if env_file and env_file.is_file():
    load_dotenv(env_file)
else:
    load_dotenv()

# Re-read AGY_AGENT in case it was loaded from the env file
AGY_AGENT = os.getenv("AGY_AGENT", "").strip()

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
_default_ws_root = Path("/srv/agy-workspaces") if Path("/srv/agy-workspaces").is_dir() else (USER_HOME_DIR / "agy-workspaces")
_raw_project_dir = os.getenv("PROJECT_DIR", "").strip()
PROJECT_DIR = Path(_raw_project_dir if _raw_project_dir else str(_default_ws_root / "default")).resolve()

_raw_workspace_root = os.getenv("WORKSPACE_ROOT", "").strip()
WORKSPACE_ROOT: Path = (
    Path(_raw_workspace_root).expanduser().resolve()
    if _raw_workspace_root
    else _default_ws_root.resolve()
)

_raw_allowed_roots = os.getenv("ALLOWED_WORKSPACE_ROOTS", "").strip()
ALLOWED_WORKSPACE_ROOTS: tuple[Path, ...] = tuple(
    Path(p.strip()).expanduser().resolve()
    for p in _raw_allowed_roots.split(",")
    if p.strip()
)

PRIMARY_MODELS = [
    "gemini-3.8-flash",
    "claude-sonnet-4-6",
    "claude-opus-4-6-thinking",
    "gpt-oss-120b-medium",
]
MODEL_ALIASES = {
    "flash": "gemini-3.8-flash",
    "gemini": "gemini-3.8-flash",
    "gemini-flash": "gemini-3.8-flash",
    "flash_lite": "gemini-3.8-flash",
    "pro": "gemini-3.8-flash",
    "claude": "claude-sonnet-4-6",
    "sonnet": "claude-sonnet-4-6",
    "claude-sonnet": "claude-sonnet-4-6",
    "opus": "claude-opus-4-6-thinking",
    "claude-opus": "claude-opus-4-6-thinking",
    "gpt": "gpt-oss-120b-medium",
    "gpt-oss": "gpt-oss-120b-medium",
    "gpt-oss-120b": "gpt-oss-120b-medium",
}
ALLOWED_MODELS = set(PRIMARY_MODELS) | set(MODEL_ALIASES.keys())
DEFAULT_MODEL = os.getenv("DEFAULT_MODEL", "gemini-3.8-flash").strip().lower()
if DEFAULT_MODEL not in ALLOWED_MODELS:
    DEFAULT_MODEL = "gemini-3.8-flash"

DEFAULT_EFFORT = os.getenv("DEFAULT_EFFORT", "medium").strip().lower()
ALLOWED_EFFORTS = {"low", "medium", "high"}
if DEFAULT_EFFORT not in ALLOWED_EFFORTS:
    DEFAULT_EFFORT = "medium"

AGY_BIN = Path(os.getenv("AGY_BIN", str(USER_HOME_DIR / ".local/bin/agy")))
AGENTAPI_BIN = AGY_BIN
BRAIN_DIR = Path(os.getenv("BRAIN_DIR", str(USER_HOME_DIR / ".gemini/antigravity-cli/brain")))
_raw_max_agents = os.getenv("MAX_CONCURRENT_AGENTS", "2").strip()
try:
    MAX_CONCURRENT_AGENTS = int(_raw_max_agents)
    if MAX_CONCURRENT_AGENTS <= 0:
        MAX_CONCURRENT_AGENTS = 2
except ValueError:
    MAX_CONCURRENT_AGENTS = 2

# Antigravity Auth / Daemon Environment
ANTIGRAVITY_LS_ADDRESS = os.getenv("ANTIGRAVITY_LS_ADDRESS", "").strip()
ANTIGRAVITY_CSRF_TOKEN = os.getenv("ANTIGRAVITY_CSRF_TOKEN", "").strip()

# Local STT Settings
WHISPER_MODEL = os.getenv("WHISPER_MODEL", "base").strip()
WHISPER_DEVICE = os.getenv("WHISPER_DEVICE", "cpu").strip()
WHISPER_COMPUTE_TYPE = os.getenv("WHISPER_COMPUTE_TYPE", "int8").strip()
STT_IDLE_TTL = int(os.getenv("STT_IDLE_TTL", "300"))
ENABLE_VOICE = os.getenv("ENABLE_VOICE", "true").strip().lower() in ("true", "1", "yes")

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

_TRUTHY_BOOLEAN_STRINGS = frozenset({"true", "1", "yes", "on"})
_FALSY_BOOLEAN_STRINGS = frozenset({"false", "0", "no", "off"})


def _parse_bool_env(raw_value: Optional[object], default: bool = True, var_name: str = "") -> bool:
    if raw_value is None:
        return default
    if not isinstance(raw_value, str):
        logger.warning(
            "Invalid boolean value %r for %s; defaulting to %s",
            raw_value,
            var_name or "environment variable",
            default,
        )
        return default
    normalized = raw_value.strip().lower()
    if not normalized:
        return default
    if normalized in _TRUTHY_BOOLEAN_STRINGS:
        return True
    if normalized in _FALSY_BOOLEAN_STRINGS:
        return False
    logger.warning(
        "Invalid boolean value %r for %s; defaulting to %s",
        raw_value,
        var_name or "environment variable",
        default,
    )
    return default


INJECT_ORIGIN_METADATA: bool = _parse_bool_env(
    os.getenv("INJECT_ORIGIN_METADATA"),
    default=True,
    var_name="INJECT_ORIGIN_METADATA",
)

INJECT_REPLY_CONTEXT: bool = _parse_bool_env(
    os.getenv("INJECT_REPLY_CONTEXT"),
    default=True,
    var_name="INJECT_REPLY_CONTEXT",
)

ALLOW_DM_TOPICS: bool = _parse_bool_env(
    os.getenv("ALLOW_DM_TOPICS"),
    default=False,
    var_name="ALLOW_DM_TOPICS",
)

LOCK_SINGLE_PROJECT: bool = _parse_bool_env(
    os.getenv("LOCK_SINGLE_PROJECT"),
    default=False,
    var_name="LOCK_SINGLE_PROJECT",
)


class _ConfigModule(types.ModuleType):
    @property
    def DEFAULT_WORKSPACE_ROOT(self) -> Path:
        warnings.warn("DEFAULT_WORKSPACE_ROOT is deprecated and will be removed in Phase 3", DeprecationWarning, stacklevel=2)
        val = self.__dict__.get("_custom_DEFAULT_WORKSPACE_ROOT")
        if val is not None:
            return Path(val)
        return PROJECT_DIR.parent if PROJECT_DIR.parent.name else _default_ws_root

    @DEFAULT_WORKSPACE_ROOT.setter
    def DEFAULT_WORKSPACE_ROOT(self, value: Path) -> None:
        self._custom_DEFAULT_WORKSPACE_ROOT = value

    @DEFAULT_WORKSPACE_ROOT.deleter
    def DEFAULT_WORKSPACE_ROOT(self) -> None:
        self.__dict__.pop("_custom_DEFAULT_WORKSPACE_ROOT", None)

    @property
    def NO_PROJECT_ID(self) -> str:
        warnings.warn("NO_PROJECT_ID is deprecated and will be removed in Phase 2", DeprecationWarning, stacklevel=2)
        val = self.__dict__.get("_custom_NO_PROJECT_ID")
        if val is not None:
            return str(val)
        return "outside-of-project"

    @NO_PROJECT_ID.setter
    def NO_PROJECT_ID(self, value: str) -> None:
        self._custom_NO_PROJECT_ID = value

    @NO_PROJECT_ID.deleter
    def NO_PROJECT_ID(self) -> None:
        self.__dict__.pop("_custom_NO_PROJECT_ID", None)

sys.modules[__name__].__class__ = _ConfigModule
