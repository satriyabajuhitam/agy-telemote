# ADR-0010: Workspace Plugin Packaging and VPS Lifecycle Management

## Context
Google Antigravity allows developers to customize agent behavior via workspace-scoped plugins located in `.agents/plugins/<name>/`. Meanwhile, `agy-telemote` has operated as an external host gateway bridging Telegram events to an isolated target project (`PROJECT_DIR`).

When deploying on a Virtual Private Server (VPS), public users face several friction points:
1. **Packaging & Storage Redundancy**: Installing a full standalone clone of `agy-telemote` inside every target project duplicates heavy AI runtime dependencies (`torch`, `faster-whisper`, `python-telegram-bot`), consuming multiple gigabytes of disk per workspace.
2. **Setup Friction for Public Users**: Manually acquiring Telegram bot tokens, discovering numeric Telegram user IDs, configuring `.env`, and configuring Linux `systemd` user units is error-prone for non-specialist users.
3. **Lifecycle Operations (Update & Uninstall)**: Public users lack a single standard mechanism to safely pull updates, apply database migrations, restart daemon processes, or completely dismantle the gateway service without leaving orphan processes or zombie `systemd` units.

## Decision
1. **Adopt Shared Host Engine with Workspace Attach Pattern**:
   - Install the core `agy-telemote` engine and Python virtual environment (`.venv`) **once** per host machine (e.g. at the repository directory or a central user path).
   - In target projects, provide a workspace plugin directory at `.agents/plugins/agy-telemote/` containing standard Antigravity manifests:
     - `plugin.json`: Declares plugin identity, metadata, and suggested prompt starters.
     - `rules/AGENTS.md`: Embeds operational constraints, single-project boundaries, and thread isolation principles.
     - `skills/telemote-ops/SKILL.md`: Exposes operational skills to Antigravity agents for bot health monitoring and session status.
   - Maintain isolated `.env` credentials, `.gateway/state.db`, and `.gateway/uploads/` directly inside the target project.

2. **Implement Interactive CLI Setup Wizard**:
   - Enhance `install.sh` and `manage.py new` to provide an interactive, step-by-step onboarding flow:
     - Pre-flight checks for `python3` (>=3.10), `ffmpeg`, and `agy` CLI.
     - Guided prompts for Telegram Bot Token and numeric user IDs with real-time Telegram API validation.
     - Automated generation of secure `.env` (permissions `0600`) and dynamic `systemd` user service units.
     - Automated registration of the `.agents/plugins/agy-telemote/` bundle in the target workspace.
   - Preserve non-interactive flag support (`--token`, `--project-dir`, `--allowed-users`) for automated provisioning and CI/headless environments.

3. **Standardize Deterministic Lifecycle Commands (`update` and `teardown`)**:
   - Provide explicit subcommands in `manage.py`:
     - `manage.py update`: Pulls latest git commits, updates virtualenv dependencies, executes database migrations, and issues rolling restarts to active agent services.
     - `manage.py teardown <slug>`: Cleanly stops the running service, disables and deletes the `systemd` unit file, removes the workspace plugin link, and prompts before purging `.gateway/state.db`.

4. **Restructure Public Documentation (`README.md`) for User-First Workflow**:
   - Reorganize documentation around public adoption:
     - ⚡ **3-Minute Quickstart**: Interactive one-line installation and wizard on VPS.
     - 🔌 **Workspace Plugin Integration**: Explaining the `.agents/plugins/agy-telemote` structure and multi-project fleet coordination.
     - 📱 **Telegram User Guide**: Threaded DMs vs. Supergroups, `/new` session resets, voice notes, and milestone bubbles.
     - 🔄 **Update & Maintenance**: Deterministic update commands and log inspection.
     - 🛑 **Clean Uninstall / Teardown**: Safe decommissioning without leftover background processes.
     - ⚙️ **Advanced Configuration & Troubleshooting**: Systemd linger, connection retry tuning, and permission safeguards.

## Consequences
- **Positive:** Multi-workspace scalability on a single VPS with minimal disk footprint and single-point engine updates.
- **Positive:** First-time public users can deploy a functioning Telegram-to-Antigravity bridge in under 3 minutes via interactive prompts.
- **Positive:** Full compliance with Google Antigravity's workspace plugin discovery specification (`.agents/plugins/`).
- **Positive:** Clean lifecycle management eliminates orphan processes and stale `systemd` units.
- **Negative:** Requires host environment with Linux `systemd` user-session support (`loginctl enable-linger`) for persistent background execution across SSH logouts (fallback to manual background execution in non-systemd/container environments).
