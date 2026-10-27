# Spec: VPS Workspace Plugin Packaging & Distribution

Domain: vps-workspace-plugin-distribution
Status: ready-for-agent

## Context & Motivation

Google Antigravity enables autonomous development workflows across terminal and IDE surfaces, utilizing workspace-scoped plugins placed under `.agents/plugins/<name>/`. Antigravity Telemote (`agy-telemote`) provides a resilient, native Telegram remote gateway bridging Telegram forum topics and direct messages to Antigravity CLI executions.

To facilitate adoption by public users deploying on Virtual Private Servers (VPS), `agy-telemote` must be packaged and distributed as an Antigravity workspace plugin under the Shared Host Engine pattern (ADR-0010). Under this pattern:
1. The execution engine, Python runtime dependencies (`.venv`, `torch`, `faster-whisper`), and background runner templates reside once on the VPS host.
2. Individual Antigravity target workspaces attach to the engine via a lightweight `.agents/plugins/agy-telemote/` bundle (`plugin.json`, `rules/AGENTS.md`, `skills/telemote-ops/SKILL.md`).
3. Setup, configuration, and service registration are streamlined via an Interactive Setup Wizard in `install.sh` and `manage.py new/attach`.
4. The service lifecycle is standardized with deterministic `manage.py update` and `manage.py teardown` subcommands.
5. The public `README.md` is restructured into a user-first guide covering quickstart, plugin architecture, Telegram interactions, updates, teardown, and troubleshooting.

## Requirements

### Requirement: Workspace Plugin Manifest & Asset Bundle
The repository MUST provide a canonical workspace plugin asset bundle in `assets/plugin-template/` containing a valid `plugin.json`, operational `rules/AGENTS.md`, and an ops skill in `skills/telemote-ops/SKILL.md` compliant with the Google Antigravity Plugin specification.

#### Scenario: [PLUG-01] Valid Plugin Manifest Structure
- GIVEN the plugin asset directory `assets/plugin-template/`
- WHEN inspecting `plugin.json`
- THEN the manifest MUST contain valid JSON with `name: "agy-telemote"`, a concise `description`, and 3 `suggestedPrompts` for status check, service restart, and log tailing.

#### Scenario: [PLUG-02] Operational Rules Definition
- GIVEN the plugin asset directory `assets/plugin-template/rules/`
- WHEN reading `rules/AGENTS.md`
- THEN the file MUST define strict rules for Single-Project Mode, topic thread boundary awareness, fail-closed allowed user checking, and background turn timeout handling.

#### Scenario: [PLUG-03] Ops Skill Discovery
- GIVEN the plugin asset directory `assets/plugin-template/skills/telemote-ops/`
- WHEN reading `skills/telemote-ops/SKILL.md`
- THEN the skill MUST contain YAML frontmatter with `name: telemote-ops` and actionable instructions for Antigravity agents to inspect gateway health, tail `bot.log`, and query service status.

### Requirement: Workspace Plugin Attach Command
The `manage.py` CLI tool MUST provide an `attach` subcommand allowing users to link any target project directory to the shared host engine by provisioning `.agents/plugins/agy-telemote/`, initializing `.gateway/`, and verifying environment configuration.

#### Scenario: [ATCH-01] Attach to Fresh Workspace Directory
- GIVEN a valid target project directory without existing gateway assets
- WHEN executing `manage.py attach <target_dir> --slug <slug> --token <token> --allowed-users <users>`
- THEN the command MUST create `.agents/plugins/agy-telemote/` in the target project with the plugin bundle assets
- AND MUST initialize `.gateway/` with permissions `0700` and a `.gitignore` ignoring SQLite databases and uploads
- AND MUST generate a secured environment file for the instance.

#### Scenario: [ATCH-02] Idempotent Attach on Existing Workspace
- GIVEN a target project directory that already contains `.agents/plugins/agy-telemote/`
- WHEN executing `manage.py attach <target_dir>` without the `--overwrite` flag
- THEN the command MUST detect existing assets, preserve current `.env` configurations, and exit cleanly with status code 0.

#### Scenario: [ATCH-03] Fail-Closed Validation on Invalid Path
- GIVEN a non-existent or inaccessible target project directory path
- WHEN executing `manage.py attach <invalid_path>` without `--create-project-dir`
- THEN the command MUST reject execution with a clear error message and exit with status code 1.

### Requirement: Interactive Setup Wizard
The installer `install.sh` and CLI command `manage.py new` MUST provide an interactive onboarding wizard when executed in an interactive TTY, guiding the user through dependency verification, Telegram API validation, target project setup, and `systemd` service registration.

#### Scenario: [WIZ-01] Interactive Prompting and Credential Validation
- GIVEN an interactive shell environment running `install.sh` or `manage.py new`
- WHEN the user inputs Telegram Bot Token and numeric user IDs
- THEN the wizard MUST validate the token against Telegram API `getMe`
- AND MUST validate that user IDs are numeric integers
- AND MUST prompt for the target project directory and register the systemd user service.

#### Scenario: [WIZ-02] Non-Interactive Headless Flag Execution
- GIVEN automated or CI execution with CLI arguments `--token`, `--allowed-users`, and `--project-dir`
- WHEN running `manage.py new <slug> --token <token> --allowed-users <users> --project-dir <path>`
- THEN the command MUST bypass interactive stdin prompts, provision the instance, and exit with status code 0.

#### Scenario: [WIZ-03] Preflight Dependency Check Failure Handling
- GIVEN a host environment missing mandatory dependencies (`python3 < 3.10` or missing `agy` binary)
- WHEN running `install.sh`
- THEN the script MUST output actionable installation instructions for the missing binary and exit with non-zero exit code.

### Requirement: Deterministic Lifecycle Commands (Update & Teardown)
The `manage.py` CLI MUST provide deterministic `update` and `teardown` subcommands to ensure safe ongoing maintenance and clean decommissioning without orphan processes or stale `systemd` units.

#### Scenario: [LIFE-01] Update Command Execution and Service Restart
- GIVEN an active `agy-telemote` deployment running as a systemd user service
- WHEN executing `manage.py update --slug <slug>`
- THEN the command MUST pull the latest repository changes if in a git checkout
- AND MUST update virtualenv packages via `pip install --upgrade -r requirements.txt`
- AND MUST apply any pending SQLite migrations via `apply_migrations`
- AND MUST issue a service restart via `systemctl --user restart agy-telemote@<slug>`.

#### Scenario: [LIFE-02] Clean Teardown Without Orphan Services
- GIVEN a registered agent instance `<slug>` running under systemd
- WHEN executing `manage.py teardown <slug> --non-interactive`
- THEN the command MUST stop and disable the systemd service
- AND MUST remove the unit file from `~/.config/systemd/user/`
- AND MUST remove the `.agents/plugins/agy-telemote` link or directory from the target project
- AND MUST verify no child runner processes remain running.

#### Scenario: [LIFE-03] Teardown Data Purge Flag Handling
- GIVEN an agent instance with an existing `.gateway/state.db` database
- WHEN executing `manage.py teardown <slug> --purge-data`
- THEN the command MUST permanently remove `.gateway/state.db` and uploaded artifacts from the target project.

### Requirement: User-First Public Documentation
The repository `README.md` MUST provide an authoritative, public-friendly documentation suite organized into six modular sections: Quickstart, Workspace Plugin Integration, Telegram User Guide, Maintenance, Teardown, and Troubleshooting.

#### Scenario: [DOC-01] User-First Section Hierarchy and Completeness
- GIVEN the root `README.md` file
- WHEN validating section headings
- THEN the document MUST contain `3-Minute Quickstart`, `Antigravity Workspace Plugin Integration`, `Telegram User Guide`, `Updating & Maintenance`, `Uninstall & Teardown`, and `Configuration & Troubleshooting`.

#### Scenario: [DOC-02] Verifiable Command Accuracy in Quickstart and Lifecycle
- GIVEN the code blocks in `README.md`
- WHEN verifying the CLI examples for install, attach, update, and teardown
- THEN every command syntax MUST strictly match the arguments and flags implemented in `install.sh` and `manage.py`.

#### Scenario: [DOC-03] Configuration Reference Coverage
- GIVEN the configuration reference table in `README.md`
- WHEN comparing against `src/config.py`
- THEN the table MUST document all environment variables including `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ALLOWED_USERS`, `PROJECT_DIR`, `DEFAULT_MODEL`, `MAX_CONCURRENT_AGENTS`, and `STT_IDLE_TTL`.
