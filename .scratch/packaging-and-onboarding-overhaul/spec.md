Status: ready-for-agent

# Specification: Packaging & Onboarding Overhaul

## Primary Sources & Context References

- **Research Notes**:
  - Investigation Report: README Audit, Telegram Forum Topics Architecture, and Command Normalization
  - Investigation Report: Python Packaging, Wheel Distribution, and Installation Friction Analysis
  - Systems Audit Report: Packaging & Onboarding Overhaul Specification Review (Adversarial Second-Pass Audit)
- **Governing ADRs**:
  - [ADR-001: Standalone CLI Streaming Decoupling](file:///srv/agy-workspaces/booster/agy-telemote/DECISIONS.md#L7)
  - [ADR-002: Modular Testing Suite & CI Packaging Standard](file:///srv/agy-workspaces/booster/agy-telemote/DECISIONS.md#L25)
  - [ADR-003: Lock Gateway to 100% Single-Project Mode](file:///srv/agy-workspaces/booster/agy-telemote/DECISIONS.md#L43)
  - [ADR-004: Multi-Agent Isolation Architecture](file:///srv/agy-workspaces/booster/agy-telemote/DECISIONS.md#L71)
  - [ADR-005: Packaging Modernization, Pre-Flight Verification & Transparent Dual-Interface Paradigm](file:///srv/agy-workspaces/booster/agy-telemote/DECISIONS.md#L90)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (`Gateway`, `Topic`, `Session`, `Target Project`, `Subprocess Runner`, `Turn`, `Voice Transcriber`)

---

## Problem Statement

When attempting to install, configure, and operate `agy-telemote`, both new developers and layperson users encounter fatal friction points and silent runtime failures:

1. **Broken Packaging & Distribution**: The existing [pyproject.toml](file:///srv/agy-workspaces/booster/agy-telemote/pyproject.toml) is improperly configured for standard setuptools packaging. Modules inside `src/` lack root package directory mapping, causing wheel builds and `pip install .` to extract flat files into `site-packages` without a `src` package. Consequently, runtime imports (`from src import ...`) fail with `ModuleNotFoundError: No module named 'src'`. Additionally, database migration files (`migrations/*.sql`) and `systemd/agy-telemote@.service` are omitted from package data, causing the Gateway to fail at boot with `sqlite3.OperationalError: no such table: topics` or `FileNotFoundError` during systemd installation. Furthermore, installed packages attempting to write to `BASE_DIR / "environments"` crash with `PermissionError` in global environments.
2. **Resource Bloat on Constrained VPS**: The heavy speech-to-text dependency `faster-whisper` (>500MB) is an unconditional mandatory requirement in `pyproject.toml` and `requirements.txt`. On low-spec VPS hosts (512MB–1GB RAM), running `pip install` frequently triggers the Linux Out-Of-Memory (OOM) killer, aborting installation even when the user only desires text interaction.
3. **Silent Fail-Closed Lockout for Beginners**: The interactive provisioning wizard (`./manage.py new`) asks users for `Allowed Users (comma separated IDs)`. Non-technical users routinely enter Telegram usernames (e.g. `@johndoe`). Because [src/config.py](file:///srv/agy-workspaces/booster/agy-telemote/src/config.py) strictly parses numerical digits, non-numeric usernames are silently filtered out into an empty set. The Gateway boots silently, but rejects 100% of incoming messages without error feedback, leaving users believing the bot is fundamentally broken.
4. **Broken Systemd Provisioning & Hardcoded Paths**: [manage.py](file:///srv/agy-workspaces/booster/agy-telemote/manage.py) invokes `systemctl --user enable agy-telemote@<slug>` upon creation. However, the systemd template unit `agy-telemote@.service` is only copied to `~/.config/systemd/user/` if [install.sh](file:///srv/agy-workspaces/booster/agy-telemote/install.sh) was previously run. In a fresh clone following [README.md](file:///srv/agy-workspaces/booster/agy-telemote/README.md) Option A, `./manage.py new` immediately fails with `Unit agy-telemote@... could not be found`. Furthermore, the template hardcodes `%h/agy-telemote`, guaranteeing execution failure (`exit code 203/EXEC`) if the repository is cloned to any directory other than `~/agy-telemote`.
5. **Latent `agy` CLI Binary Failures**: Neither [install.sh](file:///srv/agy-workspaces/booster/agy-telemote/install.sh) nor [manage.py](file:///srv/agy-workspaces/booster/agy-telemote/manage.py) verifies that the Google Antigravity CLI binary (`agy`) is installed. Setup completes with a success message, but the first Turn prompt crashes with `FileNotFoundError: agy`.
6. **Concurrent Polling Conflict in Foreground Execution**: Invoking a foreground runner while the corresponding systemd background service is active causes both processes to initiate long-polling on the same token, triggering a rapid `409 Conflict: Terminated by other getUpdates request` crash loop.
7. **Misleading Documentation & Lack of Non-Systemd Support**: [README.md](file:///srv/agy-workspaces/booster/agy-telemote/README.md) advertises "Telegram DM Forum Topics" with native "New Topic" buttons in 1-on-1 private chats, which the Telegram Bot API architecturally forbids (topics only exist in Supergroups). Users in 1-on-1 DMs see no topic tabs and assume the feature is defective. Additionally, [manage.py](file:///srv/agy-workspaces/booster/agy-telemote/manage.py) provides no foreground runner command, leaving macOS, Docker, and terminal debugging users without a simple lifecycle manager.

---

## Solution

Implement an end-to-end overhaul of packaging, provisioning validation, systemd unit generation, foreground lifecycle execution, and user documentation:

1. **Modernize `pyproject.toml` Without Path Breaking Changes**:
   - Configure setuptools package finding / package directory mapping so that `src` and `manage` are cleanly packaged.
   - Include `migrations/*.sql` and `systemd/*.service` in package data to guarantee schema migrations and unit templates are bundled in all distributions.
   - Route configuration writes to `~/.config/agy-telemote/` when executing outside a git clone, preventing `site-packages` permission errors.
   - Extract `faster-whisper` into an optional dependency extra `[project.optional-dependencies] voice = ["faster-whisper>=1.0.0"]`, leaving core dependencies lightweight (<30MB) and VPS OOM-proof.
   - Register console script entry points: `agy-telemote = "src.bot:main"` and `agy-telemote-manage = "manage:main"`.
   - Preserve all existing 342 test cases in [tests/](file:///srv/agy-workspaces/booster/agy-telemote/tests/) without breaking existing import structures.
2. **Comprehensive Pre-Flight Provisioning in `manage.py new`**:
   - Add pre-flight Telegram token validation via `httpx.get(f"https://api.telegram.org/bot{token}/getMe")` using a structured `TokenValidationResult` dataclass, supporting offline/timeout fallback (`allow_offline=True`) and pattern `^\d+:[A-Za-z0-9_-]+$` to preserve backward compatibility and legacy bot tokens.
   - Validate `TELEGRAM_ALLOWED_USERS` strictly: accept positive user IDs and negative Supergroup IDs (`^-?[1-9]\d*$`), strip whitespace, deduplicate entries, and reject empty inputs or usernames with actionable guidance to retrieve numeric IDs via `@userinfobot`.
   - Add slug collision guards preventing destructive overwriting of existing or running configurations without `--overwrite`.
   - Validate and create `PROJECT_DIR` with write permission verification (`os.access(proj_path, os.W_OK)`) *before* writing configuration files to disk.
   - Add pre-flight validation verifying that the Google Antigravity CLI executable (`agy`) exists at `config.AGY_BIN` or in `$PATH`, outputting actionable installation guidance if absent.
   - Dynamically generate and install the systemd template unit `~/.config/systemd/user/agy-telemote@.service` directly from `manage.py` using `repo_dir` and `sys.executable`, with fallback built-in template constants and non-systemd graceful bypass.
3. **Add Foreground Runner Subcommand (`./manage.py run <slug>`) with Polling Mutex Guard**:
   - Provide a native foreground execution command in [manage.py](file:///srv/agy-workspaces/booster/agy-telemote/manage.py) that loads the slug's environment file and executes `src.bot` directly in the active terminal.
   - Check active systemd service status before running, aborting with exit code 1 if the service is already polling unless `--force` is passed, strictly preventing `409 Conflict` loops.
   - Explicitly inject `AGY_AGENT=<slug>` into the process environment.
   - Expose an elevated `runner` callable seam for deterministic unit test execution without terminating the test process.
4. **Rewrite & Re-Architect `README.md`**:
   - Reorder Quick Start into 3 clear tiers from simplest to advanced:
     - **Tier 1 (Beginner):** Direct Run (`python -m src.bot`) with interactive terminal logs.
     - **Tier 2 (VPS Standalone):** Automated Linux Service (`./install.sh`).
     - **Tier 3 (Advanced):** Multi-Agent Fleet Coordinator (`./manage.py`).
   - Add a mandatory **"Step 0: Prerequisites & Credentials"** walkthrough (BotFather token, User ID via `@userinfobot`, `agy --version`, and optional `ffmpeg`).
   - Accurately document the **Dual-Interface Paradigm**: 1-on-1 DM as Single Continuous Session (reset by `/new`), and Supergroup with Topics as Multi-Topic Parallel Sessions.
   - Document correct Telegram slash command names (`/grill_me`, `/teamwork`), synchronize Voice Transcriber TTL to 300s, eliminate obsolete `touch gateway.db` Docker instructions, and add a comprehensive **Troubleshooting & FAQ** section.

---

## User Stories

1. As a non-technical user setting up `agy-telemote` for the first time, I want clear instructions for obtaining my numeric Telegram User ID via `@userinfobot`, so that I do not accidentally enter my `@username` and get locked out.
2. As a user running `./manage.py new my-bot`, I want the wizard to reject non-numeric characters in the `Allowed Users` prompt with an immediate explanation, so that I cannot submit an invalid configuration that causes silent authorization failures.
3. As a user configuring a Supergroup topic bridge, I want `validate_allowed_users` to accept negative numeric chat IDs (e.g. `-1001234567890`), so that Supergroup chats are properly authorized.
4. As a user running `./manage.py new my-bot`, I want the wizard to test my Telegram Bot Token against Telegram's `getMe` endpoint, so that typos or invalid tokens are caught before service files are created.
5. As an operator in an air-gapped or network-partitioned environment, I want token validation to accept valid token syntax and emit a warning rather than hard-blocking setup when Telegram API is unreachable.
6. As an administrator provisioning agents via `./manage.py new <slug>`, I want existing configuration files to be protected against accidental overwrites, so that re-running the command does not corrupt active configurations without `--overwrite`.
7. As a user setting up an agent on a fresh git clone, I want `./manage.py new my-bot` to automatically ensure the systemd service template is installed with the exact repository path, so that `systemctl --user enable` succeeds without requiring a prior manual run of `install.sh`.
8. As a developer cloning `agy-telemote` into a custom path like `/srv/workspaces/agy-telemote`, I want the systemd unit template to use the actual repository directory and active Python interpreter, so that the service does not fail with exit code 203/EXEC.
9. As a user completing setup, I want the installer to verify that `agy` CLI is accessible, so that I am alerted immediately if Google Antigravity CLI is missing rather than encountering a crash on my first prompt.
10. As a macOS or custom Docker container user, I want to run `./manage.py run <slug>`, so that I can execute provisioned Gateway instances in the foreground without needing Linux systemd services.
11. As an operator attempting to run `./manage.py run <slug>`, I want the command to check if `agy-telemote@<slug>` is already active, so that I do not trigger duplicate Telegram polling that causes 409 Conflict errors.
12. As a VPS administrator with a low-spec 512MB RAM instance, I want `faster-whisper` to be an optional dependency (`pip install .` vs `pip install .[voice]`), so that installing `agy-telemote` does not get terminated by the Linux OOM killer.
13. As a Python developer building a wheel distribution (`pip install .`), I want the package build to include database migrations and systemd templates, so that starting the Gateway creates the necessary SQLite tables without crashing.
14. As a developer installing `agy-telemote` in an environment with existing packages, I want `agy-telemote` to provide standard CLI entry points (`agy-telemote` and `agy-telemote-manage`), so that I can invoke the tool cleanly from the shell.
15. As a beginner visiting `README.md`, I want the fastest "Direct Run" instructions presented first, so that I can verify that my bot connects and receives messages before worrying about Linux systemd services.
16. As a user interacting with the bot in a 1-on-1 private Telegram DM, I want the documentation to accurately explain that 1-on-1 DM operates as a single continuous session, so that I understand `/new` resets my conversation history rather than expecting a non-existent "New Topic" button.
17. As a user wanting parallel task tabs in Telegram, I want `README.md` to explain how to set up a private Supergroup with Topics enabled and add the bot as an admin, so that I can utilize true multi-topic sessions.
18. As a Telegram user opening the bot's command menu (`/`), I want the slash command list in `README.md` to match the exact names displayed in Telegram (`/grill_me`, `/teamwork`), so that I am not confused by hyphenated CLI command documentation.
19. As a user configuring `.env`, I want the Voice Transcriber TTL documentation to consistently state 300 seconds across all tables, code defaults, and example files, so that I know exactly when the Voice Transcriber unloads from RAM.
20. As a Docker user following `README.md`, I want the documentation and `docker-compose.yml` to omit obsolete `touch gateway.db` commands and legacy volumes, so that my container accurately stores state in `PROJECT_DIR/.gateway/state.db`.
21. As an operator encountering an issue where the bot fails to respond, I want a Troubleshooting section in `README.md` detailing common pitfalls (numeric user IDs, `ffmpeg` installation, `loginctl enable-linger`), so that I can self-diagnose and resolve problems in seconds.
22. As a contributor running tests, I want all existing 342 pytest cases in `tests/` to continue passing without errors or deprecations, so that no existing Gateway behaviors regress.

---

## Implementation Decisions

### Target Directory & Module Layout

The modifications will touch the following configuration, tooling, and documentation files:

```text
agy-telemote/
├── pyproject.toml               # Packaging configuration, optional extras [voice], scripts, package-data
├── requirements.txt             # Core lightweight dependencies (faster-whisper commented/moved to extra)
├── manage.py                    # Pre-flight validation, dynamic systemd template installer, cmd_run subcommand
├── install.sh                   # Dynamic path resolution, agy CLI pre-flight check, aligned systemd registration
├── systemd/
│   └── agy-telemote@.service    # Reference unit template (dynamic placeholders replaced during installation)
├── docker-compose.yml           # Cleaned volume mounts aligned with 100% Single-Project Mode (.gateway/)
├── README.md                    # Tiered Quick Start, Step 0 guide, Dual-interface documentation, Troubleshooting
└── tests/
    └── test_manage.py           # Updated and expanded unit tests for pre-flight validation and cmd_run
```

### Interfaces & Public Contracts

#### 1. `manage.py` CLI Extensions & Signatures

```python
from dataclasses import dataclass
import re
from typing import Callable, List, Optional, Tuple
from pathlib import Path
import httpx

TOKEN_PATTERN = re.compile(r"^\d+:[A-Za-z0-9_-]+$")
ALLOWED_USER_TOKEN_REGEX = re.compile(r"^-?[1-9]\d*$")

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
    """Validate Telegram Bot token format and verify against Telegram getMe API.
    
    Format Check: Must match ^\d+:[A-Za-z0-9_-]+$. Rejects whitespace and malformed strings.
    Online Check: Queries https://api.telegram.org/bot<token>/getMe.
    - HTTP 200: Returns TokenValidationResult(True, bot_username=username, is_verified_online=True)
    - HTTP 401/404: Returns TokenValidationResult(False, error="Telegram rejected token: Unauthorized")
    - Network Timeout/Error:
      - If allow_offline is True: Returns TokenValidationResult(True, warning="Network unreachable. Accepted offline.", is_verified_online=False)
      - If allow_offline is False: Returns TokenValidationResult(False, error="Network error during token verification.")
    """

def validate_allowed_users(raw_input: str) -> Tuple[bool, List[int], str]:
    """Validate comma-separated Telegram User or Supergroup Chat IDs.
    
    - Rejects empty input sets with explicit error:
      'Error: Allowed users cannot be empty. Specify at least one numeric Telegram ID.'
    - Strips whitespace from tokens and filters trailing commas.
    - Matches tokens against ^-?[1-9]\d*$ (accepting positive user IDs and negative Supergroup IDs).
    - Rejects non-numeric tokens (e.g. '@username') with helpful error:
      "Error: '{token}' is not a valid numeric Telegram ID. Use @userinfobot to obtain your numeric ID."
    - Deduplicates IDs while preserving order.
    Returns (True, parsed_ids, "") or (False, [], error_message).
    """

def verify_agy_binary(agy_bin_path: Optional[str] = None) -> Tuple[bool, str]:
    """Check if Google Antigravity CLI binary exists and is executable.
    
    Checks specified path, then config.AGY_BIN, then system PATH via shutil.which('agy').
    """

def is_systemd_available() -> bool:
    """Check if systemctl binary exists and user bus is functional."""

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
    """

def get_default_env_dir() -> Path:
    """Determine writable configuration directory.
    
    If running within a repository clone containing 'environments/', returns that path.
    Otherwise (e.g. installed package), falls back to USER_HOME_DIR / '.config' / 'agy-telemote'.
    """

def cmd_run(args, runner: Optional[Callable] = None) -> int:
    """Foreground runner subcommand executing a Gateway instance directly in the active terminal.
    
    1. Validates slug.
    2. Resolves configuration file from environments/ or ~/.config/agy-telemote/.
    3. Active Service Collision Check:
       If not getattr(args, 'force', False) and get_service_status(args.slug) == 'active':
           print(f"Error: Systemd service 'agy-telemote@{args.slug}' is already active.")
           print("Stop the background service first ('./manage.py stop <slug>') or pass '--force'.")
           return 1
    4. Prepares process environment:
       env = os.environ.copy()
       env["AGY_AGENT"] = args.slug
    5. Dispatches execution:
       execute = runner or os.execvpe
       execute(sys.executable, [sys.executable, "-m", "src.bot", "--env", str(env_file)], env)
       return 0
```

#### 2. `pyproject.toml` Specification

```toml
[build-system]
requires = ["setuptools>=77.0.0"]
build-backend = "setuptools.build_meta"

[project]
name = "agy-telemote"
version = "1.0.0"
description = "Antigravity Telemote: Native Telegram Forum Topics bridge and remote control for Google Antigravity Agent"
readme = "README.md"
requires-python = ">=3.10"
license = "MIT"
license-files = ["LICENSE*"]
authors = [{ name = "satriyabajuhitam" }]
dependencies = [
    "aiosqlite>=0.20.0",
    "httpx>=0.27.0",
    "psutil>=5.9.0",
    "python-dotenv>=1.0.0",
    "python-telegram-bot>=21.0, <23.0",
    "PyYAML>=6.0",
]

[project.optional-dependencies]
voice = [
    "faster-whisper>=1.0.0",
]
dev = [
    "pytest>=8.0.0",
    "pytest-asyncio>=0.23.0",
    "ruff>=0.4.0",
]

[project.scripts]
agy-telemote = "src.bot:main"
agy-telemote-manage = "manage:main"

[tool.setuptools]
py-modules = ["manage"]

[tool.setuptools.packages.find]
where = ["."]
include = ["src*", "migrations*"]

[tool.setuptools.package-data]
migrations = ["*.sql"]
src = ["../systemd/*.service"]
```

#### 3. `install.sh` Updates & Dynamic Path Resolution

```bash
# Verify Google Antigravity CLI binary
AGY_BIN_PATH="${AGY_BIN:-$HOME/.local/bin/agy}"
if [ ! -x "$AGY_BIN_PATH" ] && ! command -v agy &>/dev/null; then
    echo "⚠️  Peringatan: Antigravity CLI ('agy') tidak ditemukan di $AGY_BIN_PATH atau \$PATH."
    echo "   Pastikan Google Antigravity CLI telah terpasang sebelum memulai bot."
fi

# Dynamic Systemd Template Generation
REPO_DIR="$(pwd)"
PYTHON_BIN="$(pwd)/.venv/bin/python"
mkdir -p systemd
cat > systemd/agy-telemote@.service <<EOF
[Unit]
Description=Antigravity Telemote Gateway - Agent: %I
After=network.target

[Service]
Type=simple
WorkingDirectory=${REPO_DIR}
Environment=AGY_AGENT=%I
EnvironmentFile=-%h/.config/agy-telemote/%I.env
EnvironmentFile=-${REPO_DIR}/environments/%I.env
ExecStart=${PYTHON_BIN} -m src.bot
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
EOF
```

#### 4. `docker-compose.yml` Cleaned Volume Alignment

```yaml
version: "3.8"

services:
  agy-telemote:
    build:
      context: .
      dockerfile: Dockerfile
    container_name: agy-telemote
    restart: unless-stopped
    env_file:
      - .env
    volumes:
      # Antigravity CLI binary and brain mounts
      - ${HOME}/.local/bin/agy:/home/agyuser/.local/bin/agy:ro
      - ${HOME}/.gemini:/home/agyuser/.gemini
      # Target Project directory: state.db & uploads encapsulated in .gateway/
      - ${PROJECT_DIR:-/srv/agy-workspaces/default}:${PROJECT_DIR:-/srv/agy-workspaces/default}
    environment:
      - HOME=/home/agyuser
      - PYTHONUNBUFFERED=1
```

### Architectural Invariants & Prohibitions (What NOT to Do)

- **DO NOT Refactor `src/` to `src/agy_telemote/` in this Milestone**: Moving package directories breaks all 342 existing tests and requires updating imports across every single source and test file. Retain `src/` layout while configuring setuptools packaging so tests remain completely stable.
- **DO NOT Make `faster-whisper` a Mandatory Core Dependency**: The speech-to-text model must remain strictly an optional extra (`[voice]`). `src/stt.py` already implements lazy importing (`from faster_whisper import WhisperModel` inside `load_model()`); keeping it optional prevents OOM kills on 512MB VPS setups.
- **DO NOT Hardcode User Paths in Systemd Templates**: Never hardcode `%h/agy-telemote` or absolute `/home/...` paths in `systemd/agy-telemote@.service`. Paths must be injected dynamically from `Path(__file__).resolve().parent` during installation.
- **DO NOT Silently Filter Invalid Allowed Users**: Never ignore invalid non-numeric usernames during setup. An immediate validation error must be displayed with explicit instructions to use `@userinfobot`.
- **DO NOT Promise Telegram Topics in 1-on-1 Private DMs**: Documentation must strictly distinguish between 1-on-1 DM single-session mode and Supergroup multi-topic mode to avoid false user expectations.

### Data Models & Storage Schemas

- **State Database**: The SQLite schema in `PROJECT_DIR/.gateway/state.db` remains governed by migrations in `migrations/001_initial.sql` and `migrations/002_add_last_synced_step.sql`. Packaging must guarantee these SQL files are bundled in all distributions.
- **Environment Schema**: `environments/<slug>.env` continues to store per-instance configurations (`TELEGRAM_BOT_TOKEN`, `PROJECT_DIR`, `TELEGRAM_ALLOWED_USERS`, `DEFAULT_MODEL`, `ENABLE_VOICE`, `LOG_LEVEL`, `AGY_BIN`).

### Security & Validation Rules

- **Fail-Closed Authorization**: The security boundary defined in [src/config.py](file:///srv/agy-workspaces/booster/agy-telemote/src/config.py) and [src/auth.py](file:///srv/agy-workspaces/booster/agy-telemote/src/auth.py) is preserved. Non-whitelisted users are rejected immediately.
- **Credential Protection**: Telegram bot tokens passed to `validate_token` are transmitted solely to `https://api.telegram.org` over TLS. Tokens are never logged to console, disk, or git history.
- **Transactional Provisioning & Slug Collision Guard**:
  1. `cmd_new` checks if the target configuration file already exists in `environments/` or `~/.config/agy-telemote/`.
     - If it exists and `--overwrite` is not passed: aborts with `Error: Agent configuration for '{slug}' already exists. Use --overwrite to replace.`
     - If the agent service is currently running: aborts with `Error: Cannot overwrite active agent '{slug}'. Stop the service first.`
  2. Target directory validation and `ensure_gateway_directory(proj_path)` execution MUST occur BEFORE writing the `.env` file. If directory initialization fails, no configuration files are written to disk.
- **Target Project Directory Validation & Permission Checks**:
  1. `PROJECT_DIR` is resolved to an absolute path.
  2. If the directory does not exist:
     - In interactive mode: prompts `Target Project directory does not exist. Create it? [Y/n]`.
     - In non-interactive mode: automatically creates the directory if `--create-project-dir` is specified; otherwise fails with exit code 1.
  3. Verifies write permissions via `os.access(proj_path, os.W_OK)`. If write access is denied, aborts with:
     `Error: Target Project directory '{proj_path}' is not writable.` before creating configuration files.

---

## Testing Decisions

### The Seam

Testing will be conducted at three explicit architectural seams:
1. **Public CLI Seam (`manage.py`)**: Exercise `manage.py` argument parsing, input validation logic, pre-flight checks, and subcommand dispatching (`new`, `run`, `list`, `status`, etc.).
2. **Packaging Build Seam (`pyproject.toml`)**: Verify that `pip install -e .` and wheel builds generate valid metadata, package migration files, and register console scripts.
3. **Core Engine Seam (`tests/`)**: Execute the entire automated pytest suite to ensure zero regressions in turn streaming, process isolation, intake, and markdown repair.

### Modules Under Test

- `manage.py`: Test `validate_token`, `validate_allowed_users`, `verify_agy_binary`, `ensure_systemd_template`, and `cmd_run`.
- `src.config`: Verify that `ENABLE_VOICE=False` or missing `faster-whisper` does not crash module initialization.
- `install.sh`: Verify bash syntax and dynamic path resolution.

### Behavioral Invariants

- All 342 existing unit and integration tests in `tests/` pass synchronously (`.venv/bin/pytest`).
- `validate_allowed_users("12345, 67890")` returns `(True, [12345, 67890], "")`.
- `validate_allowed_users("")` returns `(False, [], "Error: Allowed users cannot be empty...")`.
- `validate_allowed_users("123, -100456")` returns `(True, [123, -100456], "")` (supporting supergroup IDs).
- `validate_allowed_users("12345, @username")` returns `(False, [], "Error: '@username' is not a valid numeric Telegram ID...")`.
- `validate_token("123:ABC")` format passes without breaking existing tests.
- `validate_token` under simulated `httpx.TimeoutException` returns `TokenValidationResult(is_valid=True, warning="...", is_verified_online=False)` without raising unhandled exceptions.
- `verify_agy_binary("/nonexistent/bin/agy")` returns `(False, "Google Antigravity CLI binary 'agy' not found...")`.
- `cmd_run` rejects invocation when the target service is already active, returning exit code 1 unless `--force` is passed.
- `cmd_run` forwards `runner` callable seam and sets `os.environ["AGY_AGENT"]`.
- `cmd_new` rejects overwriting an existing agent slug unless `--overwrite` is provided.
- `ensure_systemd_template` safely returns `None` and skips daemon-reload when systemd user bus is unavailable.
- Wheel packaging test builds `.whl` and verifies that `manage.py`, `migrations/*.sql`, and `src/` modules exist in the archive.
- Linter checks (`.venv/bin/ruff check .`) pass with zero errors.

### Prior Art

- Existing unit tests in [tests/test_manage.py](file:///srv/agy-workspaces/booster/agy-telemote/tests/test_manage.py) test mocked systemctl calls and config generation.
- Existing tests in [tests/test_config.py](file:///srv/agy-workspaces/booster/agy-telemote/tests/test_config.py) validate `.env` parsing and fallback logic.

---

## Out of Scope

- **Package Namespace Migration**: Moving `src/*.py` to `src/agy_telemote/*.py` is explicitly deferred to avoid touching 342 test files and disrupting active deployments.
- **Web UI Management Dashboard**: Managing fleet bots via a web browser or GUI is outside the scope of this CLI gateway.
- **Custom Non-Systemd Process Supervisor**: Implementing a custom process supervisor for Linux is out of scope; systemd remains the primary Linux service manager, with `./manage.py run` serving foreground execution.

---

## Further Notes

- Once this specification is approved, tickets will be generated via `/to-tickets` mapping directly to the implementation components defined above.
- Downstream implementation must follow test-driven development (TDD), verifying each pre-flight validator with deterministic pytest cases before updating the CLI scripts.
