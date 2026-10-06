#!/usr/bin/env python3
import argparse
import re
import subprocess
import sys
from pathlib import Path

# Ensure src is importable
sys.path.insert(0, str(Path(__file__).resolve().parent))
from src.db import ensure_gateway_directory
from src.config import BASE_DIR, USER_HOME_DIR
import dotenv

SLUG_REGEX = re.compile(r"^[a-zA-Z0-9_-]+$")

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

    # Save to environments/<slug>.env
    env_dir = BASE_DIR / "environments"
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
