# 05: Interactive Agent Provisioning CLI (manage.py) & Lifecycle Manager

## Primary Sources & Contract References
- **Master Specification**: [.scratch/multi-agent-gateway/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/multi-agent-gateway/spec.md)
- **Governing ADRs**:
  - [ADR-0004: Multi-Agent Isolation Architecture](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0004-multi-agent-colocated-state-and-passive-soul-awareness.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `manage.py` (CLI entrypoint script at root)
  - `tests/test_manage.py` (unit & integration tests for CLI)
- **Prohibitions (What NOT to do)**:
  - Do NOT accept invalid agent slug identifiers; MUST strictly validate against `^[a-zA-Z0-9_-]+$`.
  - Do NOT print raw Telegram bot tokens in `manage.py list` or logs; MUST mask tokens (`***...***`).
  - Do NOT hardcode specific agent names or paths in the CLI.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 2: Deep Reasoning` (`pro` class)
- **Recommended Model**: `Gemini Pro` (active generation: e.g. `Gemini 3.8 Pro`)
- **Model Rationale & Fallback**: CLI argument handling, interactive user prompts, non-interactive flags, subprocess systemd management, and error recovery.

## What to build
Build the unified CLI tool `manage.py` for agent provisioning and lifecycle management:
1. Subcommands:
   - `new <agent-slug>`:
     - Strict regex validation: `^[a-zA-Z0-9_-]+$`.
     - Interactive prompts (or CLI options `--token`, `--project-dir`, `--allowed-users`, `--model`) for non-interactive execution.
     - Scaffolds `environments/<agent-slug>.env` (or `~/.config/agy-telemote/<agent-slug>.env`).
     - Calls `ensure_gateway_directory(target_project)` to initialize `.gateway/` and `.gitignore`.
     - Enables and starts systemd user unit `agy-telemote@<agent-slug>` (if systemd is available).
   - `list`:
     - Displays formatted ASCII/Unicode table showing: Agent Slug, Target Project Path, Telegram Token (masked), and Systemd Service Status (active/inactive).
   - `start|stop|restart|status|logs <agent-slug>`:
     - Delegates cleanly to `systemctl --user <action> agy-telemote@<agent-slug>` or `journalctl --user -u agy-telemote@<agent-slug>`.
2. Comprehensive test coverage in `tests/test_manage.py`:
   - Valid and invalid slug testing (rejecting spaces, slashes, traversal).
   - Non-interactive creation verification.
   - Mocked systemctl lifecycle operations.

**Blocked by:** 01 (Colocated .gateway/ State Encapsulation, Secure Uploads & Silent Migration), 02 (Passive Soul-Awareness Engine & Identity Presentation), 04 (Parameterized Multi-Instance Systemd Template & Environment Resolution)

**Status:** ready-for-agent

## Acceptance Criteria
- [x] `manage.py new <slug>` rejects invalid slug names failing regex `^[a-zA-Z0-9_-]+$`.
- [x] `manage.py new <slug>` creates env file, initializes `.gateway/`, and registers systemd unit.
- [x] `manage.py list` lists all agents with masked bot tokens and accurate status.
- [x] Lifecycle commands (`start`, `stop`, `restart`, `logs`) invoke correct systemd user actions.
- [x] All unit and CLI tests in `tests/test_manage.py` pass cleanly.
