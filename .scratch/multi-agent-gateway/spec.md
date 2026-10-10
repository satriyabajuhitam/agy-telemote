Status: ready-for-agent

# Specification: Multi-Agent Isolation Architecture & Colocated Gateway State

## Primary Sources & Context References

- **Governing ADRs**:
  - [ADR-0001: Standalone CLI Streaming Decoupling](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0001-standalone-cli-streaming-decoupling.md)
  - [ADR-0002: Modular Testing Suite & CI Packaging Standard](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0002-modular-testing-suite-and-ci-packaging.md)
  - [ADR-0003: Lock Gateway to 100% Single-Project Mode](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0003-lock-gateway-to-single-project-mode.md)
  - [ADR-0004: Multi-Agent Isolation Architecture (Dedicated Gateways, Colocated State in `.gateway/`, and Passive Soul-Awareness)](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0004-multi-agent-colocated-state-and-passive-soul-awareness.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md)

## Problem Statement

Users deploying `agy-telemote` across arbitrary teams of autonomous AI agents face significant operational friction and architectural limitations:
1. **Single-Instance Collision**: The gateway historically defaulted to a single repository-level database (`gateway.db`) and a root-level `uploads/` folder. Running multiple instances for different agents concurrently causes database lock contention, cross-talk between session IDs, and poll conflict errors (`Conflict: terminated by other getUpdates request`).
2. **Polluted Target Projects**: Placing `uploads/` directly in the project root litters user codebases with uploaded binaries and images, requiring per-folder `.gitignore` maintenance.
3. **Persona Blindness**: The gateway treats all sessions uniformly, offering no visibility into specialized agent personalities, archetypes, or standing directives established via `SOUL.md` or `AGENTS.md`.
4. **Manual Provisioning Overhead**: Launching a new agent requires manual environment variable replication, manual database instantiation, and complex manual systemd configuration.
5. **Memory Bloat on VPS/WSL**: Running multiple background gateway daemons concurrently with faster-whisper loaded wastes significant RAM, with each process holding unnecessary speech-to-text model weights.

## Solution

Transform `agy-telemote` into a generic, parameterized multi-instance gateway platform:
1. **Parameterized Gateway Execution**: Enable running independent, dedicated gateway daemons per agent (`agy-telemote@<agent-slug>`), each configured via isolated environment definitions (`~/.config/agy-telemote/<agent>.env` with fallback to `environments/<agent>.env`) and distinct Telegram Bot tokens.
2. **Colocated Encapsulated State (`.gateway/`)**: Anchor each gateway's runtime state directly inside its Target Project under a hidden `.gateway/` directory:
   - State Database: `PROJECT_DIR/.gateway/state.db`
   - Upload Storage: `PROJECT_DIR/.gateway/uploads/`
   - Automatic Git Safeguard: Auto-inject `.gateway/` into `PROJECT_DIR/.gitignore` upon initialization.
   - Backward-Compatible Silent Migration: Auto-relocate legacy root `uploads/` and root `gateway.db` to `.gateway/` on startup.
3. **Passive Soul-Awareness Engine**: A dedicated metadata parser (`src/identity.py`) that inspects the Target Project on-demand for agent identity without modifying prompts or importing external memory plugins:
   - Priority 1: `PROJECT_DIR/.agents/identity/SOUL.md` (extracting name and archetype).
   - Priority 2: `PROJECT_DIR/AGENTS.md` (extracting header title/identity).
   - Priority 3: Target Project directory basename fallback.
   - Surfaces identity dynamically in `/start`, `/status`, and session welcome notices.
4. **Interactive Provisioning CLI (`manage.py`)**: A lightweight CLI tool allowing users to scaffold, inspect, and manage agents in seconds:
   - `manage.py new <agent-slug>`: Interactive wizard collecting token, Target Project path, user ID whitelist, and default model tier. The `<agent-slug>` is strictly validated against the regex `^[a-zA-Z0-9_-]+$` to guarantee safe paths and prevent shell injection. Sets up configuration, verifies directories, and installs systemd units.
   - `manage.py status`: Overview of configured agents, systemd unit statuses, and target project paths.
   - `manage.py start|stop|restart <agent-slug>`: Systemd user unit management shortcuts.
5. **Resource & Audio Efficiency Controls**:
   - Add `ENABLE_VOICE=true/false` toggle to disable the Voice Transcriber entirely for text-only agents.
   - Reduce default Voice Transcriber idle watchdog TTL from 1200s (20 mins) to 300s (5 mins) to promptly reclaim RAM on low-resource VPS/WSL hosts.


## User Stories

1. As a systems engineer, I want to deploy multiple dedicated agent bots with distinct Telegram tokens, so that each agent has its own private chat, avatar, and independent rate limits.
2. As a systems engineer, I want each agent's conversation database to live at `PROJECT_DIR/.gateway/state.db`, so that moving or backing up a project directory preserves its entire session state.
3. As a systems engineer, I want user uploads to be stored at `PROJECT_DIR/.gateway/uploads/`, so that the root of my Target Project remains uncluttered by uploaded assets.
4. As a systems engineer, I want the gateway to automatically ensure `.gateway/` is listed in `PROJECT_DIR/.gitignore`, so that private session databases and upload files are never accidentally committed to git.
5. As an existing user upgrading an older gateway deployment, I want legacy files in `PROJECT_DIR/uploads/` to be automatically relocated into `PROJECT_DIR/.gateway/uploads/` on first startup, so that no historical files are lost.
6. As a user chatting with an agent on Telegram, I want the `/start` greeting to display the agent's specific persona name and archetype from `.agents/identity/SOUL.md`, so that I immediately know which specialist I am communicating with.
7. As a user chatting with an agent, I want the `/status` command to show the active Agent Profile details alongside system resources, so that I can inspect who is running in the current thread.
8. As a developer editing `SOUL.md` or `AGENTS.md`, I want persona changes to be reflected immediately in Telegram without restarting the systemd service, so that iterative prompt engineering is frictionless.
9. As a developer without `agy-memory` installed, I want the gateway to cleanly fall back to `AGENTS.md` or the directory name, so that `agy-memory` is never a hard dependency.
10. As a system administrator on a VPS or WSL host, I want to manage agents using standard systemd template units (`systemctl --user start agy-telemote@<agent>`), so that agents automatically restart on reboot or failure.
11. As a developer configuring agents locally, I want the gateway to discover config files at `~/.config/agy-telemote/<agent>.env` and fall back to `environments/<agent>.env`, so that both production and development directory layouts are supported.
12. As a developer onboarding a new agent role, I want to run `python manage.py new <agent-name>` and follow an interactive prompt, so that I don't have to manually format environment files or systemd service configurations.
13. As a user running text-only agent bots, I want to set `ENABLE_VOICE=false` in the agent's env file, so that faster-whisper and its heavy dependencies are never loaded into memory.
14. As a user operating on a 1GB/2GB VPS, I want the STT idle watchdog to release model memory after 5 minutes of inactivity, so that RAM is freed quickly after voice note transcriptions.
15. As a user sending voice notes to an agent with `ENABLE_VOICE=false`, I want the bot to reply with a polite message indicating voice notes are disabled for this agent, so that I understand why the audio was not processed.
16. As a user using native Telegram Forum Topics in DM, I want `/new [title]` and native topic creation to create threads bound to the current agent's Target Project, so that task isolation is maintained per thread.
17. As an administrator running `python manage.py status`, I want to see a table listing all configured agents, their active Target Project paths, their Telegram token mask, and their systemd service status, so that I can audit my fleet at a glance.
18. As a developer, I want the Subprocess Runner (`agy`) to receive unaltered user prompts, so that native Antigravity CLI context resolution and skill loading remain pristine.

## Implementation Decisions

### Target Directory & Module Layout

```
agy-telemote/
├── CONTEXT.md                               # Domain glossary (updated with Agent Profile & State Database)
├── DECISIONS.md                             # Architectural decisions (ADR-001 through ADR-004)
├── manage.py                                # CLI management entrypoint for agent provisioning & status
├── systemd/
│   └── agy-telemote@.service               # Systemd user template unit definition
├── environments/                            # Default directory for development agent env files
│   ├── .gitignore                           # Gitignores all *.env files except .gitkeep
│   └── example.env                          # Documented environment template
├── docs/
│   └── adr/
│       ├── 0001-standalone-cli-streaming-decoupling.md
│       ├── 0002-modular-testing-suite-and-ci-packaging.md
│       ├── 0003-lock-gateway-to-single-project-mode.md
│       └── 0004-multi-agent-colocated-state-and-passive-soul-awareness.md
├── src/
│   ├── __init__.py
│   ├── agentapi.py                          # Subprocess Runner execution & streaming decoder
│   ├── auth.py                              # Fail-closed Telegram user ID check
│   ├── bot.py                               # Application initialization & update dispatcher
│   ├── config.py                            # Environment resolution, path derivation, and defaults
│   ├── db.py                                # SQLite storage layer & schema migrations
│   ├── formatting.py                        # Telegram HTML parser, tag balancer, table formatter
│   ├── identity.py                          # Passive Soul-Awareness parser (NEW)
│   ├── projects.py                          # Antigravity project ID resolution & caching
│   ├── stt.py                               # Voice Transcriber service & idle watchdog
│   ├── tasks.py                             # Topic Queue FIFO scheduler & concurrency semaphore
│   ├── turn_runner.py                       # Turn lifecycle engine & ProgressSink protocol
│   ├── workspace_hook.py                    # Decoupled workspace capability hook
│   └── handlers/
│       ├── __init__.py
│       ├── commands.py                      # Telegram slash command handlers (/start, /status, etc.)
│       ├── messages.py                      # Message router (text, voice, photo, doc)
│       └── topics.py                        # Forum topic lifecycle handlers
└── tests/
    ├── conftest.py                          # Shared test fixtures & in-memory progress sinks
    ├── test_identity.py                     # Unit tests for passive soul parsing (NEW)
    ├── test_manage.py                       # Tests for CLI management utility (NEW)
    ├── test_config.py                       # Tests for multi-env resolution & paths
    ├── test_db.py                           # Tests for colocated .gateway/state.db
    ├── test_messages.py                     # Tests for .gateway/uploads & auto-gitignore
    └── ... (existing test files preserved)
```

### Interfaces & Public Contracts

#### 1. Identity Parser (`src/identity.py`)

```python
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

@dataclass(frozen=True)
class AgentProfile:
    name: str
    archetype: Optional[str]
    source: str  # "soul", "agents_md", or "directory"
    description: Optional[str] = None

def parse_agent_profile(target_project: Path | str) -> AgentProfile:
    """
    Passively parses the agent's identity from the Target Project.
    Inspection order:
    1. <target_project>/.agents/identity/SOUL.md
       - Parses '# Identity & Archetype' or frontmatter
       - Extracts persona title / archetype description
    2. <target_project>/AGENTS.md
       - Parses primary H1 heading and introductory line
    3. Target project directory name fallback (e.g. 'content-creator' -> 'Content Creator')
    
    Returns AgentProfile with resolved metadata. Never raises exceptions.
    """
```

#### 2. Configuration Resolution (`src/config.py`)

```python
# Environment discovery priority:
# 1. Explicit --env flag or AGY_ENV_FILE environment variable
# 2. ~/.config/agy-telemote/<AGY_AGENT>.env (if AGY_AGENT is set)
# 3. BASE_DIR / "environments" / f"{AGY_AGENT}.env" (if AGY_AGENT is set)
# 4. BASE_DIR / ".env" (legacy / standalone fallback)

# Storage paths:
GATEWAY_DIR: Path = PROJECT_DIR / ".gateway"
DB_PATH: Path = Path(os.getenv("DB_PATH", str(GATEWAY_DIR / "state.db")))
UPLOADS_DIR: Path = GATEWAY_DIR / "uploads"

# Voice toggle:
ENABLE_VOICE: bool = os.getenv("ENABLE_VOICE", "true").strip().lower() in ("true", "1", "yes")
STT_IDLE_TTL: int = int(os.getenv("STT_IDLE_TTL", "300"))  # Default lowered from 1200 to 300
```

#### 3. Automatic Migration & Git Safeguards (`src/db.py` & `src/bot.py`)

- `ensure_gateway_directory(project_dir: Path) -> tuple[Path, Path]`:
  - Creates `project_dir / ".gateway"` and `project_dir / ".gateway" / "uploads"` with `mode=0o700`.
  - Appends `.gateway/` and `uploads/` to `project_dir / ".gitignore"` if not already present.
  - Acquires an exclusive filesystem lock (e.g. `project_dir / ".gateway" / ".migration.lock"`) before proceeding with legacy data migration to prevent concurrent corruption.
  - Checks if `project_dir / "uploads"` exists with files: moves files to `project_dir / ".gateway" / "uploads"` and logs migration notice.
  - Checks if legacy `BASE_DIR / "gateway.db"` exists and `project_dir / ".gateway" / "state.db"` does not: migrates/copies the database over safely.
  - Releases the migration lock.

#### 4. Systemd User Template (`systemd/agy-telemote@.service`)

```ini
[Unit]
Description=Antigravity Telemote Gateway - Agent: %I
After=network.target

[Service]
Type=simple
WorkingDirectory=%h/agy-telemote
Environment=AGY_AGENT=%I
EnvironmentFile=-%h/.config/agy-telemote/%I.env
EnvironmentFile=-%h/agy-telemote/environments/%I.env
ExecStart=%h/agy-telemote/.venv/bin/python -m src.bot
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
```

#### 5. Provisioning CLI (`manage.py`)

```bash
# Create and start a new agent
python manage.py new <agent-name>

# List all configured agents and their status
python manage.py list

# Control agent service lifecycle
python manage.py start <agent-name>
python manage.py stop <agent-name>
python manage.py restart <agent-name>
python manage.py logs <agent-name>
```

### Architectural Invariants & Prohibitions (What NOT to do)

1. **NO Direct Import of `agy-memory`**: The gateway MUST NOT import `agy_memory` or depend on its runtime packages. Identity inspection is strictly performed by reading local markdown files (`SOUL.md` / `AGENTS.md`) using standard library string/regex parsing.
2. **NO Prompt Alteration**: The gateway MUST NOT inject, prefix, or alter user prompts with soul metadata. Antigravity CLI (`agy`) natively inspects the project directory and loads its own system instructions.
3. **NO Global State Contention**: Gateways MUST NOT share database files or process instances. Every agent runs with its own SQLite database in `.gateway/state.db` and its own Telegram Bot token.
4. **NO Hardcoded Persona Identifiers**: The codebase MUST NOT contain hardcoded agent names like `content-creator` or `researcher`. All persona resolution is dynamic and parameterized.
5. **NO Unshielded Workspace Litter**: The gateway MUST NOT write temporary files, logs, or uploads directly to the project root. All runtime artifacts live under `.gateway/`.

### Data Models & Storage Schemas

SQLite database schema (`PROJECT_DIR/.gateway/state.db`) preserves the proven `topics` table from migrations `001` and `002`:

```sql
CREATE TABLE IF NOT EXISTS topics (
    thread_id INTEGER PRIMARY KEY,
    chat_id INTEGER NOT NULL,
    topic_name TEXT NOT NULL,
    workspace_path TEXT NOT NULL,
    conversation_id TEXT,
    model TEXT DEFAULT 'flash',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    last_synced_step_index INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_topics_chat_id ON topics(chat_id);
```

### Security & Validation Rules

1. **Token Protection**: Bot tokens are read exclusively from environment files with file permissions `0600`. Tokens are masked (`***...***`) in logs, CLI outputs, and status commands.
2. **Path Traversal Guard**: Document and photo download handlers strictly validate that target file paths reside within `PROJECT_DIR/.gateway/uploads/` by first calling `Path.resolve(strict=True)` to expand symlinks, and then checking `is_relative_to(resolved_upload_dir)`. Any attempt to escape via `..`, absolute paths, or symlink manipulation is rejected with a warning.
3. **Fail-Closed User Whitelist**: Incoming messages from users not listed in `TELEGRAM_ALLOWED_USERS` are dropped immediately before any processing or database writes occur.

## Testing Decisions

### The Seam

All tests exercise the system through high-level functional seams:
1. **Identity Seam**: `parse_agent_profile(path)` evaluated against sample target project directories containing various combinations of `SOUL.md`, `AGENTS.md`, or bare folders.
2. **Configuration Seam**: `src.config` module import and environment resolution evaluated under temporary env files and varying `AGY_AGENT` values.
3. **Migration & Storage Seam**: `ensure_gateway_directory()` evaluated against mock projects with legacy `uploads/` directories and missing `.gitignore` files.
4. **Turn Execution Seam**: `TurnRunner` evaluated with `InMemoryProgressSink` to verify that identity metadata surfaces in status sinks without altering CLI invocation arguments.
5. **CLI Seam**: `manage.py` argument parser and subcommands tested via `subprocess` or programmatic runner with mocked systemctl calls.
6. **Voice Transcriber Watchdog Seam**: Idle expiration is evaluated using a mocked asyncio clock or explicit time dependency injection, guaranteeing deterministic tests with zero arbitrary `asyncio.sleep()` delays.

### Modules Under Test

- `src/identity.py`
- `src/config.py`
- `src/db.py`
- `src/handlers/commands.py`
- `src/handlers/messages.py`
- `src/stt.py`
- `manage.py`

### Behavioral Invariants

- If `PROJECT_DIR/.agents/identity/SOUL.md` has `# Identity & Archetype\nContent Lead`, `parse_agent_profile` returns `name="Content Lead"`.
- If no identity files exist, `parse_agent_profile` returns the folder name title-cased with `source="directory"`.
- Running `ensure_gateway_directory` on a project creates `.gateway/state.db` and ensures `.gateway/` is present in `.gitignore`.
- If `ENABLE_VOICE=false`, voice messages receive an informative rejection notice without attempting to download audio or import faster-whisper.
- Full pytest test suite (`pytest`) continues to pass 100% of tests with zero regressions.
- Linter (`ruff check .`) passes with zero violations.

### Prior Art

- Existing test suite in `tests/test_config.py`, `tests/test_db.py`, `tests/test_messages.py`, and `tests/test_turn_runner.py` established clean async pytest fixtures and in-memory mock patterns.

## Out of Scope

1. **Multi-Agent Telegram Group Routing**: Routing multiple agents inside a single shared group chat using `@mentions` is deferred. Interacting with agents occurs via dedicated 1-on-1 private chats with Forum Topics.
2. **Inter-Agent Direct Messaging Gateway**: Peer-to-peer message passing between separate gateway instances over Telegram is deferred. Handoffs are coordinated by the human user or via Antigravity's native subagent tools.
3. **Web-Based Management Dashboard**: A browser UI for managing agent bots is excluded. Management is handled via CLI (`manage.py`) and standard Linux systemd tools.
4. **Custom Voice Transcriber Models Beyond faster-whisper**: Fine-tuned or alternative audio transcription engines remain outside this scope.

## Further Notes

- **Migration Path for Users**:
  Existing single-project users running `agy-telemote` directly from `.env` will experience seamless zero-downtime operation. The config loader falls back to `.env` if no `AGY_AGENT` is specified, and the automatic migration relocates existing data into `.gateway/` on boot without requiring manual file reorganization.
