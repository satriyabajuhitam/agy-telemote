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
The package MUST provide a canonical Workspace Plugin asset bundle in `assets/plugin-template/` containing a valid `plugin.json`, operational `rules/AGENTS.md`, and an ops skill in `skills/telemote-ops/SKILL.md` compliant with the Google Antigravity Plugin specification. Operational rules in `rules/AGENTS.md` SHALL reflect the Home Anchor + Per-Topic Binding Override architecture (ADR-0019 amending ADR-0003) and document `LOCK_SINGLE_PROJECT=true` as an opt-out strict Single-Project Mode rather than mandating unconditional Single-Project Mode.

#### Scenario: [PLUG-01] Valid Plugin Manifest Structure
- GIVEN the plugin asset directory `assets/plugin-template/`
- WHEN inspecting `plugin.json`
- THEN the manifest MUST contain valid JSON with `name: "agy-telemote"`, a concise `description`, and 3 `suggestedPrompts` for status check, service restart, and log tailing.

#### Scenario: [PLUG-02] Operational Rules Definition
- GIVEN the plugin asset directory `assets/plugin-template/rules/`
- WHEN reading `rules/AGENTS.md`
- THEN the file MUST define `PROJECT_DIR` as the Home Anchor storing `.gateway/state.db` and `.env`, alongside Per-Topic Binding Override containment within `WORKSPACE_ROOT` or `ALLOWED_WORKSPACE_ROOTS` and per-project `<Bound_Target_Project>/.gateway/uploads/` isolation
- AND MUST document optional strict Single-Project Mode via `LOCK_SINGLE_PROJECT=true` rather than mandating Single-Project Mode unconditionally
- AND MUST preserve Shared Host Engine isolation, Topic thread boundary awareness, fail-closed allowed user checking, and background Turn timeout handling.

#### Scenario: [PLUG-03] Ops Skill Discovery
- GIVEN the plugin asset directory `assets/plugin-template/skills/telemote-ops/`
- WHEN reading `skills/telemote-ops/SKILL.md`
- THEN the skill MUST contain YAML frontmatter with `name: telemote-ops` and actionable instructions for Antigravity agents to inspect Gateway health, tail `bot.log`, and query service status.

#### Scenario: [ERR-PLUG-01] Operational Rules Reject Unconditional Single-Project Lock and Preserve Fail-Closed Invariants
- GIVEN `assets/plugin-template/rules/AGENTS.md`
- WHEN validating policy compliance against ADR-0019 and ADR-0010
- THEN the rules MUST NOT require all Topics to lock unconditionally to `PROJECT_DIR` without acknowledging Topic Bindings and `LOCK_SINGLE_PROJECT=true`
- AND MUST retain explicit fail-closed allowed user checking and prohibition against tampering with the Shared Host Engine.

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
The installer `install.sh` and CLI command `manage.py new` SHALL provide a non-root onboarding workflow using deterministic home-based defaults (`~/agy-workspaces/default` or `${WORKSPACE_ROOT}/default`), guiding the user through dependency verification, Telegram API validation, Target Project provisioning without `sudo`, and `systemd` user service registration.

#### Scenario: [WIZ-01] Interactive Prompting and Credential Validation
- GIVEN an interactive shell environment running `install.sh` or `manage.py new`
- WHEN the user inputs Telegram Bot Token and numeric user IDs
- THEN the wizard MUST validate the token against Telegram API `getMe`
- AND MUST validate that user IDs are numeric integers
- AND MUST prompt for the Target Project directory offering `~/agy-workspaces/default` (resolved under `USER_HOME_DIR / "agy-workspaces" / "default"` or configured `WORKSPACE_ROOT / "default"`) as the default value and register the systemd user service.

#### Scenario: [WIZ-02] Non-Interactive Headless Flag Execution
- GIVEN automated or CI execution with CLI arguments `--token`, `--allowed-users`, and `--project-dir`
- WHEN running `manage.py new <slug> --token <token> --allowed-users <users> --project-dir <path>`
- THEN the command MUST bypass interactive stdin prompts, provision the instance, and exit with status code 0.

#### Scenario: [WIZ-03] Preflight Dependency Check Failure Handling
- GIVEN a host environment missing mandatory dependencies (`python3 < 3.10` or missing `agy` binary)
- WHEN running `install.sh`
- THEN the script MUST output actionable installation instructions for the missing binary and exit with non-zero exit code.

#### Scenario: [WIZ-04] Default Project Directory Provisioning Without Sudo in manage.py new
- GIVEN a non-root user executing `manage.py new` interactively pressing Enter at the Target Project prompt, or non-interactively omitting `--project-dir` with `--create-project-dir`
- WHEN `manage.py new` provisions the Gateway configuration
- THEN Target Project MUST default to `(USER_HOME_DIR / "agy-workspaces" / "default").resolve()` (or `WORKSPACE_ROOT / "default"` if `WORKSPACE_ROOT` is configured)
- AND `manage.py new` MUST create the project directory (upon `[Y/n]` confirmation interactively or `--create-project-dir` headlessly), initialize `.gateway/` with mode `0700`, and write the `.env` file with mode `0600` without invoking `sudo` or probing `/srv/agy-workspaces`.

#### Scenario: [WIZ-05] Non-Root install.sh Onboarding and Deterministic .env Guidance
- GIVEN a fresh checkout where `.env` does not exist, or an existing `.env` missing `PROJECT_DIR=`
- WHEN `install.sh` runs its setup phase as an unprivileged user
- THEN `install.sh` MUST copy `.env.example` (containing `~/agy-workspaces` and `~/agy-workspaces/default` defaults) with mode `0600` when `.env` is absent
- AND when an existing `.env` lacks `PROJECT_DIR=`, any warning guidance MUST reference `~/agy-workspaces/default` (and MUST NOT suggest `/srv/agy-workspaces/tele-space`)
- AND `install.sh` MUST register user-scoped `systemd` units under `~/.config/systemd/user/` and tolerate `loginctl enable-linger` unavailability without requiring `sudo`.

#### Scenario: [EDGE-WIZ-01] Idempotent Pre-Existing .env Preservation During install.sh
- GIVEN a pre-existing `.env` file containing custom `WORKSPACE_ROOT` and `PROJECT_DIR` values (such as `/srv/agy-workspaces/custom`)
- WHEN `install.sh` runs in `.env` setup
- THEN `install.sh` MUST preserve the existing `.env` contents untouched while enforcing `0600` file permissions.

#### Scenario: [EDGE-WIZ-02] Explicit --project-dir Precedence and Duplicate Agent Slug Preservation in manage.py new
- GIVEN `WORKSPACE_ROOT="/srv/agy-workspaces"` in the shell environment alongside an explicit `--project-dir ~/custom-proj` argument, OR an existing agent configuration `<slug>.env` without `--overwrite`
- WHEN `manage.py new` runs
- THEN explicit `--project-dir` MUST take precedence over `WORKSPACE_ROOT / "default"`
- AND re-running `manage.py new <slug>` when `<slug>.env` already exists without `--overwrite` MUST exit with code 1 while leaving the pre-existing `<slug>.env` intact.

#### Scenario: [ERR-WIZ-01] Boundary Validation Rejects Blank/Whitespace or Protected System Paths in manage.py new
- GIVEN `manage.py new` invoked with explicit blank/whitespace `--project-dir ""` or `--project-dir "   "` (even when `--create-project-dir` is passed), a protected system path (`--project-dir /etc` or `/`), or a symbolic link resolving into a protected system root
- WHEN `cmd_new` validates Target Project arguments
- THEN `cmd_new` MUST reject provisioning with exit code 1 and an explicit validation error
- AND MUST NOT fall back silently to `~/agy-workspaces/default`, create `.env` or `.gateway/`, or register a `systemd` unit.

#### Scenario: [ERR-WIZ-02] External FS Failure on Unwritable Parent Fails Cleanly Without Partial State
- GIVEN an unprivileged environment where the default parent directory (`$HOME`) or Target Project directory lacks write permission (`EACCES` / non-writable `os.access`)
- WHEN `manage.py new` attempts to create or initialize the Target Project directory
- THEN `cmd_new` MUST abort cleanly with exit code 1 and a clear permission error message
- AND MUST NOT attempt `sudo` escalation or leave partial `.env` configuration files behind.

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
The root `README.md` SHALL provide an authoritative, public-friendly documentation suite organized into six modular sections: Quickstart, Workspace Plugin Integration, Telegram User Guide, Maintenance, Teardown, and Troubleshooting, accurately documenting deterministic `~/agy-workspaces` defaults, Home Anchor + Per-Topic Binding Override semantics, explicit `/srv` customization, and all configuration variables including `WORKSPACE_ROOT`, `ALLOWED_WORKSPACE_ROOTS`, and `LOCK_SINGLE_PROJECT`.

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
- THEN the table MUST document `WORKSPACE_ROOT` (default `~/agy-workspaces`), `ALLOWED_WORKSPACE_ROOTS` (default empty), and `LOCK_SINGLE_PROJECT` (default `false`), alongside all baseline variables (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_ALLOWED_USERS`, `PROJECT_DIR`, `DEFAULT_MODEL`, `MAX_CONCURRENT_AGENTS`, `STT_IDLE_TTL`, `AGY_AGENT`, `AGY_ENV_FILE`, `AGY_BIN`, `BRAIN_DIR`, `ANTIGRAVITY_LS_ADDRESS`, `ANTIGRAVITY_CSRF_TOKEN`, `WHISPER_MODEL`, `WHISPER_DEVICE`, `WHISPER_COMPUTE_TYPE`, `ENABLE_VOICE`, `DB_PATH`, `LOG_LEVEL`)
- AND MUST describe `PROJECT_DIR` as the default Target Project and Home Anchor hosting `.gateway/state.db` (locked strictly only when `LOCK_SINGLE_PROJECT=true`).

#### Scenario: [DOC-04] Home-First Quickstart Examples & Explicit Custom Root Guidance
- GIVEN the Quickstart, Fleet Coordinator, Workspace Plugin Integration, and Telegram User Guide sections in `README.md`
- WHEN inspecting path examples and architecture descriptions
- THEN CLI examples (`manage.py new`, `manage.py attach`) MUST use public home-based paths (such as `~/agy-workspaces/...`) rather than assuming `/srv/workspaces/...`
- AND the guide MUST explain the Home Anchor + Per-Topic Binding Override model alongside optional `LOCK_SINGLE_PROJECT=true`
- AND MUST state that custom `/srv`-hosted deployments require explicit `WORKSPACE_ROOT` and `PROJECT_DIR` settings in `.env`.

#### Scenario: [ERR-DOC-01] Documentation Drift Guard Against Implicit /srv Auto-Detection Claims
- GIVEN the full text of `README.md`
- WHEN auditing configuration and onboarding guidance
- THEN `README.md` MUST NOT claim that `agy-telemote` auto-detects `/srv/agy-workspaces` implicitly
- AND MUST NOT present unconditional Single-Project Mode as disallowing Topic Bindings when `LOCK_SINGLE_PROJECT` is unset or `false`.

### Requirement: Deterministic Public Workspace & Project Path Defaults
The configuration loader (`src/config.py`), onboarding templates (`.env.example`, `environments/example.env`), container orchestration (`docker-compose.yml`), and CLI path helpers (`manage.py`) MUST deterministically default `WORKSPACE_ROOT` to `~/agy-workspaces` (`(USER_HOME_DIR / "agy-workspaces").resolve()`) and `PROJECT_DIR` to `~/agy-workspaces/default` (`(WORKSPACE_ROOT / "default").resolve()`) without probing `/srv/agy-workspaces` on disk. Tilde-prefixed (`~/`) environment overrides MUST expand cleanly against `USER_HOME_DIR` / `$HOME` (and relative path overrides MUST resolve deterministically to absolute `Path` objects), custom `/srv` paths MUST apply only when explicitly configured via `.env`, and Home Anchor runtime paths (`GATEWAY_DIR`, `DB_PATH`, `UPLOADS_DIR`) MUST remain anchored inside `PROJECT_DIR/.gateway/`.

#### Scenario: [PATH-01] Deterministic home defaults without implicit /srv probing
- GIVEN an environment where `WORKSPACE_ROOT` and `PROJECT_DIR` are unset, empty, or whitespace-only
- AND `/srv/agy-workspaces` exists as a readable directory on the host filesystem
- WHEN `src/config.py` is imported or reloaded
- THEN `config.WORKSPACE_ROOT` MUST resolve to `(config.USER_HOME_DIR / "agy-workspaces").resolve()`
- AND `config.PROJECT_DIR` MUST resolve to `(config.USER_HOME_DIR / "agy-workspaces" / "default").resolve()`
- AND `/srv/agy-workspaces` MUST NOT be selected automatically by implicit filesystem probing.

#### Scenario: [PATH-02] Explicit environment overrides support custom /srv and tilde paths
- GIVEN environment variables explicitly specifying custom paths (such as `WORKSPACE_ROOT="/srv/agy-workspaces"` with unset `PROJECT_DIR`, or `PROJECT_DIR="~/custom-projects/alpha"`)
- WHEN `src/config.py` is imported or reloaded
- THEN when only `WORKSPACE_ROOT` is set, `config.WORKSPACE_ROOT` MUST resolve to `Path("/srv/agy-workspaces").resolve()` and `config.PROJECT_DIR` MUST resolve to `(config.WORKSPACE_ROOT / "default").resolve()`
- AND when `PROJECT_DIR="~/custom-projects/alpha"` is set, `config.PROJECT_DIR` MUST expand `~` and resolve to `(USER_HOME_DIR / "custom-projects" / "alpha").resolve()`.

#### Scenario: [PATH-03] Public templates and Docker Compose align on home-based defaults
- GIVEN `.env.example`, `environments/example.env`, and `docker-compose.yml`
- WHEN inspecting default `WORKSPACE_ROOT`, `PROJECT_DIR`, and volume definitions
- THEN `.env.example` and `environments/example.env` MUST NOT assign `/srv/agy-workspaces` as active or commented defaults or claim `/srv` fallback probing
- AND `.env.example` MUST expose `WORKSPACE_ROOT="~/agy-workspaces"`, `PROJECT_DIR="~/agy-workspaces/default"`, `ALLOWED_WORKSPACE_ROOTS`, and `LOCK_SINGLE_PROJECT="false"`
- AND `environments/example.env` MUST replace `/srv/agy-workspaces/...` defaults (including `PROJECT_DIR` and commented `DB_PATH` examples) with home-based defaults (`~/agy-workspaces/...`) and expose `WORKSPACE_ROOT`, `ALLOWED_WORKSPACE_ROOTS`, and `LOCK_SINGLE_PROJECT`
- AND `docker-compose.yml` MUST replace `/srv/agy-workspaces/default` volume mounts with host home defaults (`${WORKSPACE_ROOT:-${HOME}/agy-workspaces}:${WORKSPACE_ROOT:-/home/agyuser/agy-workspaces}` and `${PROJECT_DIR:-${HOME}/agy-workspaces/default}:${PROJECT_DIR:-/home/agyuser/agy-workspaces/default}`) while preserving `${PROJECT_DIR}` mount visibility.

#### Scenario: [EDGE-PATH-01] Home Anchor encapsulation and manage.py tilde expansion remain intact
- GIVEN an agent `.env` file specifying `PROJECT_DIR="~/agy-workspaces/default"` (or `DB_PATH="~/agy-workspaces/default/.gateway/state.db"`), or omitting `PROJECT_DIR` when `WORKSPACE_ROOT` is configured
- WHEN `src/config.py` initializes `GATEWAY_DIR`, `DB_PATH`, and `UPLOADS_DIR`, and `manage.py` executes `update` (`cmd_update`) or `teardown` (`cmd_teardown`) against that configuration
- THEN `config.GATEWAY_DIR` MUST equal `config.PROJECT_DIR / ".gateway"`, `config.DB_PATH` MUST default to `config.GATEWAY_DIR / "state.db"` (expanding `~/` when `DB_PATH` is explicitly set), and `config.UPLOADS_DIR` MUST equal `config.GATEWAY_DIR / "uploads"`
- AND accessing deprecated `config.DEFAULT_WORKSPACE_ROOT` MUST emit `DeprecationWarning` and return `PROJECT_DIR.parent` (falling back to `WORKSPACE_ROOT`)
- AND `manage.py update` and `manage.py teardown` MUST expand `~/` against the user home directory (and resolve `(WORKSPACE_ROOT / "default")` when `PROJECT_DIR` is omitted during `update`) rather than treating `~` as a literal relative path segment.

#### Scenario: [EDGE-PATH-02] Independent PROJECT_DIR override precedence and protected-path update guard
- GIVEN an environment where `WORKSPACE_ROOT="/srv/agy-workspaces"` while an active `.env` explicitly sets `PROJECT_DIR="~/custom-alpha"`, OR an agent `.env` file sets `PROJECT_DIR="/etc"` or `DB_PATH="/etc/state.db"`
- WHEN `src/config.py` loads configuration or `manage.py update` resolves the agent database
- THEN explicit `PROJECT_DIR` MUST remain anchored at `(USER_HOME_DIR / "custom-alpha").resolve()` without being overwritten by `WORKSPACE_ROOT / "default"`
- AND `manage.py update` MUST reject protected system paths (`/etc`, `/etc/state.db`) with exit code 1 without creating directories or running migrations under system roots.

#### Scenario: [ERR-PATH-01] Missing .env or malformed whitespace paths fail safe without import crash
- GIVEN no `.env` file exists on disk and `WORKSPACE_ROOT="   "` and `PROJECT_DIR="\t\n"` in process environment
- WHEN `src/config.py` is imported or reloaded
- THEN `src/config.py` MUST NOT raise an exception
- AND `config.WORKSPACE_ROOT` MUST fall back deterministically to `(config.USER_HOME_DIR / "agy-workspaces").resolve()`
- AND `config.PROJECT_DIR` MUST fall back deterministically to `(config.USER_HOME_DIR / "agy-workspaces" / "default").resolve()`.

#### Scenario: [ERR-PATH-02] Empty HOME, unresolvable tilde, or null-byte paths fail safe during config load
- GIVEN an environment with `HOME=""` (or unset `HOME`), OR `WORKSPACE_ROOT` / `PROJECT_DIR` containing an unresolvable tilde (`"~nonexistentuser/workspaces"`) or null byte (`"/tmp/bad\x00path"`)
- WHEN `src/config.py` is imported or reloaded
- THEN `src/config.py` MUST NOT crash with an unhandled `RuntimeError` or `ValueError`
- AND `config.USER_HOME_DIR` MUST fall back to `Path.home()` when `HOME` is empty or unset
- AND invalid `WORKSPACE_ROOT` / `PROJECT_DIR` overrides MUST log a warning on `agy-telemote` and fall back deterministically to `(config.USER_HOME_DIR / "agy-workspaces").resolve()` and `(config.WORKSPACE_ROOT / "default").resolve()`.

### Requirement: Workspace Containment & Single-Project Opt-Out Configuration
The configuration module (`src/config.py`) MUST expose `ALLOWED_WORKSPACE_ROOTS` and `LOCK_SINGLE_PROJECT` so downstream Topic Binding containment and strict Single-Project Mode opt-out operate from a validated configuration contract. `ALLOWED_WORKSPACE_ROOTS` MUST parse comma-separated filesystem paths into an immutable, deduplicated tuple of resolved `Path` objects (defaulting to `()`), and `LOCK_SINGLE_PROJECT` MUST parse boolean strings (`true`/`1`/`yes`/`on`, `false`/`0`/`no`/`off`) defaulting to `False`.

#### Scenario: [CONF-ROOT-01] ALLOWED_WORKSPACE_ROOTS parses valid comma-separated roots cleanly
- GIVEN `ALLOWED_WORKSPACE_ROOTS="/var/www, ~/external-projects, /srv/agy-workspaces"` in the environment
- WHEN `src/config.py` is imported or reloaded
- THEN `config.ALLOWED_WORKSPACE_ROOTS` MUST be a `tuple[Path, ...]` containing resolved `Path` entries for `/var/www`, `~/external-projects` (tilde-expanded), and `/srv/agy-workspaces` in configured order.

#### Scenario: [CONF-ROOT-02] LOCK_SINGLE_PROJECT defaults to False and supports strict opt-out
- GIVEN `LOCK_SINGLE_PROJECT` is unset in the environment, versus set to `"true"`, `"1"`, `"yes"`, or `"ON"`
- WHEN `src/config.py` is imported or reloaded
- THEN `config.LOCK_SINGLE_PROJECT` MUST evaluate to `False` when unset (enabling Home Anchor + Per-Topic Binding Override by default)
- AND MUST evaluate to `True` for all recognized truthy values (enabling strict Single-Project Mode opt-out per ADR-0003).

#### Scenario: [EDGE-CONF-ROOT-01] Duplicate entries, trailing commas, and empty ALLOWED_WORKSPACE_ROOTS normalize cleanly
- GIVEN `ALLOWED_WORKSPACE_ROOTS` set to `""`, `", , "`, or `"/var/www, /var/www/, ~/work, ~/work"`
- WHEN `src/config.py` parses `ALLOWED_WORKSPACE_ROOTS`
- THEN empty or comma-only inputs MUST yield an empty tuple `()`
- AND duplicate paths MUST be deduplicated while preserving first-seen order.

#### Scenario: [EDGE-CONF-ROOT-02] Simultaneous LOCK_SINGLE_PROJECT and ALLOWED_WORKSPACE_ROOTS preserve env precedence without conflict
- GIVEN a checkout `.env` setting `LOCK_SINGLE_PROJECT="true"` and `ALLOWED_WORKSPACE_ROOTS="/var/www"` alongside a higher-precedence `AGY_ENV_FILE` or `--env` file setting `LOCK_SINGLE_PROJECT="false"` (or both flags active together in `.env`)
- WHEN `src/config.py` is imported or reloaded
- THEN `config.LOCK_SINGLE_PROJECT` and `config.ALLOWED_WORKSPACE_ROOTS` MUST parse independently without import-time conflict or cross-mutation
- AND higher-precedence `.env` resolution MUST override lower-precedence defaults deterministically.

#### Scenario: [ERR-CONF-ROOT-01] Unrecognized or malformed LOCK_SINGLE_PROJECT logs warning and defaults False
- GIVEN `LOCK_SINGLE_PROJECT` set in the environment or `.env` to an unrecognized or malformed value (`"disabled"`, `"2"`, `"invalid"`, `"!@#$"`)
- WHEN `src/config.py` is imported or reloaded and evaluates `LOCK_SINGLE_PROJECT`
- THEN `config.LOCK_SINGLE_PROJECT` MUST fail safe to `False`
- AND a warning log naming `"LOCK_SINGLE_PROJECT"` MUST be emitted on the `agy-telemote` logger.

#### Scenario: [ERR-CONF-ROOT-02] Dangerous system roots, symbolic links to system paths, and malformed entries in ALLOWED_WORKSPACE_ROOTS are filtered safely
- GIVEN `ALLOWED_WORKSPACE_ROOTS` containing dangerous system roots (`"/"`, `"/etc"`, `"/etc/systemd"`, `"/usr"`, `"/root"`, `"/var"`), a symbolic link pointing to `/etc`, a relative traversal resolving into `/etc`, or malformed/unresolvable tokens (`"/bad\x00path"`, `"~nonexistentuser/ws"`) alongside a valid root (`"/var/www"`)
- WHEN `src/config.py` parses `ALLOWED_WORKSPACE_ROOTS`
- THEN `src/config.py` MUST NOT crash with an unhandled exception
- AND dangerous system roots, symbolic links targeting protected roots, and malformed/unresolvable tokens MUST be excluded from `config.ALLOWED_WORKSPACE_ROOTS` with a warning logged
- AND valid non-system roots such as `Path("/var/www").resolve()` MUST be preserved.
