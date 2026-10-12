#!/usr/bin/env python3
import argparse
import logging
from dataclasses import dataclass
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import List, Optional, Tuple

# Ensure src is importable
sys.path.insert(0, str(Path(__file__).resolve().parent))
from src.db import ensure_gateway_directory
from src.config import BASE_DIR, USER_HOME_DIR
from src import config
import dotenv
import httpx

__all__ = [
    "TokenValidationResult",
    "validate_token",
    "validate_allowed_users",
    "verify_agy_binary",
    "is_systemd_available",
    "ensure_systemd_template",
    "get_default_env_dir",
    "DEFAULT_SYSTEMD_TEMPLATE",
    "validate_slug",
    "mask_token",
    "cmd_new",
    "cmd_list",
    "cmd_lifecycle",
    "main",
]

# Prevent httpx from logging bot tokens in URLs
class _TokenMaskFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str) and "/bot" in record.msg:
            record.msg = re.sub(r"/bot[0-9]+:[A-Za-z0-9_-]+/", "/bot***...***/", record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    k: (
                        re.sub(r"/bot[0-9]+:[A-Za-z0-9_-]+/", "/bot***...***/", v)
                        if isinstance(v, str)
                        else v
                    )
                    for k, v in record.args.items()
                }
            elif isinstance(record.args, tuple):
                record.args = tuple(
                    re.sub(r"/bot[0-9]+:[A-Za-z0-9_-]+/", "/bot***...***/", a)
                    if isinstance(a, str)
                    else a
                    for a in record.args
                )
        return True

_httpx_logger = logging.getLogger("httpx")
_httpx_logger.addFilter(_TokenMaskFilter())
if _httpx_logger.level == logging.NOTSET:
    _httpx_logger.setLevel(logging.WARNING)

SLUG_REGEX = re.compile(r"^[a-zA-Z0-9_-]+$")
TOKEN_PATTERN = re.compile(r"^[0-9]+:[A-Za-z0-9_-]+\Z")
ALLOWED_USER_TOKEN_REGEX = re.compile(r"^-?[1-9][0-9]*\Z")


@dataclass(frozen=True)
class TokenValidationResult:
    is_valid: bool
    bot_username: Optional[str] = None
    warning: Optional[str] = None
    error: Optional[str] = None
    is_verified_online: bool = False


def validate_token(
    token: str,
    client: Optional[httpx.Client] = None,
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


def validate_allowed_users(raw_input: str) -> Tuple[bool, List[int], str]:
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

    parsed_ids: List[int] = []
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


def verify_agy_binary(agy_bin_path: Optional[str | Path] = None) -> Tuple[bool, str]:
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
EnvironmentFile=-%h/.config/agy-telemote/%I.env
EnvironmentFile=-@REPO_DIR@/environments/%I.env
ExecStart=@PYTHON_BIN@ -m src.bot
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
"""


def ensure_systemd_template(
    repo_dir: Path,
    dest_dir: Optional[Path] = None,
    reload_daemon: bool = True,
) -> Optional[Path]:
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


def validate_slug(slug: str) -> bool:
    return bool(SLUG_REGEX.match(slug))

def mask_token(token: str) -> str:
    if not token:
        return "None"
    return "***...***"

def run_systemctl(action: str, slug: str, check: bool = True) -> subprocess.CompletedProcess:
    unit = f"agy-telemote@{slug}"
    cmd = ["systemctl", "--user", action, unit]
    return subprocess.run(cmd, capture_output=True, text=True, check=check)

def get_service_status(slug: str) -> str:
    try:
        res = run_systemctl("is-active", slug, check=False)
        return "active" if res.returncode == 0 else "inactive"
    except FileNotFoundError:
        return "unknown (systemctl missing)"

def cmd_new(args):
    slug = args.slug
    if not validate_slug(slug):
        print(f"Error: Invalid slug '{slug}'. Must match ^[a-zA-Z0-9_-]+$")
        sys.exit(1)

    token = args.token
    if not token:
        token = input("Telegram Bot Token: ").strip()

    project_dir = args.project_dir
    if not project_dir:
        project_dir = input("Target Project Directory (absolute path): ").strip()

    allowed_users = args.allowed_users
    if not allowed_users:
        allowed_users = input("Allowed Users (comma separated IDs): ").strip()

    model = args.model
    if not model:
        model = input("Default Model (flash/pro/flash_lite) [flash]: ").strip() or "flash"

    # Save to environments/<slug>.env or ~/.config/agy-telemote/<slug>.env
    env_dir = get_default_env_dir()
    env_dir.mkdir(parents=True, exist_ok=True)
    env_file = env_dir / f"{slug}.env"

    with open(env_file, "w") as f:
        f.write(f"TELEGRAM_BOT_TOKEN={token}\n")
        f.write(f"PROJECT_DIR={project_dir}\n")
        f.write(f"TELEGRAM_ALLOWED_USERS={allowed_users}\n")
        f.write(f"DEFAULT_MODEL={model}\n")

    print(f"Created config at {env_file}")

    # ensure gateway directory
    proj_path = Path(project_dir).expanduser().resolve()
    ensure_gateway_directory(proj_path)
    print(f"Initialized gateway directory at {proj_path / '.gateway'}")

    # Register systemd unit
    try:
        ensure_systemd_template(BASE_DIR)
        run_systemctl("enable", slug, check=True)
        run_systemctl("start", slug, check=True)
        print(f"Enabled and started systemd unit agy-telemote@{slug}")
    except FileNotFoundError:
        print("Warning: systemctl not found, skipping service registration.")
    except subprocess.CalledProcessError as e:
        print(f"Warning: Failed to enable/start systemd unit: {e.stderr}")

def cmd_list(args):
    agents = {}

    # scan user config dir
    user_config_dir = USER_HOME_DIR / ".config" / "agy-telemote"
    if user_config_dir.is_dir():
        for p in user_config_dir.glob("*.env"):
            agents[p.stem] = p

    # scan environments dir
    env_dir = BASE_DIR / "environments"
    if env_dir.is_dir():
        for p in env_dir.glob("*.env"):
            if p.stem not in agents:
                agents[p.stem] = p

    print(f"{'Agent Slug':<20} | {'Target Project Path':<40} | {'Token':<15} | {'Status'}")
    print("-" * 95)

    for slug in sorted(agents.keys()):
        env_file = agents[slug]
        env_vars = dotenv.dotenv_values(env_file)
        project = env_vars.get("PROJECT_DIR", "Default")
        token = env_vars.get("TELEGRAM_BOT_TOKEN", "")
        status = get_service_status(slug)
        print(f"{slug:<20} | {project:<40} | {mask_token(token):<15} | {status}")

def cmd_lifecycle(args):
    action = args.command
    slug = args.slug
    if not validate_slug(slug):
        print(f"Error: Invalid slug '{slug}'. Must match ^[a-zA-Z0-9_-]+$")
        sys.exit(1)

    unit = f"agy-telemote@{slug}"
    try:
        if action == "logs":
            subprocess.run(["journalctl", "--user", "-u", unit])
        else:
            subprocess.run(["systemctl", "--user", action, unit])
    except FileNotFoundError:
        print("Error: systemctl/journalctl not found.")
        sys.exit(1)

def main():
    parser = argparse.ArgumentParser(description="Multi-Agent Gateway CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_new = subparsers.add_parser("new", help="Create a new agent")
    p_new.add_argument("slug", help="Agent slug (^[a-zA-Z0-9_-]+$)")
    p_new.add_argument("--token", help="Telegram Bot Token")
    p_new.add_argument("--project-dir", help="Target Project Directory")
    p_new.add_argument("--allowed-users", help="Allowed Users (comma separated)")
    p_new.add_argument("--model", help="Default Model")
    p_new.set_defaults(func=cmd_new)

    p_list = subparsers.add_parser("list", help="List all agents")
    p_list.set_defaults(func=cmd_list)

    for action in ["start", "stop", "restart", "status", "logs"]:
        p_act = subparsers.add_parser(action, help=f"{action.title()} an agent service")
        p_act.add_argument("slug", help="Agent slug")
        p_act.set_defaults(func=cmd_lifecycle)

    args = parser.parse_args()
    args.func(args)

if __name__ == "__main__":
    main()
