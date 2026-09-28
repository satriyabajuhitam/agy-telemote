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

