# Architecture Decision Records (ADR) - `agy-telemote`

This document records the architectural decisions made in `agy-telemote`. Canonical individual records live in [docs/adr/](file:///srv/agy-workspaces/agy-telemote/docs/adr).

---

## ADR-001: Standalone CLI Streaming Decoupling (Replacing Language Server Remote Control Polling)

### Context
Historically, the gateway attempted to connect to Antigravity via an internal Language Server HTTP/2 daemon by scanning `/proc` and logs for CSRF tokens and ephemeral ports. This introduced several production vulnerabilities:
- High fragility: Ephemeral port shifts and missing `/proc` access in containerized environments broke communication.
- Self-mutating `.env`: Writing discovered CSRF tokens back into `.env` created race conditions and file system mutation hazards.
- Daemon collisions: Direct RPC interaction could collide with active IDE sessions.

### Decision
Decouple completely from internal Language Server HTTP/2 polling. Spawns isolated `agy` CLI subprocesses (`agy -p ... --output-format stream-json --dangerously-skip-permissions`) with Linux process isolation (`PR_SET_PDEATHSIG` process group termination).

### Consequences
- **Positive:** Zero port collisions, robust process lifecycle, runs reliably inside or outside containers.
- **Positive:** Removed `src/discovery.py` and self-mutating `.env` logic.
- **Negative:** Interactive multi-choice questions are auto-skipped via `--dangerously-skip-permissions` instead of bi-directional RPC prompts.

---

## ADR-002: Modular Testing Suite & CI Packaging Standard

### Context
All previous verifications were standalone scripts placed in `scratch/` which was gitignored. New contributors had zero tracked tests, no linting standards, and no CI pipeline on GitHub.

### Decision
1. Standardize on `pytest` and `pytest-asyncio` located in `tests/`.
2. Adopt `ruff` for code quality checks.
3. Add `pyproject.toml` with `setuptools` build system and standard dependency metadata.
4. Establish GitHub Actions CI matrix (`.github/workflows/ci.yml`) for Python 3.10, 3.11, and 3.12.
5. Provide multi-stage `Dockerfile` and `docker-compose.yml` for containerized deployments.

### Consequences
- Continuous verification on every pull request.
- Seamless onboarding for external contributors receiving access to the GitHub repository.

---

## ADR-003: Lock Gateway to 100% Single-Project Mode

### Context
The initial design of `agy-telemote` allowed dynamic multi-workspace management where each Telegram forum topic could be bound to an arbitrary filesystem directory via `/create` or `/bind`. In practice and production deployments, this introduced significant UX friction and operational risks:
- High user friction: Users had to manually run `/create` or `/bind` for each new topic; topics created natively in Telegram DM defaulted to an unbound ("No Project") state where file operations and CLI executions lacked clear boundaries.
- Security and validation risks: Dynamic path binding introduced potential path traversal concerns and risk of accessing unintended host directories.
- Unnecessary disk I/O: Dynamic workspace resolution read and parsed `~/.gemini/config/projects/*.json` on every CLI subprocess invocation.
- Deployment mismatch: Real-world gateway deployments (VPS or containers) are typically provisioned to monitor or assist with a specific codebase rather than arbitrary fluctuating directories.

### Decision
Lock `agy-telemote` strictly into **100% Single-Project Mode** anchored to a single target directory configured via `PROJECT_DIR`:
1. **Single Source of Truth (`PROJECT_DIR`)**: Defined in `src/config.py` loaded from `.env` (with safe fallback to `~/agy-workspaces/default`). Obsolete variables like `DEFAULT_WORKSPACE_ROOT` and `NO_PROJECT_ID` are fully retired.
2. **Automatic Startup Migration**: During bot initialization (`post_init`), `src/db.py` executes `sync_all_topics_workspace()` to ensure all registered topics in SQLite point directly to `PROJECT_DIR`.
3. **In-Memory Project ID Caching**: `src/projects.py` caches the resolved Antigravity Project ID in memory (`_PROJECT_ID_CACHE`), avoiding repetitive filesystem JSON scans.
4. **Subprocess Execution Lock**: `src/agentapi.py` forces `working_dir = str(config.PROJECT_DIR)` and sets `ANTIGRAVITY_PROJECT_ID` for all CLI calls with `--add-dir` and `--project` flags.
5. **Threaded Project Sessions**: Telegram forum topics (created via `/new [title]` or Telegram's native New Topic button) now represent individual task threads or conversation branches within the single project.
6. **Centralized Uploads with Git Safeguards**: All uploaded documents and photos are stored directly in `PROJECT_DIR/uploads/`, protected by an automatically generated `.gitignore` (`*\n!.gitignore`).
7. **Cleaned Command Surface**: Multi-workspace commands (`/create`, `/bind`, `/list`) are removed from the Telegram menu and replaced with informative stubs. `/new` defaults to creating a topic for `PROJECT_DIR`, and `/status` is expanded to display comprehensive project, session, hardware (CPU/RAM/Disk), and STT memory metrics.

### Consequences
- **Positive:** Zero setup friction for end users — every topic is immediately ready for coding tasks on the project without manual path binding.
- **Positive:** Complete elimination of workspace path drift, unbound topic states, and path traversal risks.
- **Positive:** Predictable artifact delivery and upload tracking within the project's own repository (`uploads/`).
- **Positive:** Faster CLI invocation through cached project ID lookups.
- **Negative:** Managing multiple distinct codebases simultaneously requires running multiple gateway instances (e.g. via separate Docker Compose services or systemd user units with dedicated `PROJECT_DIR` and bot tokens).

---

## ADR-004: Multi-Agent Isolation Architecture (Dedicated Gateways, Colocated State in `.gateway/`, and Passive Soul-Awareness)

### Context
To support arbitrary teams of specialized agents with distinct personas and project scopes without multi-tenant crosstalk or rate-limit contention, `agy-telemote` must operate as a generic, parameterized multi-instance gateway platform rather than hardcoding specific bot personas.

### Decision
1. **Generic Parameterized Instances**: Each agent runs as an isolated Gateway instance (`agy-telemote@<agent>.service`) with a dedicated Telegram Bot token, connecting to an arbitrary Target Project (`PROJECT_DIR`).
2. **Encapsulated State Directory**: All runtime files are colocated inside `PROJECT_DIR/.gateway/` (`state.db` and `uploads/`), with `.gateway/` automatically added to `PROJECT_DIR/.gitignore`.
3. **Passive Soul-Awareness**: Gateway reads `.agents/identity/SOUL.md` -> `AGENTS.md` -> Target Project folder name dynamically on-demand for UI presentation (`/start`, `/status`, action banners) with zero prompt mutation and zero code dependency on external memory engines.
4. **Interactive Provisioning**: Standardized CLI helper (`./manage.py new <agent>`) to scaffold environments and systemd user services in seconds.

### Consequences
- **Positive:** True multi-agent flexibility — users can create and run any custom agent dynamically.
- **Positive:** Zero crosstalk, memory leaks, or rate-limit contention between bots.
- **Positive:** Clean, self-contained Target Projects with encapsulated `.gateway/` storage.
- **Negative:** Each concurrent agent requires a distinct Telegram Bot token and systemd user process.

---

## ADR-005: Packaging Modernization, Pre-Flight Verification & Transparent Dual-Interface Paradigm

### Context
Audits of `README.md`, `pyproject.toml`, `manage.py`, and `install.sh` identified several disconnects that severely hampered onboarding and caused runtime failures:
1. Packaging: Flat layout in `src/` combined with lack of package-dir and missing SQL migrations in package-data caused `pip install .` and wheel builds to fail with `ModuleNotFoundError: No module named 'src'` and missing database tables. Additionally, `faster-whisper` (>500MB) was mandatory, causing VPS OOM crashes.
2. Misleading Topic UX: Documentation promised native "New Topic" forum buttons in 1-on-1 private DMs, which Telegram Bot API architecturally disallows (forum topics are only valid in Supergroups).
3. Fragile Onboarding: `manage.py new` lacked pre-flight validation (usernames in `allowed_users` caused silent fail-closed rejection), `agy` CLI binary was not verified, and systemd service templates were not dynamically copied without hardcoded paths.

### Decision
1. **Packaging Fixes without Breaking Path Layout**: Configure `pyproject.toml` package finding to properly map `src`, bundle `migrations/*.sql` into package-data, and isolate `faster-whisper` into `[project.optional-dependencies] voice = ["faster-whisper>=1.0.0"]`, preserving the stability of all existing tests.
2. **Transparent Dual-Interface Paradigm**: Transparently document and treat 1-on-1 DM as a Single Continuous Session (where `/new` resets active session context) and Supergroup with Topics as Multi-Topic Parallel Sessions (with native Telegram topic tabs).
3. **Comprehensive Pre-Flight Provisioning**: Update `manage.py` and `install.sh` to validate Telegram Bot Tokens via `getMe`, strictly reject non-numeric User IDs with instructions for `@userinfobot`, check `agy` binary presence, and dynamically copy systemd service templates matching the host repository root.
4. **Foreground Runner**: Add `./manage.py run <slug>` to allow foreground execution for macOS, custom Docker containers, and interactive terminal debugging.
5. **Tiered Documentation Hierarchy**: Restructure `README.md` into 3 explicit onboarding tiers (Direct Run -> Linux Background Service -> Multi-Agent Fleet).

### Consequences
- **Positive:** Zero OOM crashes on low-spec VPS when voice is not required.
- **Positive:** Wheel distribution and `pip install .` work reliably with SQL migrations bundled.
- **Positive:** Complete elimination of silent auth rejection and missing systemd template crashes.
- **Positive:** Realistic user expectations regarding Telegram topics in DMs vs Supergroups.
- **Positive:** macOS and container users can run agents via `./manage.py run <slug>` without systemd.

---

## ADR-009: Adaptive DM Threaded Mode Support and Composite Topic Relational Identity

### Context
Telegram Bot API 9.3 (Dec 2025) and 9.4 (Feb 2026) introduced Forum Topics in 1-on-1 private direct messages (known as Threaded Mode for Bots) when enabled via `@BotFather`. Prior documentation and assumptions treated 1-on-1 DMs as strictly flat single-session channels. Supporting this requires adaptive handling for bots with and without Threaded Mode enabled, as well as fixing a relational identity defect where `topics.thread_id` was a single primary key, risking collision at `thread_id = 0` across multiple users.

### Decision
1. **Adaptive Dual-Mode Support**: Introspect `bot.get_me().has_topics_enabled`. If Threaded Mode is active, allow full native forum topic creation in 1-on-1 DMs. If disabled, fall back to single continuous session in thread `0` and provide actionable guidance on `/new` explaining how to enable Threaded Mode in `@BotFather` Mini App.
2. **Composite Relational Identity**: Migrate State Database `topics` table to `PRIMARY KEY (chat_id, thread_id)` via migration `003_composite_topic_pk.sql` and update SQLite upserts to ensure multi-user isolation in flat fallback mode.
3. **Standardize `/new` Semantics**: In threaded contexts (Supergroup or Threaded DM), always spawn a fresh topic tab via `createForumTopic` and post the welcome message into the new tab. In flat mode, reset the session in-place.

### Consequences
- **Positive:** Native multi-topic parallel task workflows available directly in 1-on-1 private DMs without requiring a Supergroup.
- **Positive:** Backward compatibility preserved for bots without Threaded Mode enabled.
- **Positive:** Multi-user isolation in the State Database hardened against collision at `thread_id = 0`.
- **Negative:** Schema migration required for existing deployments (handled automatically by `src/db.py:apply_migrations`).




