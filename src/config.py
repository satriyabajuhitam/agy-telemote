import logging
import os
import re
import sys
import types
import warnings
from pathlib import Path
from typing import Optional
from dotenv import dotenv_values, load_dotenv

logger = logging.getLogger("agy-telemote")

BASE_DIR = Path(__file__).resolve().parent.parent


def _resolve_user_home() -> Path:
    raw_home = os.getenv("HOME")
    if raw_home is not None and raw_home.strip():
        try:
            p = Path(raw_home.strip())
            p.resolve()
            return p
        except (ValueError, RuntimeError) as e:
            logger.warning(
                "Invalid HOME environment variable %r: %s; falling back to Path.home()",
                raw_home,
                e,
            )
    try:
        return Path.home()
    except (ValueError, RuntimeError) as e:
        logger.warning("Could not determine user home directory: %s; falling back to /", e)
        return Path("/")


USER_HOME_DIR = _resolve_user_home()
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
    try:
        b_dir = (base_dir if base_dir is not None else BASE_DIR).resolve()
    except (ValueError, RuntimeError):
        b_dir = BASE_DIR

    try:
        h_dir = (home_dir if home_dir is not None else USER_HOME_DIR).resolve()
    except (ValueError, RuntimeError):
        h_dir = USER_HOME_DIR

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
        try:
            return Path(cli_env).expanduser().resolve()
        except (ValueError, RuntimeError) as e:
            logger.warning("Invalid CLI env file path %r: %s", cli_env, e)
            return None

    if explicit_file:
        try:
            return Path(explicit_file).expanduser().resolve()
        except (ValueError, RuntimeError) as e:
            logger.warning("Invalid explicit env file path %r: %s", explicit_file, e)
            return None

    env_var_file = os.getenv("AGY_ENV_FILE", "").strip()
    if env_var_file:
        try:
            return Path(env_var_file).expanduser().resolve()
        except (ValueError, RuntimeError) as e:
            logger.warning("Invalid AGY_ENV_FILE path %r: %s", env_var_file, e)
            return None

    # 2 & 3. AGY_AGENT resolution
    agent_name = agent.strip() if agent is not None else os.getenv("AGY_AGENT", "").strip()
    if agent_name:
        try:
            user_config_file = h_dir / ".config" / "agy-telemote" / f"{agent_name}.env"
            if user_config_file.is_file():
                return user_config_file.resolve()
        except (ValueError, RuntimeError):
            pass

        try:
            agent_env_dir = b_dir / "environments" / f"{agent_name}.env"
            if agent_env_dir.is_file():
                return agent_env_dir.resolve()
        except (ValueError, RuntimeError):
            pass

    # 4. Standalone / legacy fallback
    try:
        default_env = b_dir / ".env"
        if default_env.is_file():
            return default_env.resolve()
    except (ValueError, RuntimeError):
        pass

    return None


def _load_environment() -> Optional[Path]:
    default_env = (BASE_DIR / ".env").resolve() if (BASE_DIR / ".env").is_file() else None
    resolved_env = resolve_env_file()

    initial_environ_keys = set(os.environ.keys())

    if default_env and default_env.is_file():
        load_dotenv(default_env, override=False)

    if resolved_env and resolved_env.is_file():
        if default_env and resolved_env.resolve() == default_env:
            pass
        else:
            file_values = dotenv_values(resolved_env)
            for key, val in file_values.items():
                if key not in initial_environ_keys and val is not None:
                    os.environ[key] = val
        return resolved_env
    elif default_env:
        return default_env
    else:
        load_dotenv()
        return None


ENV_FILE = _load_environment()
env_file = ENV_FILE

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


def _expand_path_override(raw: Optional[str], fallback: Path, var_name: str = "") -> Path:
    try:
        resolved_fallback = fallback.resolve()
    except (ValueError, RuntimeError):
        resolved_fallback = fallback

    if raw is None:
        return resolved_fallback
    cleaned = raw.strip()
    if not cleaned:
        return resolved_fallback
    try:
        if cleaned == "~":
            return USER_HOME_DIR.resolve()
        if cleaned.startswith("~/"):
            return (USER_HOME_DIR / cleaned[2:]).resolve()
        return Path(cleaned).expanduser().resolve()
    except (ValueError, RuntimeError) as e:
        logger.warning(
            "Invalid path override %r for %s: %s; falling back to %s",
            raw,
            var_name or "path override",
            e,
            resolved_fallback,
        )
        return resolved_fallback


# Antigravity Settings
WORKSPACE_ROOT: Path = _expand_path_override(
    os.getenv("WORKSPACE_ROOT"),
    (USER_HOME_DIR / "agy-workspaces").resolve(),
    var_name="WORKSPACE_ROOT",
)
_default_ws_root: Path = WORKSPACE_ROOT
PROJECT_DIR: Path = _expand_path_override(
    os.getenv("PROJECT_DIR"),
    (WORKSPACE_ROOT / "default").resolve(),
    var_name="PROJECT_DIR",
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
_raw_db_path = os.getenv("DB_PATH")
if _raw_db_path is not None and _raw_db_path.strip():
    DB_PATH = _expand_path_override(_raw_db_path, GATEWAY_DIR / "state.db", var_name="DB_PATH")
else:
    DB_PATH = GATEWAY_DIR / "state.db"
UPLOADS_DIR = GATEWAY_DIR / "uploads"

# Logging
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").strip().upper()
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=getattr(logging, LOG_LEVEL, logging.INFO),
)
logger = logging.getLogger("agy-telemote")

_BOT_URL_TOKEN_RE = re.compile(r"/bot[0-9]+:[A-Za-z0-9_-]+/")


class _TokenMaskFilter(logging.Filter):
    """Mask Telegram Bot API token segments in HTTP client log messages."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str) and "/bot" in record.msg:
            record.msg = _BOT_URL_TOKEN_RE.sub("/bot***...***/", record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    k: (
                        _BOT_URL_TOKEN_RE.sub("/bot***...***/", v)
                        if isinstance(v, str)
                        else v
                    )
                    for k, v in record.args.items()
                }
            elif isinstance(record.args, tuple):
                record.args = tuple(
                    _BOT_URL_TOKEN_RE.sub("/bot***...***/", a)
                    if isinstance(a, str)
                    else a
                    for a in record.args
                )
        return True


def configure_http_client_logging() -> None:
    """Silence verbose httpx/httpcore INFO logs and guard against bot token URL leakage."""
    filter_instance = _TokenMaskFilter()
    for logger_name in ("httpx", "httpcore"):
        client_logger = logging.getLogger(logger_name)
        if not any(isinstance(f, _TokenMaskFilter) for f in client_logger.filters):
            client_logger.addFilter(filter_instance)
        if client_logger.level == logging.NOTSET or client_logger.level < logging.WARNING:
            client_logger.setLevel(logging.WARNING)


configure_http_client_logging()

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


DANGEROUS_SYSTEM_PATHS: set[Path] = {
    Path("/"),
    Path("/etc"),
    Path("/usr"),
    Path("/bin"),
    Path("/sbin"),
    Path("/lib"),
    Path("/lib64"),
    Path("/sys"),
    Path("/proc"),
    Path("/dev"),
    Path("/boot"),
    Path("/root"),
    Path("/var"),
}
if os.name == "nt":
    _sys_root = os.environ.get("SystemRoot", "C:\\Windows")
    if _sys_root:
        DANGEROUS_SYSTEM_PATHS.add(Path(_sys_root))

PROTECTED_SYSTEM_ROOTS: set[Path] = {
    Path("/etc"),
    Path("/usr"),
    Path("/bin"),
    Path("/sbin"),
    Path("/lib"),
    Path("/lib64"),
    Path("/sys"),
    Path("/proc"),
    Path("/dev"),
    Path("/boot"),
    Path("/root"),
}
if os.name == "nt":
    _sys_root = os.environ.get("SystemRoot", "C:\\Windows")
    if _sys_root:
        PROTECTED_SYSTEM_ROOTS.add(Path(_sys_root))


def is_dangerous_system_path(path: Path) -> bool:
    try:
        resolved = path.resolve()
    except (OSError, ValueError, RuntimeError):
        resolved = path
    if resolved == Path(resolved.anchor):
        return True
    if resolved in DANGEROUS_SYSTEM_PATHS or path in DANGEROUS_SYSTEM_PATHS:
        return True
    for dangerous in DANGEROUS_SYSTEM_PATHS:
        try:
            if dangerous.exists() and resolved == dangerous.resolve():
                return True
        except (OSError, ValueError, RuntimeError):
            pass
    for root in PROTECTED_SYSTEM_ROOTS:
        try:
            resolved_root = root.resolve() if root.exists() else root
            if resolved == resolved_root or resolved.is_relative_to(resolved_root):
                return True
            if path == root or path.is_relative_to(root):
                return True
        except (OSError, ValueError, RuntimeError):
            pass
    return False


def _parse_allowed_workspace_roots(raw_value: Optional[object]) -> tuple[Path, ...]:
    if not raw_value:
        return ()
    if not isinstance(raw_value, str):
        logger.warning(
            "Invalid ALLOWED_WORKSPACE_ROOTS value %r; defaulting to empty tuple ()",
            raw_value,
        )
        return ()
    roots: list[Path] = []
    seen: set[Path] = set()
    for item in raw_value.split(","):
        cleaned = item.strip()
        if not cleaned:
            continue
        if "\x00" in cleaned:
            logger.warning(
                "Ignoring malformed entry in ALLOWED_WORKSPACE_ROOTS (contains null byte): %r",
                cleaned,
            )
            continue
        try:
            if cleaned == "~":
                candidate = USER_HOME_DIR
            elif cleaned.startswith("~/"):
                candidate = USER_HOME_DIR / cleaned[2:]
            elif cleaned.startswith("~"):
                candidate = Path(cleaned).expanduser()
                if str(candidate).startswith("~"):
                    logger.warning(
                        "Ignoring unresolvable user home entry %r in ALLOWED_WORKSPACE_ROOTS",
                        cleaned,
                    )
                    continue
            else:
                candidate = Path(cleaned)
        except (ValueError, RuntimeError, KeyError, OSError) as e:
            logger.warning(
                "Ignoring malformed or unresolvable entry %r in ALLOWED_WORKSPACE_ROOTS: %s",
                cleaned,
                e,
            )
            continue

        try:
            resolved = candidate.resolve()
        except (ValueError, RuntimeError, OSError) as e:
            logger.warning(
                "Ignoring unresolvable entry %r in ALLOWED_WORKSPACE_ROOTS: %s",
                cleaned,
                e,
            )
            continue

        if is_dangerous_system_path(candidate) or is_dangerous_system_path(resolved):
            logger.warning(
                "Ignoring dangerous or protected system root %r in ALLOWED_WORKSPACE_ROOTS",
                cleaned,
            )
            continue

        if resolved not in seen:
            seen.add(resolved)
            roots.append(resolved)
    return tuple(roots)


ALLOWED_WORKSPACE_ROOTS: tuple[Path, ...] = _parse_allowed_workspace_roots(
    os.getenv("ALLOWED_WORKSPACE_ROOTS")
)


def parse_optional_dir_env(
    raw_value: Optional[object],
    var_name: str = "",
) -> Optional[Path]:
    """Parse an optional directory environment variable with safe tilde and system-root guards."""
    label = var_name or "optional directory"
    if raw_value is None:
        return None
    if not isinstance(raw_value, str):
        logger.warning("Invalid %s value %r (expected string); ignoring", label, raw_value)
        return None
    cleaned = raw_value.strip()
    if not cleaned:
        return None
    if "\x00" in cleaned:
        logger.warning("Ignoring malformed %s (contains null byte): %r", label, cleaned)
        return None

    try:
        if cleaned == "~":
            candidate = USER_HOME_DIR
        elif cleaned.startswith("~/"):
            candidate = USER_HOME_DIR / cleaned[2:]
        elif cleaned.startswith("~"):
            # Reject foreign or unresolvable user tildes (~otheruser/...) fail-closed.
            logger.warning("Ignoring foreign or unresolvable tilde entry %r in %s", cleaned, label)
            return None
        else:
            candidate = Path(cleaned)
        resolved = candidate.resolve()
    except (ValueError, RuntimeError, OSError) as exc:
        logger.warning("Ignoring unresolvable entry %r in %s: %s", cleaned, label, exc)
        return None

    if is_dangerous_system_path(candidate) or is_dangerous_system_path(resolved):
        logger.warning("Ignoring dangerous or protected system root %r in %s", cleaned, label)
        return None

    return resolved


EXCHANGE_DIR: Optional[Path] = parse_optional_dir_env(
    os.getenv("EXCHANGE_DIR"),
    var_name="EXCHANGE_DIR",
)
ASSISTANT_HUB_ROOT: Optional[Path] = parse_optional_dir_env(
    os.getenv("ASSISTANT_HUB_ROOT"),
    var_name="ASSISTANT_HUB_ROOT",
)


class _ConfigModule(types.ModuleType):
    @property
    def DEFAULT_WORKSPACE_ROOT(self) -> Path:
        warnings.warn(
            "DEFAULT_WORKSPACE_ROOT is deprecated and will be removed in Phase 3",
            DeprecationWarning,
            stacklevel=2,
        )
        val = self.__dict__.get("_custom_DEFAULT_WORKSPACE_ROOT")
        if isinstance(val, Path):
            return val
        return PROJECT_DIR.parent if PROJECT_DIR.parent.name else WORKSPACE_ROOT

    @DEFAULT_WORKSPACE_ROOT.setter
    def DEFAULT_WORKSPACE_ROOT(self, value: Path) -> None:
        self._custom_DEFAULT_WORKSPACE_ROOT = value

    @DEFAULT_WORKSPACE_ROOT.deleter
    def DEFAULT_WORKSPACE_ROOT(self) -> None:
        self.__dict__.pop("_custom_DEFAULT_WORKSPACE_ROOT", None)

    @property
    def NO_PROJECT_ID(self) -> str:
        warnings.warn(
            "NO_PROJECT_ID is deprecated and will be removed in Phase 2",
            DeprecationWarning,
            stacklevel=2,
        )
        val = self.__dict__.get("_custom_NO_PROJECT_ID")
        if isinstance(val, str):
            return val
        return "outside-of-project"

    @NO_PROJECT_ID.setter
    def NO_PROJECT_ID(self, value: str) -> None:
        self._custom_NO_PROJECT_ID = value

    @NO_PROJECT_ID.deleter
    def NO_PROJECT_ID(self) -> None:
        self.__dict__.pop("_custom_NO_PROJECT_ID", None)


sys.modules[__name__].__class__ = _ConfigModule
