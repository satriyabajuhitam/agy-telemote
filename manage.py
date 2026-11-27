#!/usr/bin/env python3
import argparse
import asyncio
import errno
from collections.abc import Sequence
from dataclasses import dataclass
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Protocol, TypeGuard


def _ensure_venv_python() -> None:
    """Re-execute manage.py inside repo .venv when invoked with a Python missing deps."""
    try:
        import dotenv  # noqa: F401
        import httpx  # noqa: F401
        return
    except ModuleNotFoundError as exc:
        repo_dir = Path(__file__).resolve().parent
        venv_python = (
            repo_dir
            / ".venv"
            / ("Scripts" if os.name == "nt" else "bin")
            / ("python.exe" if os.name == "nt" else "python")
        )
        if os.environ.get("AGY_MANAGE_REEXEC") != "1" and venv_python.is_file():
            env = os.environ.copy()
            env["AGY_MANAGE_REEXEC"] = "1"
            os.execve(
                str(venv_python),
                [str(venv_python), str(Path(__file__).resolve()), *sys.argv[1:]],
                env,
            )
        print(
            f"Error: Missing Python dependency '{exc.name}' in {sys.executable}. "
            f"Run './install.sh' first or invoke '{venv_python} manage.py ...'.",
            file=sys.stderr,
        )
        sys.exit(1)


_ensure_venv_python()

# Ensure src is importable
sys.path.insert(0, str(Path(__file__).resolve().parent))
from src.assistant_audit import (  # noqa: E402
    ENV_GITIGNORE_PATTERNS,
    GATEWAY_GITIGNORE_PATTERNS,
    audit_assistant_workspace,
    format_audit_report,
    is_lightweight_native_assistant,
    parse_gitignore_tokens,
)
from src.db import apply_migrations, ensure_gateway_directory  # noqa: E402
from src.config import BASE_DIR, USER_HOME_DIR  # noqa: E402
from src import config  # noqa: E402
from src.workspace import (  # noqa: E402
    RESERVED_HUB_DIRECTORIES,
    is_assistant_hub,
    is_reserved_hub_directory,
)
import dotenv  # noqa: E402
import httpx  # noqa: E402

__all__ = [
    "TokenValidationResult",
    "validate_token",
    "validate_allowed_users",
    "verify_agy_binary",
    "is_systemd_available",
    "ensure_systemd_template",
    "get_default_env_dir",
    "find_agent_config",
    "DEFAULT_SYSTEMD_TEMPLATE",
    "DANGEROUS_SYSTEM_PATHS",
    "PROTECTED_SYSTEM_ROOTS",
    "is_dangerous_system_path",
    "validate_slug",
    "mask_token",
    "write_secure_env_file",
    "ensure_project_gitignore",
    "get_default_project_dir",
    "cmd_new",
    "cmd_attach",
    "cmd_doctor",
    "cmd_run",
    "cmd_list",
    "cmd_lifecycle",
    "cmd_update",
    "cmd_teardown",
    "verify_no_runner_processes",
    "build_parser",
    "main",
]

SLUG_REGEX = re.compile(r"^[a-zA-Z0-9_-]+$")
TOKEN_PATTERN = re.compile(r"^[0-9]+:[A-Za-z0-9_-]+\Z")
ALLOWED_USER_TOKEN_REGEX = re.compile(r"^-?[1-9][0-9]*\Z")

DANGEROUS_SYSTEM_PATHS = {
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
    sys_root = os.environ.get("SystemRoot", "C:\\Windows")
    DANGEROUS_SYSTEM_PATHS.add(Path(sys_root))

PROTECTED_SYSTEM_ROOTS = {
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
    sys_root = os.environ.get("SystemRoot", "C:\\Windows")
    PROTECTED_SYSTEM_ROOTS.add(Path(sys_root))


def is_dangerous_system_path(path: Path) -> bool:
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path
    if resolved == Path(resolved.anchor):
        return True
    if resolved in DANGEROUS_SYSTEM_PATHS or path in DANGEROUS_SYSTEM_PATHS:
        return True
    for dangerous in DANGEROUS_SYSTEM_PATHS:
        try:
            if dangerous.exists() and resolved == dangerous.resolve():
                return True
        except OSError:
            pass
    for root in PROTECTED_SYSTEM_ROOTS:
        try:
            resolved_root = root.resolve() if root.exists() else root
            if resolved == resolved_root or resolved.is_relative_to(resolved_root):
                return True
            if path == root or path.is_relative_to(root):
                return True
        except OSError:
            pass
    return False


@dataclass(frozen=True)
class TokenValidationResult:
    is_valid: bool
    bot_username: str | None = None
    warning: str | None = None
    error: str | None = None
    is_verified_online: bool = False


def validate_token(
    token: str,
    client: httpx.Client | None = None,
    timeout: float = 5.0,
    allow_offline: bool = True,
) -> TokenValidationResult:
    r"""Validate Telegram Bot token format and verify against Telegram getMe API.

    Format Check: Must match ^[0-9]+:[A-Za-z0-9_-]+\Z. Rejects whitespace and malformed strings.
    Online Check: Queries https://api.telegram.org/bot<token>/getMe.
    - HTTP 200: Returns TokenValidationResult(True, bot_username=username, is_verified_online=True)
    - HTTP 401/404: Returns TokenValidationResult(False, error="Telegram rejected token: Unauthorized")
    - Network Timeout/Error:
      - If allow_offline is True: Returns TokenValidationResult(True, warning="Network unreachable. Accepted offline.", is_verified_online=False)
      - If allow_offline is False: Returns TokenValidationResult(False, error="Network error during token verification.")
    """
    if not token or not isinstance(token, str) or not TOKEN_PATTERN.match(token):
        return TokenValidationResult(
            is_valid=False,
            error="Invalid token format. Expected '<bot_id>:<token_secret>'.",
        )

    url = f"https://api.telegram.org/bot{token}/getMe"
    try:
        if client is not None:
            res = client.get(url, timeout=timeout)
        else:
            with httpx.Client(timeout=timeout) as http_client:
                res = http_client.get(url)

        if res.status_code == 200:
            try:
                data = res.json()
            except Exception:
                data = None

            if isinstance(data, dict):
                if data.get("ok") is True:
                    result_obj = data.get("result")
                    bot_username = (
                        result_obj.get("username")
                        if isinstance(result_obj, dict)
                        else None
                    )
                    return TokenValidationResult(
                        is_valid=True,
                        bot_username=bot_username,
                        is_verified_online=True,
                    )
                else:
                    desc = data.get("description", "Unauthorized")
                    if token in desc:
                        desc = desc.replace(token, "[REDACTED]")
                    return TokenValidationResult(
                        is_valid=False,
                        error=f"Telegram rejected token: {desc}",
                    )

            # Non-JSON response (e.g. captive portal or proxy) with HTTP 200
            if allow_offline:
                return TokenValidationResult(
                    is_valid=True,
                    warning="Network unreachable. Accepted offline.",
                    is_verified_online=False,
                )
            return TokenValidationResult(
                is_valid=False,
                error="Invalid response from Telegram API.",
            )

        if res.status_code in (502, 503, 504):
            if allow_offline:
                return TokenValidationResult(
                    is_valid=True,
                    warning="Network unreachable. Accepted offline.",
                    is_verified_online=False,
                )
            return TokenValidationResult(
                is_valid=False,
                error=f"Telegram server error: HTTP {res.status_code}",
            )

        try:
            data = res.json()
        except Exception:
            data = {}

        if res.status_code == 401:
            desc = "Unauthorized"
        elif res.status_code == 404:
            desc = "Not Found"
        elif getattr(res, "reason_phrase", None):
            desc = res.reason_phrase
        else:
            desc = f"HTTP {res.status_code}"

        if isinstance(data, dict) and data.get("description"):
            desc = data["description"]

        if token in desc:
            desc = desc.replace(token, "[REDACTED]")

        return TokenValidationResult(
            is_valid=False,
            error=f"Telegram rejected token: {desc}",
        )
    except Exception:
        if allow_offline:
            return TokenValidationResult(
                is_valid=True,
                warning="Network unreachable. Accepted offline.",
                is_verified_online=False,
            )
        return TokenValidationResult(
            is_valid=False,
            error="Network error during token verification.",
        )


def validate_allowed_users(raw_input: str) -> tuple[bool, list[int], str]:
    r"""Validate comma-separated Telegram User or Supergroup Chat IDs.

    - Rejects empty input sets with explicit error:
      'Error: Allowed users cannot be empty. Specify at least one numeric Telegram ID.'
    - Strips whitespace from tokens and filters trailing commas.
    - Matches tokens against ^-?[1-9][0-9]*\Z (accepting positive user IDs and negative Supergroup IDs).
    - Rejects non-numeric tokens (e.g. '@username') with helpful error:
      "Error: '{token}' is not a valid numeric Telegram ID. Use @userinfobot to obtain your numeric ID."
    - Deduplicates IDs while preserving order.
    Returns (True, parsed_ids, "") or (False, [], error_message).
    """
    if not raw_input or not isinstance(raw_input, str):
        return (
            False,
            [],
            "Error: Allowed users cannot be empty. Specify at least one numeric Telegram ID.",
        )

    raw_tokens = [part.strip() for part in raw_input.split(",") if part.strip()]
    if not raw_tokens:
        return (
            False,
            [],
            "Error: Allowed users cannot be empty. Specify at least one numeric Telegram ID.",
        )

    parsed_ids: list[int] = []
    seen: set[int] = set()

    for token in raw_tokens:
        if not ALLOWED_USER_TOKEN_REGEX.match(token):
            return (
                False,
                [],
                f"Error: '{token}' is not a valid numeric Telegram ID. Use @userinfobot to obtain your numeric ID.",
            )
        user_id = int(token)
        if user_id not in seen:
            seen.add(user_id)
            parsed_ids.append(user_id)

    return True, parsed_ids, ""


def verify_agy_binary(agy_bin_path: str | Path | None = None) -> tuple[bool, str]:
    """Check if Google Antigravity CLI binary exists and is executable.

    Checks specified path, then config.AGY_BIN, then system PATH via shutil.which('agy').
    """
    if agy_bin_path is not None and str(agy_bin_path).strip():
        raw_str = str(agy_bin_path).strip()
        # If it contains path separators, evaluate strictly as file path
        if os.path.sep in raw_str or (os.path.altsep and os.path.altsep in raw_str):
            p = Path(raw_str).expanduser().resolve()
            if p.is_file() and os.access(p, os.X_OK):
                return True, str(p)
            return (
                False,
                f"Google Antigravity CLI binary 'agy' not found or not executable at '{agy_bin_path}'.",
            )

        # Simple command name (e.g. "agy")
        # Check current working directory first
        local_p = Path(raw_str).expanduser().resolve()
        if local_p.is_file() and os.access(local_p, os.X_OK):
            return True, str(local_p)

        # Check system PATH
        which_path = shutil.which(raw_str)
        if which_path:
            p = Path(which_path).resolve()
            if p.is_file() and os.access(p, os.X_OK):
                return True, str(p)

        return (
            False,
            f"Google Antigravity CLI binary 'agy' not found or not executable at '{agy_bin_path}'.",
        )

    # Fallback to config.AGY_BIN
    if getattr(config, "AGY_BIN", None):
        p = Path(config.AGY_BIN).expanduser().resolve()
        if p.is_file() and os.access(p, os.X_OK):
            return True, str(p)

    # Fallback to system PATH
    which_path = shutil.which("agy")
    if which_path:
        p = Path(which_path).resolve()
        if p.is_file() and os.access(p, os.X_OK):
            return True, str(p)

    return (
        False,
        "Google Antigravity CLI binary 'agy' not found or not executable. Ensure Google Antigravity CLI is installed and in PATH.",
    )


def is_systemd_available() -> bool:
    """Check if systemctl binary exists and user bus is functional."""
    if not shutil.which("systemctl"):
        return False
    try:
        res = subprocess.run(
            ["systemctl", "--user", "status"],
            capture_output=True,
            timeout=5.0,
        )
        return res.returncode == 0
    except Exception:
        return False


DEFAULT_SYSTEMD_TEMPLATE = """[Unit]
Description=Antigravity Telemote Gateway - Agent: %I
After=network.target

[Service]
Type=simple
WorkingDirectory=@REPO_DIR@
Environment=AGY_AGENT=%I
EnvironmentFile=-@REPO_DIR@/environments/%I.env
EnvironmentFile=-%h/.config/agy-telemote/%I.env
ExecStart=@PYTHON_BIN@ -m src.bot
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
"""


def ensure_systemd_template(
    repo_dir: Path,
    dest_dir: Path | None = None,
    reload_daemon: bool = True,
) -> Path | None:
    """Ensure agy-telemote@.service is installed with dynamic paths.

    Reads systemd/agy-telemote@.service template (or built-in fallback), substitutes
    '@REPO_DIR@' with str(repo_dir.resolve()) and '@PYTHON_BIN@' with sys.executable.
    Writes to dest_dir (defaults to USER_HOME_DIR / '.config/systemd/user/agy-telemote@.service').
    If systemd is functional and reload_daemon is True, runs 'systemctl --user daemon-reload'.
    Safely returns None when systemd is unavailable.
    """
    if dest_dir is None and not is_systemd_available():
        return None

    try:
        repo_path = Path(repo_dir).resolve()
        template_file = repo_path / "systemd" / "agy-telemote@.service"
        if template_file.is_file():
            content = template_file.read_text(encoding="utf-8")
        else:
            content = DEFAULT_SYSTEMD_TEMPLATE

        repo_path_str = str(repo_path)
        python_bin_str = sys.executable

        # Perform dynamic substitutions
        content = content.replace("@REPO_DIR@", repo_path_str)
        content = content.replace("@PYTHON_BIN@", python_bin_str)
        # Legacy placeholder fallback substitutions
        content = content.replace("%h/agy-telemote/.venv/bin/python", python_bin_str)
        content = content.replace("%h/agy-telemote", repo_path_str)

        if dest_dir is None:
            target_path = USER_HOME_DIR / ".config" / "systemd" / "user" / "agy-telemote@.service"
        else:
            d = Path(dest_dir)
            if d.is_dir() or d.suffix != ".service":
                target_path = d / "agy-telemote@.service"
            else:
                target_path = d

        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_text(content, encoding="utf-8")

        if reload_daemon and is_systemd_available():
            try:
                subprocess.run(
                    ["systemctl", "--user", "daemon-reload"],
                    capture_output=True,
                    check=True,
                )
            except Exception:
                pass

        return target_path
    except Exception:
        return None


def get_default_env_dir() -> Path:
    """Determine writable configuration directory.

    If running within a repository clone or pyproject.toml root, returns BASE_DIR / 'environments'.
    Otherwise (e.g. installed package outside a git repo or pyproject.toml root),
    falls back to USER_HOME_DIR / '.config' / 'agy-telemote'.
    """
    if (
        (BASE_DIR / ".git").exists()
        or (BASE_DIR / "pyproject.toml").is_file()
        or (BASE_DIR / "environments").is_dir()
    ):
        return BASE_DIR / "environments"
    return USER_HOME_DIR / ".config" / "agy-telemote"


def _get_bool_arg(args: object, name: str, default: bool = False) -> bool:
    val = getattr(args, name, default)
    if isinstance(val, bool):
        return val
    if type(val).__module__.startswith("unittest.mock"):
        return default
    return bool(val)


def _get_optional_bool_arg(
    args: object,
    name: str,
    default: bool | None = None,
) -> bool | None:
    val = getattr(args, name, default)
    if val is None or isinstance(val, bool):
        return val
    if type(val).__module__.startswith("unittest.mock"):
        return default
    return bool(val)


def _resolve_user_home() -> Path:
    candidate = globals().get("USER_HOME_DIR")
    if isinstance(candidate, Path):
        return candidate
    if isinstance(candidate, str):
        return Path(candidate)
    cfg_home = getattr(config, "USER_HOME_DIR", USER_HOME_DIR)
    return cfg_home if isinstance(cfg_home, Path) else Path(str(cfg_home))


def _expand_manage_path(raw: str | Path | None) -> Path:
    home = _resolve_user_home()
    if raw is None:
        return home.resolve()
    cleaned = str(raw).strip()
    if not cleaned:
        return home.resolve()
    if cleaned == "~":
        return home.resolve()
    if cleaned.startswith("~/") or cleaned.startswith("~\\"):
        return (home / cleaned[2:]).resolve()
    return Path(cleaned).expanduser().resolve()


def _expand_unres_manage_path(raw: str | Path | None) -> Path:
    home = _resolve_user_home()
    if raw is None:
        return home
    cleaned = str(raw).strip()
    if not cleaned or cleaned == "~":
        return home
    if cleaned.startswith("~/") or cleaned.startswith("~\\"):
        return home / cleaned[2:]
    return Path(cleaned).expanduser()


def get_default_project_dir() -> Path:
    ws_env = os.getenv("WORKSPACE_ROOT")
    if ws_env and ws_env.strip():
        ws_root = _expand_manage_path(ws_env)
        return (ws_root / "default").resolve()
    home = globals().get("USER_HOME_DIR", getattr(config, "USER_HOME_DIR", USER_HOME_DIR))
    return (home / "agy-workspaces" / "default").resolve()



def _is_template_env_file(path: Path) -> bool:
    """Return True if path points to the checked-in environments/example.env template."""
    if path.name != "example.env":
        return False
    repo_example = BASE_DIR / "environments" / "example.env"
    try:
        return path.resolve() == repo_example.resolve()
    except OSError:
        return path.parent == repo_example.parent


def find_agent_config(slug: str) -> Path | None:
    """Resolve an agent configuration file path by precedence.

    Order:
    1. USER_HOME_DIR / ".config" / "agy-telemote" / f"{slug}.env"
    2. BASE_DIR / "environments" / f"{slug}.env"
    """
    candidates = [
        USER_HOME_DIR / ".config" / "agy-telemote" / f"{slug}.env",
        BASE_DIR / "environments" / f"{slug}.env",
    ]
    for candidate in candidates:
        if candidate.is_file() and not _is_template_env_file(candidate):
            return candidate
    return None


def mask_token(token: str) -> str:
    if not token:
        return "None"
    return "***...***"


def run_systemctl(action: str, slug: str, check: bool = True) -> subprocess.CompletedProcess:
    unit = f"agy-telemote@{slug}"
    cmd = ["systemctl", "--user", action, unit]
    return subprocess.run(cmd, capture_output=True, text=True, check=check)


def get_service_status(slug: str) -> str:
    if not is_systemd_available():
        return "inactive"
    try:
        res = run_systemctl("is-active", slug, check=False)
        return "active" if res.returncode == 0 else "inactive"
    except Exception:
        return "inactive"


def validate_slug(slug: object) -> TypeGuard[str]:
    if not slug or not isinstance(slug, str):
        return False
    return bool(SLUG_REGEX.match(slug))


def write_secure_env_file(target_file: Path, content: str) -> None:
    """Write configuration content to target file atomically with mode 0600."""
    target_file = Path(target_file)
    target_file.parent.mkdir(parents=True, exist_ok=True)
    temp_file = target_file.with_name(f".{target_file.name}.{os.getpid()}.{time.time_ns()}.tmp")

    fd: int | None = None
    committed = False
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        fd = os.open(temp_file, flags, 0o600)

        payload = content.encode("utf-8")
        total_written = 0
        while total_written < len(payload):
            written = os.write(fd, payload[total_written:])
            total_written += written

        os.fsync(fd)

        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        elif hasattr(os, "chmod"):
            os.chmod(temp_file, 0o600)

        os.close(fd)
        fd = None

        os.replace(temp_file, target_file)
        committed = True
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if not committed:
            try:
                temp_file.unlink(missing_ok=True)
            except OSError:
                pass


def _run_assistant_audit_or_exit(target_path: Path, *, strict: bool) -> None:
    """Run Lightweight Native assistant compatibility audit and exit 1 under strict failures."""
    audit_report = audit_assistant_workspace(target_path)
    if audit_report.has_failures or audit_report.has_warnings:
        print(format_audit_report(audit_report, strict=strict))
    if strict and audit_report.has_failures:
        sys.exit(1)


def _warn_legacy_assistant_local_env(project_path: Path) -> None:
    """Warn when an assistant workspace still contains a legacy local .env file."""
    local_env_file = project_path / ".env"
    if local_env_file.is_file() or local_env_file.is_symlink():
        print(
            f"[WARN] Legacy local secret file detected at '{local_env_file}'. "
            "Assistant workspaces store secrets exclusively in host configuration; "
            f"please remove '{local_env_file}' manually."
        )


def _resolve_lock_single_project_line(
    lock_single_project_arg: bool | None,
    *,
    is_assistant: bool,
) -> str:
    """Return the LOCK_SINGLE_PROJECT env line when explicitly requested or defaulted for assistants."""
    if lock_single_project_arg is not None:
        lock_value: bool | None = lock_single_project_arg
    elif is_assistant:
        lock_value = True
    else:
        lock_value = None
    if lock_value is None:
        return ""
    return f"LOCK_SINGLE_PROJECT={'true' if lock_value else 'false'}\n"


def cmd_new(args: argparse.Namespace) -> int:
    is_interactive = hasattr(sys.stdin, "isatty") and sys.stdin.isatty()

    slug = getattr(args, "slug", None)
    if not slug:
        if not is_interactive:
            print("Error: Missing required argument 'slug'.")
            sys.exit(1)
        try:
            slug = input("Agent slug [default]: ").strip() or "default"
        except (EOFError, KeyboardInterrupt):
            print("\nAborted.")
            sys.exit(1)

    if not validate_slug(slug):
        print(f"Error: Invalid slug '{slug}'. Must match ^[a-zA-Z0-9_-]+$")
        sys.exit(1)

    if get_service_status(slug) == "active":
        print(f"Error: Cannot overwrite active agent '{slug}'. Stop the service first.")
        sys.exit(1)

    env_dir = get_default_env_dir()
    target_env_file = env_dir / f"{slug}.env"
    existing_config = find_agent_config(slug)
    if not existing_config and target_env_file.is_file():
        existing_config = target_env_file

    overwrite = bool(getattr(args, "overwrite", False))
    if existing_config and not overwrite:
        print(f"Error: Agent configuration for '{slug}' already exists. Use --overwrite to replace.")
        sys.exit(1)

    if existing_config and overwrite:
        target_env_file = existing_config
        env_dir = target_env_file.parent

    token = getattr(args, "token", None)
    if isinstance(token, str):
        token = token.strip() or None

    raw_project_dir = getattr(args, "project_dir", None)
    is_explicit_empty_project_dir = (
        isinstance(raw_project_dir, str) and not raw_project_dir.strip()
    )
    if isinstance(raw_project_dir, str) and raw_project_dir.strip():
        project_dir = raw_project_dir.strip()
    else:
        project_dir = None

    allowed_users = getattr(args, "allowed_users", None)
    if isinstance(allowed_users, str):
        allowed_users = allowed_users.strip() or None

    model = getattr(args, "model", None)
    if isinstance(model, str):
        model = model.strip().lower() or None
    else:
        model = None

    if model and model not in config.ALLOWED_MODELS:
        print(f"Error: Invalid model '{model}'. Allowed models: {', '.join(sorted(config.ALLOWED_MODELS))}")
        sys.exit(1)

    parsed_ids: list[int] = []
    create_project_dir = _get_bool_arg(args, "create_project_dir", False)

    if not is_interactive:
        if not token:
            print("Error: Missing required argument '--token'.")
            sys.exit(1)
        if is_explicit_empty_project_dir:
            print("Error: Target Project directory cannot be empty or whitespace. Missing required argument '--project-dir'.")
            sys.exit(1)
        if not project_dir:
            if create_project_dir:
                project_dir = str(get_default_project_dir())
            else:
                print("Error: Missing required argument '--project-dir'.")
                sys.exit(1)
        if not allowed_users:
            print("Error: Missing required argument '--allowed-users'.")
            sys.exit(1)
        if not model:
            model = "flash"

        token_res = validate_token(token)
        if not token_res.is_valid:
            print(f"Error: {token_res.error}")
            sys.exit(1)
        if token_res.warning:
            print(f"Warning: {token_res.warning}")
        if token_res.bot_username:
            print(f"Validated bot token for @{token_res.bot_username}")

        ok, parsed_ids, err = validate_allowed_users(allowed_users)
        if not ok:
            print(err)
            sys.exit(1)
    else:
        if is_explicit_empty_project_dir:
            print("Error: Target Project directory cannot be empty or whitespace. Missing required argument '--project-dir'.")
            sys.exit(1)
        try:
            if not token:
                token = input("Telegram Bot Token: ").strip()

            token_res = validate_token(token)
            if not token_res.is_valid:
                print(f"Error: {token_res.error}")
                sys.exit(1)
            if token_res.warning:
                print(f"Warning: {token_res.warning}")
            if token_res.bot_username:
                print(f"Validated bot token for @{token_res.bot_username}")

            if not allowed_users:
                allowed_users = input("Allowed Users (comma separated IDs): ").strip()

            ok, parsed_ids, err = validate_allowed_users(allowed_users)
            if not ok:
                print(err)
                sys.exit(1)

            if not project_dir:
                default_proj = get_default_project_dir()
                home = getattr(config, "USER_HOME_DIR", USER_HOME_DIR)
                home = globals().get("USER_HOME_DIR", home)
                try:
                    rel_to_home = default_proj.relative_to(home.resolve())
                    display_default = f"~/{rel_to_home}"
                except Exception:
                    display_default = str(default_proj)

                proj_input = input(f"Target Project Directory [{display_default}]: ").strip()
                project_dir = proj_input if proj_input else str(default_proj)

            if not model:
                model_input = input("Default Model (flash/pro/flash_lite) [flash]: ").strip().lower()
                model = model_input or "flash"
            if model not in config.ALLOWED_MODELS:
                print(f"Error: Invalid model '{model}'. Allowed models: {', '.join(sorted(config.ALLOWED_MODELS))}")
                sys.exit(1)
        except (EOFError, KeyboardInterrupt):
            print("\nAborted.")
            sys.exit(1)

    agy_ok, agy_msg = verify_agy_binary()
    if not agy_ok:
        print(f"Warning: {agy_msg}")

    proj_path = _expand_manage_path(project_dir)
    unres_proj_path = _expand_unres_manage_path(project_dir)
    raw_proj = Path(project_dir).expanduser() if project_dir else proj_path
    if is_dangerous_system_path(raw_proj) or is_dangerous_system_path(proj_path):
        print(f"Error: Target Project directory '{proj_path}' is a protected system directory.")
        sys.exit(1)

    if is_reserved_hub_directory(proj_path) or is_reserved_hub_directory(unres_proj_path):
        print(
            f"Error: Target Project directory '{proj_path}' is a Reserved Hub Directory "
            "inside an Assistant Hub and cannot be provisioned."
        )
        sys.exit(1)

    create_project_dir = _get_bool_arg(args, "create_project_dir", False)
    if not proj_path.exists():
        cur = proj_path.parent
        while not cur.exists() and cur != cur.parent:
            cur = cur.parent
        if cur.exists() and not os.access(cur, os.W_OK):
            print(f"Error: Target Project directory parent '{cur}' is not writable (Permission denied).")
            sys.exit(1)

        if create_project_dir:
            try:
                proj_path.mkdir(parents=True, exist_ok=True)
            except Exception as e:
                print(f"Error: Failed to create project directory '{proj_path}': {e}")
                sys.exit(1)
        elif not is_interactive:
            print(f"Error: Target Project directory '{proj_path}' does not exist. Use --create-project-dir to create it.")
            sys.exit(1)
        else:
            try:
                prompt_ans = input("Target Project directory does not exist. Create it? [Y/n]: ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                print(f"\nError: Target Project directory '{proj_path}' does not exist.")
                sys.exit(1)
            if prompt_ans in ("", "y", "yes"):
                try:
                    proj_path.mkdir(parents=True, exist_ok=True)
                except Exception as e:
                    print(f"Error: Failed to create project directory '{proj_path}': {e}")
                    sys.exit(1)
            else:
                print(f"Error: Target Project directory '{proj_path}' does not exist.")
                sys.exit(1)

    if not proj_path.is_dir():
        print(f"Error: Target Project directory '{proj_path}' is not a directory.")
        sys.exit(1)

    if not os.access(proj_path, os.W_OK):
        print(f"Error: Target Project directory '{proj_path}' is not writable.")
        sys.exit(1)

    assistant_flag = _get_bool_arg(args, "assistant", False)
    strict_flag = _get_bool_arg(args, "strict", False)
    lock_single_project_arg = _get_optional_bool_arg(args, "lock_single_project", None)
    is_assistant = assistant_flag or is_lightweight_native_assistant(proj_path)

    if is_assistant:
        _run_assistant_audit_or_exit(proj_path, strict=strict_flag)
        _warn_legacy_assistant_local_env(proj_path)

    try:
        ensure_gateway_directory(proj_path)
        print(f"Initialized gateway directory at {proj_path / '.gateway'}")
    except Exception as e:
        print(f"Error: Failed to initialize gateway directory at '{proj_path}': {e}")
        sys.exit(1)

    lock_line = _resolve_lock_single_project_line(
        lock_single_project_arg,
        is_assistant=is_assistant,
    )
    env_content = (
        f"TELEGRAM_BOT_TOKEN={token}\n"
        f"PROJECT_DIR={proj_path}\n"
        f"TELEGRAM_ALLOWED_USERS={','.join(str(u) for u in parsed_ids)}\n"
        f"DEFAULT_MODEL={model}\n"
        f"{lock_line}"
        "ENABLE_VOICE=false\n"
        "LOG_LEVEL=INFO\n"
    )
    _write_host_env_or_exit(target_env_file, env_content)

    print(f"Created config at {target_env_file}")

    ensure_systemd_template(BASE_DIR)
    if is_systemd_available():
        try:
            run_systemctl("enable", slug, check=True)
            run_systemctl("start", slug, check=True)
            print(f"Enabled and started systemd unit agy-telemote@{slug}")
        except FileNotFoundError:
            print("Warning: systemctl not found, skipping service registration.")
        except (subprocess.SubprocessError, OSError) as e:
            msg = getattr(e, "stderr", None) or str(e)
            print(f"Warning: Failed to enable/start systemd unit: {msg}")
    else:
        print("Warning: systemd is not available; skipping service registration. Run with './manage.py run <slug>' for foreground execution.")

    return 0


def _init_gateway_assets(project_dir: Path) -> None:
    gateway_dir = project_dir / ".gateway"
    gateway_dir.mkdir(parents=True, exist_ok=True)
    uploads_dir = gateway_dir / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)

    if os.name != "nt":
        for secure_dir in (gateway_dir, uploads_dir):
            if secure_dir.is_symlink():
                continue
            try:
                os.chmod(secure_dir, 0o700)
            except OSError:
                pass

    required_patterns = ["*.db", "*.db-wal", "*.db-shm", "uploads/"]
    gateway_gitignore = gateway_dir / ".gitignore"
    if not gateway_gitignore.exists():
        gateway_gitignore.write_text("\n".join(required_patterns) + "\n", encoding="utf-8")
    else:
        content = gateway_gitignore.read_text(encoding="utf-8")
        lines = [line.strip() for line in content.splitlines()]
        added = False
        for pattern in required_patterns:
            if pattern not in lines and (pattern != "uploads/" or "uploads" not in lines):
                lines.append(pattern)
                added = True
        if added:
            gateway_gitignore.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _is_gitignore_entry_covered(entry: str, tokens: set[str]) -> bool:
    if entry in GATEWAY_GITIGNORE_PATTERNS:
        return any(tok in GATEWAY_GITIGNORE_PATTERNS for tok in tokens)
    if entry in ENV_GITIGNORE_PATTERNS:
        return any(tok in ENV_GITIGNORE_PATTERNS for tok in tokens)
    stripped = entry.rstrip("/")
    return entry in tokens or stripped in tokens or f"{stripped}/" in tokens


def ensure_project_gitignore(
    target_project: Path,
    entries: tuple[str, ...] = (".gateway/", ".env"),
) -> None:
    """Idempotently ensure target_project/.gitignore covers required entries without crashing on PermissionError."""
    gitignore_path = Path(target_project) / ".gitignore"
    existing_content = ""
    if gitignore_path.exists() or gitignore_path.is_symlink():
        try:
            existing_content = gitignore_path.read_text(encoding="utf-8")
        except (PermissionError, OSError, UnicodeDecodeError) as exc:
            print(
                f"[WARN] Unable to read '{gitignore_path}': {exc}. "
                f"Ensure {', '.join(entries)} are ignored manually."
            )
            return

    tokens = parse_gitignore_tokens(existing_content)
    missing: list[str] = []
    for entry in entries:
        if entry not in missing and not _is_gitignore_entry_covered(entry, tokens):
            missing.append(entry)

    if not missing:
        return

    if existing_content:
        prefix = existing_content if existing_content.endswith("\n") else f"{existing_content}\n"
        new_content = prefix + "\n".join(missing) + "\n"
    else:
        new_content = "\n".join(missing) + "\n"

    temp_file = gitignore_path.with_name(f".{gitignore_path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    fd: int | None = None
    committed = False
    try:
        if gitignore_path.exists() and not os.access(gitignore_path, os.W_OK):
            raise PermissionError(errno.EACCES, f"Permission denied: '{gitignore_path}'")
        fd = os.open(temp_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        payload = new_content.encode("utf-8")
        total_written = 0
        while total_written < len(payload):
            total_written += os.write(fd, payload[total_written:])
        os.fsync(fd)
        os.close(fd)
        fd = None
        os.replace(temp_file, gitignore_path)
        committed = True
    except (PermissionError, OSError) as exc:
        print(
            f"[WARN] Unable to update '{gitignore_path}': {exc}. "
            f"Please add {', '.join(missing)} manually."
        )
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if not committed:
            try:
                temp_file.unlink(missing_ok=True)
            except OSError:
                pass


def _write_host_env_or_exit(host_env_file: Path, content: str) -> None:
    try:
        write_secure_env_file(host_env_file, content)
    except (PermissionError, OSError) as exc:
        print(f"Error: Failed to write host agent config '{host_env_file}': {exc}")
        sys.exit(1)


def _chmod_secure_if_posix(path: Path) -> None:
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def cmd_attach(args: argparse.Namespace) -> int:
    raw_target_dir = getattr(args, "target_dir", None)
    if not raw_target_dir or not str(raw_target_dir).strip():
        print("Error: Missing required argument 'target_dir'.")
        sys.exit(1)

    target_path = _expand_manage_path(raw_target_dir)
    unres_target_path = _expand_unres_manage_path(raw_target_dir)
    create_project_dir = _get_bool_arg(args, "create_project_dir", False)

    if is_dangerous_system_path(target_path):
        print(f"Error: Target Project directory '{target_path}' is a protected system directory.")
        sys.exit(1)

    if is_reserved_hub_directory(target_path) or is_reserved_hub_directory(unres_target_path):
        print(
            f"Error: Target Project directory '{target_path}' is a Reserved Hub Directory "
            "inside an Assistant Hub and cannot be attached."
        )
        sys.exit(1)

    if not target_path.exists():
        if create_project_dir:
            try:
                target_path.mkdir(parents=True, exist_ok=True)
            except Exception as e:
                print(f"Error: Failed to create project directory '{target_path}': {e}")
                sys.exit(1)
        else:
            print(f"Error: Target Project directory '{target_path}' does not exist. Use --create-project-dir to create it.")
            sys.exit(1)

    if not target_path.is_dir():
        print(f"Error: Target Project directory '{target_path}' is not a directory.")
        sys.exit(1)

    if not os.access(target_path, os.R_OK):
        print(f"Error: Target Project directory '{target_path}' is not readable.")
        sys.exit(1)

    if not os.access(target_path, os.X_OK):
        print(f"Error: Target Project directory '{target_path}' is not accessible.")
        sys.exit(1)

    if not os.access(target_path, os.W_OK):
        print(f"Error: Target Project directory '{target_path}' is not writable.")
        sys.exit(1)

    assistant_flag = _get_bool_arg(args, "assistant", False)
    strict_flag = _get_bool_arg(args, "strict", False)
    lock_single_project_arg = _get_optional_bool_arg(args, "lock_single_project", None)
    is_assistant = assistant_flag or is_lightweight_native_assistant(target_path)

    target_env_file = target_path / ".env"
    local_existing_env: dict[str, str | None] = (
        dotenv.dotenv_values(target_env_file)
        if (not is_assistant and target_env_file.is_file() and not target_env_file.is_symlink())
        else {}
    )

    raw_slug = getattr(args, "slug", None)
    slug = raw_slug.strip() if isinstance(raw_slug, str) and raw_slug.strip() else None
    if not slug:
        raw_agent = local_existing_env.get("AGY_AGENT")
        slug = raw_agent.strip() if isinstance(raw_agent, str) and raw_agent.strip() else target_path.name

    if not validate_slug(slug):
        print(f"Error: Invalid slug '{slug}'. Must match ^[a-zA-Z0-9_-]+$")
        sys.exit(1)

    existing_host_env = find_agent_config(slug)
    host_env_file = existing_host_env if existing_host_env is not None else (get_default_env_dir() / f"{slug}.env")

    if is_assistant:
        existing_env: dict[str, str | None] = (
            dotenv.dotenv_values(existing_host_env) if existing_host_env is not None else {}
        )
    else:
        if local_existing_env:
            existing_env = local_existing_env
        elif existing_host_env is not None:
            existing_env = dotenv.dotenv_values(existing_host_env)
        else:
            existing_env = {}

    if is_assistant:
        _run_assistant_audit_or_exit(target_path, strict=strict_flag)
        _warn_legacy_assistant_local_env(target_path)

    template_dir = BASE_DIR / "assets" / "plugin-template"
    if not template_dir.is_dir():
        candidate = Path(__file__).resolve().parent / "assets" / "plugin-template"
        if candidate.is_dir():
            template_dir = candidate

    if not template_dir.is_dir():
        print(f"Error: Plugin template assets not found at '{template_dir}'.")
        sys.exit(1)

    plugin_dir = target_path / ".agents" / "plugins" / "agy-telemote"
    overwrite = _get_bool_arg(args, "overwrite", False)
    has_existing_assets = plugin_dir.exists() and not overwrite

    raw_token = getattr(args, "token", None)
    has_cli_token = isinstance(raw_token, str) and bool(raw_token.strip())

    # Preserve established workspace assets without requiring live API token re-verification.
    if has_existing_assets and not has_cli_token and not overwrite:
        if is_assistant:
            if existing_host_env is not None and not existing_host_env.is_symlink():
                _chmod_secure_if_posix(existing_host_env)
            elif host_env_file.is_file() and not host_env_file.is_symlink():
                _chmod_secure_if_posix(host_env_file)
            else:
                print(
                    f"Error: Host configuration for assistant '{slug}' not found. "
                    "Provide '--token' and '--allowed-users' to provision host configuration."
                )
                sys.exit(1)

            print(f"Plugin bundle assets already exist at '{plugin_dir}'. Preserving existing assets and configuration.")
            _init_gateway_assets(target_path)
            ensure_project_gitignore(target_path)
        else:
            print(f"Plugin bundle assets already exist at '{plugin_dir}'. Preserving existing assets and configuration.")
            _init_gateway_assets(target_path)
            ensure_project_gitignore(target_path)

            if target_env_file.is_file() and not target_env_file.is_symlink():
                _chmod_secure_if_posix(target_env_file)
                if not host_env_file.exists():
                    _write_host_env_or_exit(host_env_file, target_env_file.read_text(encoding="utf-8"))
                elif host_env_file.is_file() and not host_env_file.is_symlink():
                    _chmod_secure_if_posix(host_env_file)
            elif host_env_file.is_file() and not host_env_file.is_symlink():
                _chmod_secure_if_posix(host_env_file)

        return 0

    token = (raw_token.strip() if isinstance(raw_token, str) and raw_token.strip() else None) or existing_env.get("TELEGRAM_BOT_TOKEN")
    raw_allowed = getattr(args, "allowed_users", None)
    allowed_users = (raw_allowed.strip() if isinstance(raw_allowed, str) and raw_allowed.strip() else None) or existing_env.get("TELEGRAM_ALLOWED_USERS")
    raw_model = getattr(args, "model", None)
    if isinstance(raw_model, str) and raw_model.strip():
        model = raw_model.strip().lower()
    else:
        existing_model = existing_env.get("DEFAULT_MODEL")
        model = existing_model.strip().lower() if isinstance(existing_model, str) and existing_model.strip() else "flash"

    if model not in config.ALLOWED_MODELS:
        print(f"Error: Invalid model '{model}'. Allowed models: {', '.join(sorted(config.ALLOWED_MODELS))}")
        sys.exit(1)

    # Validate all parameters before executing filesystem mutations to prevent dirty partial states.
    if not token:
        print("Error: Missing required argument '--token'.")
        sys.exit(1)

    token_res = validate_token(token)
    if not token_res.is_valid:
        print(f"Error: {token_res.error}")
        sys.exit(1)
    if token_res.warning:
        print(f"Warning: {token_res.warning}")
    if token_res.bot_username:
        print(f"Validated bot token for @{token_res.bot_username}")

    if not allowed_users:
        print("Error: Missing required argument '--allowed-users'.")
        sys.exit(1)

    ok, parsed_ids, err = validate_allowed_users(allowed_users)
    if not ok:
        print(err)
        sys.exit(1)

    lock_line = _resolve_lock_single_project_line(
        lock_single_project_arg,
        is_assistant=is_assistant,
    )
    env_content = (
        f"TELEGRAM_BOT_TOKEN={token}\n"
        f"PROJECT_DIR={target_path}\n"
        f"TELEGRAM_ALLOWED_USERS={','.join(str(u) for u in parsed_ids)}\n"
        f"DEFAULT_MODEL={model}\n"
        f"{lock_line}"
        "ENABLE_VOICE=false\n"
        "LOG_LEVEL=INFO\n"
    )

    if is_assistant:
        # Write host configuration before workspace mutations so unwritable host dirs fail closed cleanly.
        if not host_env_file.exists() or overwrite:
            _write_host_env_or_exit(host_env_file, env_content)
            print(f"Created host agent config at {host_env_file}")
        else:
            _chmod_secure_if_posix(host_env_file)

    if has_existing_assets:
        print(f"Plugin bundle assets already exist at '{plugin_dir}'. Preserving existing assets and configuration.")
    else:
        plugin_dir.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(template_dir, plugin_dir, dirs_exist_ok=True)
        print(f"Provisioned plugin bundle assets to {plugin_dir}")

    _init_gateway_assets(target_path)
    ensure_project_gitignore(target_path)

    if not is_assistant:
        if not target_env_file.exists() or overwrite:
            write_secure_env_file(target_env_file, env_content)
            print(f"Created secure environment file at {target_env_file}")
        elif target_env_file.is_file() and not target_env_file.is_symlink():
            _chmod_secure_if_posix(target_env_file)

        if not host_env_file.exists() or overwrite:
            host_content = (
                env_content
                if (not target_env_file.is_file() or target_env_file.is_symlink() or overwrite)
                else target_env_file.read_text(encoding="utf-8")
            )
            _write_host_env_or_exit(host_env_file, host_content)
            print(f"Created host agent config at {host_env_file}")
        elif host_env_file.is_file() and not host_env_file.is_symlink():
            _chmod_secure_if_posix(host_env_file)

    ensure_systemd_template(BASE_DIR)
    start_flag = _get_bool_arg(args, "start", False)
    started_via_systemd = False
    if start_flag:
        if is_systemd_available():
            try:
                run_systemctl("enable", slug, check=True)
                run_systemctl("start", slug, check=True)
                started_via_systemd = True
                print(f"Enabled and started systemd unit agy-telemote@{slug}")
            except FileNotFoundError:
                print("Warning: systemctl not found, skipping service start.")
            except (subprocess.SubprocessError, OSError) as e:
                msg = getattr(e, "stderr", None) or str(e)
                print(f"Warning: Failed to enable/start systemd unit: {msg}")
        else:
            print(f"Warning: systemd is not available; run './manage.py run {slug}' for foreground execution.")

    if not started_via_systemd:
        print("\nNext steps:")
        if is_assistant:
            print(f"  1. Audit workspace:   python3 manage.py doctor {slug}")
            print(f"  2. Start service:     systemctl --user enable --now agy-telemote@{slug}")
            print(f"     (or foreground:    ./manage.py run {slug})")
        else:
            print(f"  1. Start service:     systemctl --user enable --now agy-telemote@{slug}")
            print(f"     (or foreground:    ./manage.py run {slug})")

    return 0


def _resolve_doctor_target_paths(
    raw_project_dir: object,
    host_env_file: Path,
) -> tuple[Path, Path] | None:
    """Resolve (resolved_path, unresolved_path) from --project-dir or host .env config."""
    if raw_project_dir is not None:
        if not isinstance(raw_project_dir, str) or not raw_project_dir.strip():
            print("Error: '--project-dir' must be a non-empty directory path.")
            return None
        cleaned = raw_project_dir.strip()
        if "\x00" in cleaned:
            print("Error: '--project-dir' contains invalid null bytes.")
            return None
        try:
            return _expand_manage_path(cleaned), _expand_unres_manage_path(cleaned)
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"Error: Invalid '--project-dir' path '{cleaned}': {exc}")
            return None

    try:
        env_vars = dotenv.dotenv_values(host_env_file)
    except (PermissionError, OSError, UnicodeDecodeError) as exc:
        print(f"Error: Unable to read host configuration '{host_env_file}': {exc}")
        return None

    raw_project = env_vars.get("PROJECT_DIR")
    if isinstance(raw_project, str) and raw_project.strip():
        cleaned = raw_project.strip()
        if "\x00" in cleaned:
            print(f"Error: Host configuration '{host_env_file}' has invalid PROJECT_DIR containing null bytes.")
            return None
        try:
            return _expand_manage_path(cleaned), _expand_unres_manage_path(cleaned)
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"Error: Invalid PROJECT_DIR '{cleaned}' in '{host_env_file}': {exc}")
            return None

    raw_workspace_root = env_vars.get("WORKSPACE_ROOT")
    if isinstance(raw_workspace_root, str) and raw_workspace_root.strip():
        ws_cleaned = raw_workspace_root.strip()
        if "\x00" in ws_cleaned:
            print(f"Error: Host configuration '{host_env_file}' has invalid WORKSPACE_ROOT containing null bytes.")
            return None
        try:
            return (
                (_expand_manage_path(ws_cleaned) / "default").resolve(),
                _expand_unres_manage_path(ws_cleaned) / "default",
            )
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"Error: Invalid WORKSPACE_ROOT '{ws_cleaned}' in '{host_env_file}': {exc}")
            return None

    print(
        f"Error: Host configuration '{host_env_file}' does not define PROJECT_DIR or WORKSPACE_ROOT. "
        "Specify '--project-dir <path>' explicitly."
    )
    return None


def cmd_doctor(args: argparse.Namespace) -> int:
    """Run read-only Lightweight Native compatibility and secret-hygiene audit for an agent."""
    raw_slug: object = getattr(args, "slug", None)
    if not isinstance(raw_slug, str) or not validate_slug(raw_slug):
        print(f"Error: Invalid slug '{raw_slug}'. Must match ^[a-zA-Z0-9_-]+$")
        return 1

    host_env_file = find_agent_config(raw_slug)
    if host_env_file is None:
        print(f"Error: Host configuration for agent '{raw_slug}' not found.")
        return 1

    resolved_paths = _resolve_doctor_target_paths(
        getattr(args, "project_dir", None),
        host_env_file,
    )
    if resolved_paths is None:
        return 1
    target_path, unres_target_path = resolved_paths

    if is_dangerous_system_path(target_path) or is_dangerous_system_path(unres_target_path):
        print(f"Error: Target Project directory '{target_path}' is a protected system directory.")
        return 1

    if is_reserved_hub_directory(target_path) or is_reserved_hub_directory(unres_target_path):
        print(
            f"Error: Target Project directory '{target_path}' is a Reserved Hub Directory "
            "inside an Assistant Hub and cannot be audited as an assistant workspace."
        )
        return 1

    try:
        exists = target_path.exists()
        is_dir = target_path.is_dir() if exists else False
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Error: Cannot access Target Project directory '{target_path}': {exc}")
        return 1

    if not exists:
        print(f"Error: Target Project directory '{target_path}' does not exist.")
        return 1

    if not is_dir:
        print(f"Error: Target Project directory '{target_path}' is not a directory.")
        return 1

    strict_flag = _get_bool_arg(args, "strict", False)
    report = audit_assistant_workspace(
        target_path,
        host_env_file=host_env_file,
        check_secret_hygiene=True,
    )
    print(format_audit_report(report, strict=strict_flag))
    if strict_flag and report.has_failures:
        return 1
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    agents = _discover_agents()

    print(f"{'Agent Slug':<20} | {'Target Project Path':<40} | {'Token':<15} | {'Status'}")
    print("-" * 95)

    for slug in sorted(agents.keys()):
        env_file = agents[slug]
        env_vars = dotenv.dotenv_values(env_file)
        project = env_vars.get("PROJECT_DIR") or "Default"
        token = env_vars.get("TELEGRAM_BOT_TOKEN") or ""
        status = get_service_status(slug)
        print(f"{slug:<20} | {project:<40} | {mask_token(token):<15} | {status}")
    return 0

def cmd_run(args, runner=None) -> int:
    slug = getattr(args, "slug", None)
    if not validate_slug(slug):
        print(f"Error: Invalid slug '{slug}'. Must match ^[a-zA-Z0-9_-]+$")
        return 1

    env_file = find_agent_config(slug)
    if not env_file:
        print(f"Error: Configuration for agent '{slug}' not found.")
        return 1

    if get_service_status(slug) == "active" and not getattr(args, "force", False):
        print(f"Error: Systemd service 'agy-telemote@{slug}' is already active.")
        print(f"Stop the background service first ('./manage.py stop {slug}') or pass '--force'.")
        return 1

    env = os.environ.copy()
    env["AGY_AGENT"] = slug

    if runner is not None:
        res = runner(sys.executable, [sys.executable, "-m", "src.bot", "--env", str(env_file)], env)
        if isinstance(res, int):
            return res
        return 0

    try:
        os.execvpe(sys.executable, [sys.executable, "-m", "src.bot", "--env", str(env_file)], env)
    except OSError as e:
        print(f"Error executing agent '{slug}': {e}")
        return 1
    return 0

def cmd_lifecycle(args) -> int:
    action = args.command
    slug = args.slug
    if not validate_slug(slug):
        print(f"Error: Invalid slug '{slug}'. Must match ^[a-zA-Z0-9_-]+$")
        sys.exit(1)

    unit = f"agy-telemote@{slug}"
    cmd = ["journalctl", "--user", "-u", unit] if action == "logs" else ["systemctl", "--user", action, unit]
    try:
        res = subprocess.run(cmd)
        return res.returncode
    except FileNotFoundError:
        print("Error: systemctl/journalctl not found.")
        sys.exit(1)


def _discover_agents() -> dict[str, Path]:
    agents: dict[str, Path] = {}
    env_dirs = [
        USER_HOME_DIR / ".config" / "agy-telemote",
        BASE_DIR / "environments",
    ]
    seen_dirs = set()
    for d in env_dirs:
        try:
            resolved = d.resolve() if d.exists() else d
        except Exception:
            resolved = d
        if resolved not in seen_dirs and d.is_dir():
            seen_dirs.add(resolved)
            for p in sorted(d.glob("*.env")):
                if _is_template_env_file(p):
                    continue
                if p.stem not in agents and validate_slug(p.stem):
                    agents[p.stem] = p
    return agents


def _expand_path_pair(raw_value: object) -> tuple[Path, Path]:
    """Expand a non-empty path value into (resolved, unresolved) or raise ValueError."""
    if not isinstance(raw_value, (str, Path)):
        raise ValueError("path value must be a string or Path")
    cleaned = str(raw_value).strip()
    if not cleaned:
        raise ValueError("path value cannot be empty")
    if "\x00" in cleaned:
        raise ValueError("path contains invalid null bytes")
    return _expand_manage_path(cleaned), _expand_unres_manage_path(cleaned)


def _has_unresolved_reserved_hub_dir(unres_path: Path) -> bool:
    """Check unresolved path ancestors for Reserved Hub Directories without following symlinks."""
    unres_abs = Path(os.path.abspath(unres_path))
    for ancestor in (unres_abs, *unres_abs.parents):
        if (
            ancestor.name in RESERVED_HUB_DIRECTORIES
            and ancestor.parent != ancestor
            and is_assistant_hub(ancestor.parent)
        ):
            return True
    return False


def _validate_target_path_safety(
    resolved_path: Path,
    unres_path: Path,
    *,
    label: str,
    prefix: str = "Configuration",
    protected_noun: str = "path",
) -> str | None:
    """Return an error string if a path targets a protected system path or Reserved Hub Directory."""
    if is_dangerous_system_path(resolved_path) or is_dangerous_system_path(unres_path):
        return (
            f"Error: {prefix} {label} points to a protected system {protected_noun} "
            f"('{resolved_path}')."
        )
    if (
        is_reserved_hub_directory(resolved_path)
        or is_reserved_hub_directory(unres_path)
        or _has_unresolved_reserved_hub_dir(unres_path)
    ):
        return (
            f"Error: {prefix} {label} points to a Reserved Hub Directory "
            f"('{resolved_path}') inside an Assistant Hub."
        )
    return None


def _check_env_protected_paths(env_vars: dict[str, str | None], agent_slug: str | None = None) -> str | None:
    prefix = f"Agent '{agent_slug}'" if agent_slug else "Configuration"
    for key in ("DB_PATH", "PROJECT_DIR", "WORKSPACE_ROOT"):
        raw_val = env_vars.get(key)
        if not isinstance(raw_val, str) or not raw_val.strip():
            continue
        try:
            resolved, unres = _expand_path_pair(raw_val)
        except (OSError, RuntimeError, ValueError) as exc:
            return f"Error: {prefix} {key} '{raw_val}' is invalid: {exc}"
        err = _validate_target_path_safety(
            resolved,
            unres,
            label=f"{key} '{raw_val}'",
            prefix=prefix,
            protected_noun="path",
        )
        if err:
            return err
        if key == "WORKSPACE_ROOT":
            default_proj = (resolved / "default").resolve()
            unres_default_proj = unres / "default"
            default_err = _validate_target_path_safety(
                default_proj,
                unres_default_proj,
                label="default project directory under WORKSPACE_ROOT",
                prefix=prefix,
                protected_noun="path",
            )
            if default_err:
                return default_err
    return None


def _get_agent_db_path(env_file: Path) -> Path | None:
    try:
        env_vars = dotenv.dotenv_values(env_file)
    except (PermissionError, OSError, UnicodeDecodeError):
        return None

    custom_db = env_vars.get("DB_PATH")
    if isinstance(custom_db, str) and custom_db.strip():
        try:
            db_path, unres_db = _expand_path_pair(custom_db)
        except (OSError, RuntimeError, ValueError):
            return None
        if _validate_target_path_safety(db_path, unres_db, label="DB_PATH") is not None:
            return None
        if db_path.parent:
            db_path.parent.mkdir(parents=True, exist_ok=True)
        return db_path

    project_dir_str = env_vars.get("PROJECT_DIR")
    if isinstance(project_dir_str, str) and project_dir_str.strip():
        try:
            project_dir, unres_proj = _expand_path_pair(project_dir_str)
        except (OSError, RuntimeError, ValueError):
            return None
        if _validate_target_path_safety(project_dir, unres_proj, label="PROJECT_DIR") is not None:
            return None
        ensure_gateway_directory(project_dir)
        return project_dir / ".gateway" / "state.db"

    workspace_root_str = env_vars.get("WORKSPACE_ROOT")
    if isinstance(workspace_root_str, str) and workspace_root_str.strip():
        try:
            workspace_root, unres_ws = _expand_path_pair(workspace_root_str)
        except (OSError, RuntimeError, ValueError):
            return None
        if _validate_target_path_safety(workspace_root, unres_ws, label="WORKSPACE_ROOT") is not None:
            return None
        project_dir = (workspace_root / "default").resolve()
        unres_proj = unres_ws / "default"
        if _validate_target_path_safety(project_dir, unres_proj, label="WORKSPACE_ROOT/default") is not None:
            return None
        ensure_gateway_directory(project_dir)
        return project_dir / ".gateway" / "state.db"

    return None


def _validate_agent_env_file(env_file: Path, slug: str) -> bool:
    """Load an agent .env file and validate its configured paths; print error to stderr on failure."""
    try:
        env_vars = dotenv.dotenv_values(env_file)
    except (PermissionError, OSError, UnicodeDecodeError) as exc:
        print(f"Error: Unable to read configuration for agent '{slug}': {exc}", file=sys.stderr)
        return False
    protected_err = _check_env_protected_paths(env_vars, agent_slug=slug)
    if protected_err:
        print(protected_err, file=sys.stderr)
        return False
    return True


def _restart_agent_service(slug: str, *, include_unit_in_error: bool = False) -> int:
    """Restart a systemd user unit for slug, printing an explicit error on failure."""
    try:
        res = run_systemctl("restart", slug, check=False)
        if res.returncode != 0:
            if include_unit_in_error:
                print(
                    f"Error: systemctl restart failed for 'agy-telemote@{slug}' "
                    f"with exit code {res.returncode}"
                )
            else:
                print(f"Error: systemctl restart failed with exit code {res.returncode}")
            return int(res.returncode)
        return 0
    except FileNotFoundError:
        print("Error: systemctl not found.")
        return 1
    except Exception as e:
        if include_unit_in_error:
            print(f"Error executing systemctl restart for 'agy-telemote@{slug}': {e}")
        else:
            print(f"Error executing systemctl restart: {e}")
        return 1


def cmd_update(args: argparse.Namespace) -> int:
    raw_slug: object = getattr(args, "slug", None)
    slug: str | None = None
    if raw_slug is not None:
        if not isinstance(raw_slug, str) or not validate_slug(raw_slug):
            print(f"Error: Invalid slug '{raw_slug}'. Must match ^[a-zA-Z0-9_-]+$")
            return 1
        slug = raw_slug

    repo_dir = BASE_DIR
    git_dir = repo_dir / ".git"
    if git_dir.exists():
        print("Pulling latest repository changes...")
        try:
            res = subprocess.run(["git", "pull"], cwd=str(repo_dir))
            if res.returncode != 0:
                print(f"Error: git pull failed with exit code {res.returncode}")
                return res.returncode
        except FileNotFoundError:
            print("Error: git binary not found.")
            return 1
        except Exception as e:
            print(f"Error executing git pull: {e}")
            return 1

    print("Updating virtualenv packages...")
    req_file = "requirements.txt"
    try:
        res = subprocess.run(
            [sys.executable, "-m", "pip", "install", "--upgrade", "-r", req_file],
            cwd=str(repo_dir),
        )
        if res.returncode != 0:
            print(f"Error: pip install failed with exit code {res.returncode}")
            return res.returncode
    except FileNotFoundError:
        print("Error: pip binary not found.")
        return 1
    except Exception as e:
        print(f"Error executing pip install: {e}")
        return 1

    print("Applying pending SQLite migrations...")
    agents: dict[str, Path] = {}
    if slug is not None:
        env_file = find_agent_config(slug)
        if not env_file:
            print(f"Error: Configuration for agent '{slug}' not found.")
            return 1
        if not _validate_agent_env_file(env_file, slug):
            return 1
        try:
            db_path = _get_agent_db_path(env_file)
        except OSError as e:
            print(f"Error resolving database path for agent '{slug}': {e}")
            return 1
        if not db_path:
            print(f"Error: Agent '{slug}' configuration lacks PROJECT_DIR or DB_PATH.")
            return 1
        try:
            asyncio.run(apply_migrations(db_path))
        except Exception as e:
            print(f"Error applying migrations for agent '{slug}': {e}")
            return 1
    else:
        agents = _discover_agents()
        discovered_db_paths: list[Path] = []
        for s, env_file in sorted(agents.items()):
            if not _validate_agent_env_file(env_file, s):
                return 1
            try:
                db_p = _get_agent_db_path(env_file)
            except OSError as e:
                print(f"Error resolving database path for agent '{s}': {e}")
                return 1
            if db_p and db_p not in discovered_db_paths:
                discovered_db_paths.append(db_p)

        try:
            if discovered_db_paths:
                for db_p in discovered_db_paths:
                    asyncio.run(apply_migrations(db_p))
            else:
                for label, path_val in (("DB_PATH", config.DB_PATH), ("PROJECT_DIR", config.PROJECT_DIR)):
                    try:
                        resolved_val, unres_val = _expand_path_pair(path_val)
                    except (OSError, RuntimeError, ValueError) as exc:
                        print(f"Error: Standalone {label} '{path_val}' is invalid: {exc}", file=sys.stderr)
                        return 1
                    err = _validate_target_path_safety(
                        resolved_val,
                        unres_val,
                        label=f"{label} '{path_val}'",
                        prefix="Standalone",
                        protected_noun="path",
                    )
                    if err:
                        print(err, file=sys.stderr)
                        return 1
                asyncio.run(apply_migrations())
        except Exception as e:
            print(f"Error applying migrations: {e}")
            return 1

    if slug is not None:
        print(f"Restarting service 'agy-telemote@{slug}'...")
        return _restart_agent_service(slug, include_unit_in_error=False)
    else:
        restarted_any = False
        for s in sorted(agents.keys()):
            if get_service_status(s) == "active":
                print(f"Restarting active service 'agy-telemote@{s}'...")
                rc = _restart_agent_service(s, include_unit_in_error=True)
                if rc != 0:
                    return rc
                restarted_any = True

        if not restarted_any:
            print("No active agent services found to restart.")

    return 0


def _has_other_agent_configs(exclude_slug: str) -> bool:
    agents = _discover_agents()
    return any(slug != exclude_slug for slug in agents.keys())


def _is_matching_runner_process(
    proc,
    slug: str,
    project_dir: Path | None,
    current_pid: int,
) -> bool:
    try:
        pid = getattr(proc, "pid", None)
        if pid == current_pid:
            return False
        if callable(getattr(proc, "is_running", None)) and not proc.is_running():
            return False
        if callable(getattr(proc, "status", None)) and proc.status() == "zombie":
            return False

        cmdline = proc.cmdline() if callable(getattr(proc, "cmdline", None)) else (getattr(proc, "info", {}).get("cmdline") or [])
        cmd_str = " ".join(cmdline)

        if f"{slug}.env" in cmd_str or f"agy-telemote@{slug}" in cmd_str:
            return True
        if "src.bot" in cmd_str and (slug in cmdline or f"AGY_AGENT={slug}" in cmd_str):
            return True
        if project_dir and str(project_dir) in cmd_str and ("agy" in cmd_str or "src.bot" in cmd_str or "manage.py" in cmd_str):
            return True

        try:
            environ = proc.environ() if callable(getattr(proc, "environ", None)) else getattr(proc, "info", {}).get("environ") or {}
            if environ.get("AGY_AGENT") == slug:
                return True
        except Exception:
            pass
    except Exception:
        return False
    return False


class _RunnerProcessProtocol(Protocol):
    @property
    def pid(self) -> int: ...

    def children(self, recursive: bool = False) -> Sequence["_RunnerProcessProtocol"]: ...

    def terminate(self) -> None: ...

    def kill(self) -> None: ...


def verify_no_runner_processes(
    slug: str,
    project_dir: Path | None = None,
    timeout: float = 3.0,
) -> bool:
    try:
        import psutil
    except ImportError:
        return True

    current_pid = os.getpid()
    matching_procs: list[_RunnerProcessProtocol] = []

    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            if _is_matching_runner_process(proc, slug, project_dir, current_pid):
                matching_procs.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    if matching_procs:
        seen_pids: set[int | None] = set()
        all_to_terminate: list[_RunnerProcessProtocol] = []
        for p in matching_procs:
            try:
                children = p.children(recursive=True)
                for child in children:
                    c_pid = getattr(child, "pid", None)
                    if c_pid not in seen_pids and c_pid != current_pid:
                        seen_pids.add(c_pid)
                        all_to_terminate.append(child)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
            p_pid = getattr(p, "pid", None)
            if p_pid not in seen_pids and p_pid != current_pid:
                seen_pids.add(p_pid)
                all_to_terminate.append(p)

        for p in all_to_terminate:
            try:
                p.terminate()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass

        gone, alive = psutil.wait_procs(all_to_terminate, timeout=timeout)
        for p in alive:
            try:
                p.kill()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        if alive:
            psutil.wait_procs(alive, timeout=1.0)

    remaining: list[int] = []
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            if _is_matching_runner_process(proc, slug, project_dir, current_pid):
                proc_pid = getattr(proc, "pid", None)
                if proc_pid is not None:
                    remaining.append(proc_pid)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    if remaining:
        print(f"Warning: Child runner process(es) still running with PID: {remaining}")
        return False

    print(f"Verified no child runner processes remain running for '{slug}'.")
    return True


def _resolve_teardown_project_paths(
    raw_project_dir: object,
    slug: str,
) -> tuple[Path | None, Path | None]:
    """Resolve optional (resolved, unresolved) project path for teardown, raising ValueError on invalid config."""
    if raw_project_dir is not None:
        if not isinstance(raw_project_dir, (str, Path)) or not str(raw_project_dir).strip():
            raise ValueError("'--project-dir' must be a non-empty directory path")
        return _expand_path_pair(raw_project_dir)

    config_path = find_agent_config(slug)
    if config_path and config_path.is_file():
        try:
            env_vars = dotenv.dotenv_values(config_path)
        except (PermissionError, OSError, UnicodeDecodeError) as exc:
            raise ValueError(f"Unable to read configuration '{config_path}': {exc}") from exc

        p_str = env_vars.get("PROJECT_DIR")
        if isinstance(p_str, str) and p_str.strip():
            return _expand_path_pair(p_str)

        ws_str = env_vars.get("WORKSPACE_ROOT")
        if isinstance(ws_str, str) and ws_str.strip():
            ws_resolved, ws_unres = _expand_path_pair(ws_str)
            return (ws_resolved / "default").resolve(), ws_unres / "default"

    cwd_candidate = Path.cwd()
    if (cwd_candidate / ".agents" / "plugins" / "agy-telemote").exists():
        return cwd_candidate, cwd_candidate

    return None, None


def cmd_teardown(args: argparse.Namespace) -> int:
    raw_slug: object = getattr(args, "slug", None)
    if not isinstance(raw_slug, str) or not validate_slug(raw_slug):
        print(f"Error: Invalid slug '{raw_slug}'. Must match ^[a-zA-Z0-9_-]+$")
        sys.exit(1)
    slug: str = raw_slug

    non_interactive = bool(getattr(args, "non_interactive", False))
    is_interactive = hasattr(sys.stdin, "isatty") and sys.stdin.isatty() and not non_interactive

    if is_interactive:
        try:
            ans = input(f"Are you sure you want to teardown agent '{slug}'? [y/N]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\nAborted.")
            return 1
        if ans not in ("y", "yes"):
            print("Teardown aborted.")
            return 0

    try:
        project_path, unres_project_path = _resolve_teardown_project_paths(
            getattr(args, "project_dir", None),
            slug,
        )
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Error: Invalid Target Project path for '{slug}': {exc}")
        return 1

    if project_path is not None and unres_project_path is not None:
        safety_err = _validate_target_path_safety(
            project_path,
            unres_project_path,
            label="path",
            prefix="Target",
            protected_noun="directory",
        )
        if safety_err:
            print(safety_err)
            return 1

    if is_systemd_available():
        try:
            run_systemctl("stop", slug, check=False)
            run_systemctl("disable", slug, check=False)
            print(f"Stopped and disabled systemd service agy-telemote@{slug}")
        except FileNotFoundError:
            pass
        except (subprocess.SubprocessError, OSError) as e:
            msg = getattr(e, "stderr", None) or str(e)
            print(f"Warning: Failed to stop/disable systemd service: {msg}")

    systemd_user_dir = USER_HOME_DIR / ".config" / "systemd" / "user"
    for candidate_name in [f"agy-telemote@{slug}.service", f"{slug}.service"]:
        unit_path = systemd_user_dir / candidate_name
        if unit_path.exists() or unit_path.is_symlink():
            try:
                unit_path.unlink()
                print(f"Removed systemd unit file {unit_path}")
            except OSError as e:
                print(f"Warning: Failed to remove systemd unit file '{unit_path}': {e}")

    template_unit = systemd_user_dir / "agy-telemote@.service"
    if template_unit.exists() or template_unit.is_symlink():
        if not _has_other_agent_configs(exclude_slug=slug):
            try:
                template_unit.unlink()
                print(f"Removed systemd unit template {template_unit}")
            except OSError as e:
                print(f"Warning: Failed to remove systemd unit template '{template_unit}': {e}")

    if is_systemd_available():
        try:
            subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True, check=False)
        except (subprocess.SubprocessError, OSError):
            pass

    if project_path and project_path.is_dir():
        plugin_target = project_path / ".agents" / "plugins" / "agy-telemote"
        if plugin_target.is_symlink() or plugin_target.is_file():
            try:
                plugin_target.unlink()
                print(f"Removed plugin link at {plugin_target}")
            except OSError as e:
                print(f"Warning: Failed to remove plugin link '{plugin_target}': {e}")
        elif plugin_target.is_dir():
            try:
                shutil.rmtree(plugin_target)
                print(f"Removed plugin directory at {plugin_target}")
            except OSError as e:
                print(f"Warning: Failed to remove plugin directory '{plugin_target}': {e}")

    purge_data = bool(getattr(args, "purge_data", False))
    if purge_data and project_path and project_path.is_dir():
        gw_dir = project_path / ".gateway"
        if gw_dir.is_symlink():
            try:
                gw_dir.unlink()
                print(f"Purged gateway symlink at {gw_dir}")
            except OSError as e:
                print(f"Warning: Failed to purge gateway symlink '{gw_dir}': {e}")
        elif gw_dir.is_dir():
            for db_file in gw_dir.glob("state.db*"):
                try:
                    db_file.unlink()
                    print(f"Purged database file {db_file}")
                except OSError as e:
                    print(f"Warning: Failed to purge database file '{db_file}': {e}")

            uploads_dir = gw_dir / "uploads"
            if uploads_dir.is_symlink():
                try:
                    uploads_dir.unlink()
                    print(f"Purged uploaded artifacts symlink at {uploads_dir}")
                except OSError as e:
                    print(f"Warning: Failed to purge uploads symlink '{uploads_dir}': {e}")
            elif uploads_dir.is_dir():
                try:
                    shutil.rmtree(uploads_dir)
                    print(f"Purged uploaded artifacts at {uploads_dir}")
                except OSError as e:
                    print(f"Warning: Failed to purge uploads directory '{uploads_dir}': {e}")

    if not verify_no_runner_processes(slug, project_path):
        print(f"Error: Runner process verification failed for '{slug}'. Processes may still be running.")
        return 1

    env_candidates = [
        USER_HOME_DIR / ".config" / "agy-telemote" / f"{slug}.env",
        BASE_DIR / "environments" / f"{slug}.env",
    ]
    for env_file in env_candidates:
        if env_file.is_file() or env_file.is_symlink():
            try:
                env_file.unlink()
                print(f"Removed agent configuration at {env_file}")
            except OSError as e:
                print(f"Warning: Failed to remove agent configuration '{env_file}': {e}")

    return 0


def _add_assistant_cli_flags(subparser: argparse.ArgumentParser) -> None:
    """Register --assistant, mutually exclusive lock flags, and --strict on a provisioning subparser."""
    subparser.add_argument(
        "--assistant",
        action="store_true",
        help="Treat Target Project as a Lightweight Native assistant workspace",
    )
    lock_group = subparser.add_mutually_exclusive_group()
    lock_group.add_argument(
        "--lock-single-project",
        dest="lock_single_project",
        action="store_true",
        default=None,
        help="Lock Gateway to the single Target Project (LOCK_SINGLE_PROJECT=true)",
    )
    lock_group.add_argument(
        "--no-lock-single-project",
        dest="lock_single_project",
        action="store_false",
        help="Disable single-project lock (LOCK_SINGLE_PROJECT=false)",
    )
    subparser.add_argument(
        "--strict",
        action="store_true",
        help="Fail closed on assistant compatibility audit errors",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Multi-Agent Gateway CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_new = subparsers.add_parser("new", help="Create a new agent")
    p_new.add_argument("slug", nargs="?", default=None, help="Agent slug (^[a-zA-Z0-9_-]+$)")
    p_new.add_argument("--token", help="Telegram Bot Token")
    p_new.add_argument("--project-dir", help="Target Project Directory")
    p_new.add_argument("--allowed-users", help="Allowed Users (comma separated)")
    p_new.add_argument("--model", help="Default Model")
    p_new.add_argument("--overwrite", action="store_true", help="Overwrite existing configuration")
    p_new.add_argument("--create-project-dir", action="store_true", help="Create project directory if it does not exist")
    _add_assistant_cli_flags(p_new)
    p_new.set_defaults(func=cmd_new)

    p_attach = subparsers.add_parser("attach", help="Attach a target workspace directory to the host gateway engine")
    p_attach.add_argument("target_dir", help="Target Project Directory")
    p_attach.add_argument("--slug", help="Agent slug (defaults to directory name if omitted)", default=None)
    p_attach.add_argument("--token", help="Telegram Bot Token", default=None)
    p_attach.add_argument("--allowed-users", help="Allowed Users (comma separated)", default=None)
    p_attach.add_argument("--model", help="Default Model", default=None)
    p_attach.add_argument("--overwrite", action="store_true", help="Overwrite existing configuration and assets")
    p_attach.add_argument("--create-project-dir", action="store_true", help="Create project directory if it does not exist")
    p_attach.add_argument("--start", action="store_true", help="Enable and start systemd unit agy-telemote@<slug> after attaching")
    _add_assistant_cli_flags(p_attach)
    p_attach.set_defaults(func=cmd_attach)

    class _SlugAction(argparse.Action):
        def __call__(self, parser, namespace, values, option_string=None):
            if values is not None:
                setattr(namespace, "slug", values)

    p_update = subparsers.add_parser("update", help="Update repository, dependencies, migrations, and restart service")
    p_update.add_argument("slug", nargs="?", default=None, action=_SlugAction, help="Agent slug to restart (optional)")
    p_update.add_argument("--slug", dest="slug", default=None, action=_SlugAction, help="Agent slug to restart (optional)")
    p_update.set_defaults(func=cmd_update)

    p_teardown = subparsers.add_parser("teardown", help="Decommission an agent instance and clean up resources")
    p_teardown.add_argument("slug", help="Agent slug")
    p_teardown.add_argument("--non-interactive", action="store_true", help="Run without interactive confirmation")
    p_teardown.add_argument("--purge-data", action="store_true", help="Permanently purge .gateway/state.db and uploaded artifacts")
    p_teardown.add_argument("--project-dir", help="Target Project Directory (inferred from config if omitted)", default=None)
    p_teardown.set_defaults(func=cmd_teardown)

    p_doctor = subparsers.add_parser("doctor", help="Audit an assistant workspace without mutating disk")
    p_doctor.add_argument("slug", help="Agent slug")
    p_doctor.add_argument(
        "--strict",
        action="store_true",
        help="Emit [FAIL] diagnostics and exit with code 1 if any audit check fails",
    )
    p_doctor.add_argument(
        "--project-dir",
        default=None,
        help="Target Project Directory override (expands ~/; defaults to host config PROJECT_DIR)",
    )
    p_doctor.set_defaults(func=cmd_doctor)

    p_run = subparsers.add_parser("run", help="Run an agent in the foreground")
    p_run.add_argument("slug", help="Agent slug")
    p_run.add_argument("--force", action="store_true", help="Force run even if systemd service is active")
    p_run.set_defaults(func=cmd_run)

    p_list = subparsers.add_parser("list", help="List all agents")
    p_list.set_defaults(func=cmd_list)

    for action in ["start", "stop", "restart", "status", "logs"]:
        p_act = subparsers.add_parser(action, help=f"{action.title()} an agent service")
        p_act.add_argument("slug", help="Agent slug")
        p_act.set_defaults(func=cmd_lifecycle)

    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()
    ret = args.func(args)
    if isinstance(ret, int) and ret != 0:
        sys.exit(ret)
    return ret or 0

if __name__ == "__main__":
    main()
