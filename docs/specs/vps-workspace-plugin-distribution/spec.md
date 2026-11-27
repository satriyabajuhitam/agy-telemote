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
The package SHALL provide a canonical Workspace Plugin asset bundle in `assets/plugin-template/` containing a valid `plugin.json`, operational `rules/AGENTS.md`, and an ops skill in `skills/telemote-ops/SKILL.md` compliant with the Google Antigravity Plugin specification. Operational rules in `rules/AGENTS.md` SHALL reflect the Home Anchor + Per-Topic Binding Override architecture (ADR-0019 amending ADR-0003), document `LOCK_SINGLE_PROJECT=true` as an opt-out strict Single-Project Mode, and document ADR-0020 host-first `.env` hygiene for assistant Target Projects (`~/.config/agy-telemote/<slug>.env` or `environments/<slug>.env` instead of committing `.env` inside Git-backed assistant Target Projects) alongside **Reserved Hub Directory** (`shared/`, `exchange/`) exclusions within Assistant Hubs.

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

#### Scenario: [PLUG-LN-01] Operational rules document host-first assistant .env hygiene and Reserved Hub Directory exclusions
- GIVEN `assets/plugin-template/rules/AGENTS.md`
- WHEN inspecting Workspace Containment and Home Anchor directives
- THEN the rules MUST state that assistant Target Projects store `.env` exclusively in host configuration (`~/.config/agy-telemote/<slug>.env` or `environments/<slug>.env`) rather than inside the assistant's Git Target Project
- AND MUST document that Reserved Hub Directories (`shared/`, `exchange/`) inside an Assistant Hub are excluded from Per-Topic Binding Overrides.

#### Scenario: [ERR-PLUG-LN-01] Operational rules preserve all baseline Home Anchor and fail-closed assertions without mandating local .env in assistant Target Projects
- GIVEN `assets/plugin-template/rules/AGENTS.md` validated against `tests/test_packaging.py`
- WHEN auditing rule text for ADR-0010, ADR-0019, and ADR-0020 compliance
- THEN all baseline `[PLUG-02]` and `[ERR-PLUG-01]` invariants (`Home Anchor`, `PROJECT_DIR`, `.gateway/state.db`, `.env`, `WORKSPACE_ROOT`, `ALLOWED_WORKSPACE_ROOTS`, `LOCK_SINGLE_PROJECT`, `.gateway/uploads`, `Shared Host Engine`, `ALLOWED_USERS`) MUST remain intact
- AND the rules MUST NOT instruct agents to place or commit Telegram bot credentials inside assistant Git Target Projects.

### Requirement: Workspace Plugin Attach Command
The `manage.py` CLI tool SHALL provide an `attach` subcommand linking a Target Project directory to the Shared Host Engine by provisioning `.agents/plugins/agy-telemote/`, initializing `.gateway/`, and managing environment configuration with **Reserved Hub Directory** protection and **Host-First Secret Hygiene** (amending ADR-0010 per ADR-0020 Decisions 1, 2, and 3). `cmd_attach` SHALL reject any target path classified by `src.workspace.is_reserved_hub_directory` as a **Reserved Hub Directory** (`shared/`, `exchange/`, nested descendants, or symbolic link aliases resolving into them inside a structurally or explicitly detected Assistant Hub) fail-closed with exit code 1 before any filesystem mutation, while allowing ordinary non-hub Target Projects named `shared` or `exchange`. `attach` SHALL accept `--assistant`, mutually exclusive `--lock-single-project` / `--no-lock-single-project`, and `--strict`. When `--assistant` is supplied OR `src.assistant_audit.is_lightweight_native_assistant(target_path)` detects a Lightweight Native assistant Target Project, `cmd_attach` SHALL store `.env` exclusively in host configuration (reusing `find_agent_config(slug)` if already present, otherwise writing `get_default_env_dir() / f"{slug}.env"` with mode `0600`), MUST NOT create, overwrite, or silently delete `<target_path>/.env` (emitting a non-destructive `[WARN]` if a legacy local `<target_path>/.env` already exists), SHALL default `LOCK_SINGLE_PROJECT=true` unless explicitly overridden via `--no-lock-single-project`, and SHALL execute `audit_assistant_workspace(target_path)` emitting non-blocking `[WARN]` diagnostics by default or failing closed with exit code 1 before any disk mutation when `--strict` is supplied. Ordinary non-assistant Target Projects SHALL retain ADR-0010 local `<target_path>/.env` creation alongside host `<slug>.env` storage, and ALL `attach` runs SHALL unconditionally ensure both `.gateway/` and `.env` are covered idempotently in `<target_path>/.gitignore`.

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

#### Scenario: [ATCH-LN-01] Attach with --assistant stores .env exclusively in host config, defaults LOCK_SINGLE_PROJECT=true, and updates .gitignore
- GIVEN a valid Lightweight Native assistant Target Project at `<hub>/maya` (with `.git`, `AGENTS.md`, `01-identity.md`, `02-soul.md`, and sibling `<hub>/shared/USER.md`)
- WHEN executing `manage.py attach <hub>/maya --slug maya --token 123:ABC --allowed-users 12345 --assistant`
- THEN `.agents/plugins/agy-telemote/` and `.gateway/` (`0700`) MUST be provisioned in `<hub>/maya`
- AND the host configuration file (`get_default_env_dir() / "maya.env"`) MUST be written atomically with mode `0600` containing `PROJECT_DIR=<resolved_path>` and `LOCK_SINGLE_PROJECT=true`
- AND `<hub>/maya/.env` MUST NOT be created inside the assistant Target Project
- AND `<hub>/maya/.gitignore` MUST contain both `.gateway/` and `.env`.

#### Scenario: [ATCH-LN-02] Automatic assistant detection enforces host-only .env while ordinary projects retain local .env and dual .gitignore entries
- GIVEN two fresh Target Projects: (a) an assistant Target Project `<hub>/writer` inside an Assistant Hub (or containing `.agents/rules/01-identity.md`) attached WITHOUT `--assistant`, and (b) an ordinary coding Target Project `~/projects/web-app` attached WITHOUT `--assistant`
- WHEN executing `manage.py attach` with valid `--slug`, `--token`, and `--allowed-users` on each directory
- THEN for `<hub>/writer`, `.env` MUST be stored exclusively in host configuration (`<hub>/writer/.env` MUST NOT exist) and `LOCK_SINGLE_PROJECT=true` MUST default in host `.env`
- AND for `~/projects/web-app`, ADR-0010 local `~/projects/web-app/.env` (`0600`) MUST still be written alongside host config
- AND BOTH Target Projects MUST have `.gateway/` and `.env` present in their root `.gitignore`.

#### Scenario: [EDGE-ATCH-LN-01] Idempotent re-attach on an assistant Target Project preserves existing host config without creating local .env or duplicate .gitignore lines
- GIVEN an already attached assistant Target Project `<hub>/maya` with `.agents/plugins/agy-telemote/`, existing `.gitignore` containing `.gateway/` and `.env`, NO local `<hub>/maya/.env`, and existing host config at `~/.config/agy-telemote/maya.env` containing `CUSTOM_KEY=keep`
- WHEN executing `manage.py attach <hub>/maya --slug maya` without `--overwrite`
- THEN the command MUST resolve `~/.config/agy-telemote/maya.env` via `find_agent_config("maya")`, preserve its contents untouched with mode `0600`, and exit with status code 0
- AND MUST NOT create `<hub>/maya/.env`, duplicate entries in `environments/maya.env`, or duplicate lines in `<hub>/maya/.gitignore`.

#### Scenario: [EDGE-ATCH-LN-02] Explicit --no-lock-single-project overrides --assistant lock default and non-hub shared/exchange folders remain attachable
- GIVEN (a) an assistant Target Project `<hub>/hub-bot` attached with `--assistant --no-lock-single-project`, and (b) ordinary non-hub Target Projects `~/repos/shared` and `~/repos/exchange` (with no sibling `shared/USER.md` and no explicit `ASSISTANT_HUB_ROOT` / `EXCHANGE_DIR`)
- WHEN executing `manage.py attach` on each Target Project with valid credentials
- THEN `<hub>/hub-bot` host `.env` MUST record `LOCK_SINGLE_PROJECT=false` while still keeping `.env` host-only
- AND `~/repos/shared` and `~/repos/exchange` MUST attach cleanly with exit code 0 without false-positive Reserved Hub Directory rejections.

#### Scenario: [EDGE-ATCH-LN-03] Re-attaching an assistant Target Project with a pre-existing legacy local .env stays non-destructive and updates .gitignore idempotently
- GIVEN an assistant Target Project `<hub>/maya` that already contains a legacy local `<hub>/maya/.env` (with `LEGACY=1`) and a `.gitignore` lacking a trailing newline containing `"/.env # secrets\n.gateway"`
- WHEN executing `manage.py attach <hub>/maya --slug maya --token 123:ABC --allowed-users 12345 --assistant --overwrite`
- THEN `cmd_attach` MUST write the active configuration exclusively to host `.env` (`0600`) with `LOCK_SINGLE_PROJECT=true`
- AND MUST emit a `[WARN]` advising manual removal of the legacy local `<hub>/maya/.env` without modifying, overwriting, or silently deleting `<hub>/maya/.env`
- AND MUST recognize the existing equivalent `.env` and `.gateway` `.gitignore` rules without appending duplicate entries.

#### Scenario: [ERR-ATCH-LN-01] Reserved Hub Directories, descendants, and internal or external symlink aliases inside an Assistant Hub fail closed on manage.py attach
- GIVEN an Assistant Hub `<hub>` containing `shared/USER.md`, `shared/knowledge/`, `exchange/drafts/`, an internal symlink `<hub>/alias-shared` pointing to `<hub>/shared`, and an external symlink `<outside>/ext-exchange` pointing to `<hub>/exchange/drafts`
- WHEN executing `manage.py attach` against `<hub>/shared`, `<hub>/exchange`, `<hub>/shared/knowledge`, `<hub>/exchange/drafts`, `<hub>/alias-shared`, or `<outside>/ext-exchange` (with or without `--create-project-dir`)
- THEN every invocation MUST fail closed with an error naming the Reserved Hub Directory restriction and exit with status code 1
- AND MUST NOT create `.agents/`, `.gateway/`, `.gitignore`, local `.env`, or host `.env`.

#### Scenario: [ERR-ATCH-LN-02] Strict mode aborts attach before mutations on Lightweight Native audit failure while non-strict warns and succeeds
- GIVEN an incomplete assistant Target Project `<hub>/draft-bot` missing `.git` and `.agents/rules/02-soul.md`
- WHEN executing `manage.py attach <hub>/draft-bot --slug draft-bot --token 123:ABC --allowed-users 12345 --assistant --strict`, versus repeating the command WITHOUT `--strict`
- THEN with `--strict`, `cmd_attach` MUST print `[FAIL]` audit diagnostics and exit with status code 1 BEFORE writing `.agents/plugins/agy-telemote/`, `.gateway/`, or host `.env`
- AND without `--strict`, `cmd_attach` MUST print `[WARN]` diagnostics, complete provisioning with host-only `.env`, and exit with status code 0.

#### Scenario: [ERR-ATCH-LN-03] Unwritable host configuration directory or .gitignore PermissionError fails safely without leaking secrets into Target Project
- GIVEN an assistant Target Project `<hub>/maya` where writing to the host env directory raises `PermissionError` (or `<hub>/maya/.gitignore` is unwritable)
- WHEN executing `manage.py attach <hub>/maya --slug maya --token 123:ABC --allowed-users 12345 --assistant`
- THEN an unwritable host env directory MUST fail cleanly with exit code 1 and MUST NOT fall back to writing `<hub>/maya/.env`
- AND a `PermissionError` updating `.gitignore` MUST log/print an actionable warning without crashing or leaving partial `.tmp` files behind.

#### Scenario: [ERR-ATCH-LN-04] Conflicting --lock-single-project and --no-lock-single-project flags fail closed during attach argument parsing
- GIVEN a CLI invocation `manage.py attach <hub>/maya --slug maya --token 123:ABC --allowed-users 12345 --lock-single-project --no-lock-single-project`
- WHEN `manage.build_parser().parse_args(...)` parses the conflicting flags
- THEN the mutually exclusive flag group MUST fail closed with `SystemExit(2)` and a clear usage error before any filesystem mutation occurs.

### Requirement: Interactive Setup Wizard
The installer `install.sh` and CLI command `manage.py new` SHALL provide a non-root onboarding workflow using deterministic home-based defaults (`~/agy-workspaces/default` or `${WORKSPACE_ROOT}/default`), guiding the user through dependency verification, Telegram API validation, Target Project provisioning without `sudo`, and `systemd` user service registration. `manage.py new` SHALL preserve host-only `.env` storage (never writing `<project_dir>/.env`), reject **Reserved Hub Directories** inside an Assistant Hub fail-closed, and support `--assistant`, `--lock-single-project` / `--no-lock-single-project`, and `--strict`. When `--assistant` is supplied, `manage.py new` SHALL default `LOCK_SINGLE_PROJECT=true` in the host `.env` file unless explicitly overridden by `--no-lock-single-project`, and SHALL run Lightweight Native compatibility checks via `src.assistant_audit.audit_assistant_workspace` emitting non-blocking `[WARN]` diagnostics by default or failing closed with exit code 1 before creating `.gateway/`, writing `.env`, or registering `systemd` units when `--strict` is specified.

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

#### Scenario: [WIZ-LN-01] manage.py new --assistant preserves host-only .env, defaults LOCK_SINGLE_PROJECT=true, and emits non-blocking WARN diagnostics
- GIVEN an assistant Target Project `<hub>/maya` lacking `.agents/rules/02-soul.md`
- WHEN executing `manage.py new maya --token 123:ABC --project-dir <hub>/maya --allowed-users 12345 --assistant`
- THEN `cmd_new` MUST print non-blocking `[WARN]` Lightweight Native audit diagnostics
- AND MUST write the host `.env` file (`0600`) containing `LOCK_SINGLE_PROJECT=true` without creating `<hub>/maya/.env`
- AND MUST exit with status code 0.

#### Scenario: [EDGE-WIZ-LN-01] Explicit --lock-single-project and --no-lock-single-project govern LOCK_SINGLE_PROJECT in manage.py new
- GIVEN headless `manage.py new` invocations: (a) with `--lock-single-project` on an ordinary Target Project, and (b) with `--assistant --no-lock-single-project` on a hub-mode assistant Target Project
- WHEN `cmd_new` generates each host `.env` file
- THEN invocation (a) MUST write `LOCK_SINGLE_PROJECT=true` into the host `.env`
- AND invocation (b) MUST write `LOCK_SINGLE_PROJECT=false` into the host `.env` while still running assistant compatibility checks and preserving host-only `.env` storage.

#### Scenario: [ERR-WIZ-LN-01] manage.py new rejects Reserved Hub Directories and fails closed under --strict on Lightweight Native audit errors
- GIVEN (a) `manage.py new` targeting `<hub>/shared`, `<hub>/exchange`, or a symbolic link resolving into `<hub>/shared` inside an Assistant Hub, OR (b) `manage.py new --assistant --strict` targeting an assistant directory missing `.git` or `AGENTS.md`
- WHEN `cmd_new` validates the Target Project
- THEN both invocations MUST abort with exit code 1 before creating `.gateway/`, writing any host `.env`, or invoking `systemctl enable/start`.

#### Scenario: [ERR-WIZ-LN-02] Conflicting lock flags fail closed and unavailable systemctl degrades cleanly during manage.py new --assistant
- GIVEN (a) `manage.py new maya --lock-single-project --no-lock-single-project` with conflicting lock flags, OR (b) `manage.py new maya --token 123:ABC --project-dir <hub>/maya --allowed-users 12345 --assistant` on a host where `systemctl` is unavailable or `systemctl enable/start` exits non-zero
- WHEN CLI parsing and `cmd_new` execute
- THEN case (a) MUST fail closed at argument parsing with `SystemExit(2)` before touching disk
- AND case (b) MUST still persist host-only `.env` (`0600`, `LOCK_SINGLE_PROJECT=true`), emit a clear systemd warning, never write `<hub>/maya/.env`, and exit cleanly with status code 0.

### Requirement: Deterministic Lifecycle Commands (Update & Teardown)
The `manage.py` CLI SHALL provide deterministic `update` and `teardown` subcommands alongside `systemd` unit generation (`ensure_systemd_template`) ensuring safe ongoing maintenance and clean decommissioning without orphan processes or stale `systemd` units for both ADR-0010 local-env deployments and ADR-0020 host-only assistant-attached deployments. `ensure_systemd_template`, `cmd_update`, `cmd_teardown`, `cmd_run`, and `cmd_list` SHALL resolve host-stored instance configurations (`~/.config/agy-telemote/<slug>.env` and `environments/<slug>.env` via `EnvironmentFile=-...` and `find_agent_config(slug)`) seamlessly without requiring a local `<target_project>/.env`. `cmd_teardown` SHALL never delete assistant identity files (`AGENTS.md`, `.agents/rules/*`) or sibling Assistant Hub directories (`shared/`, `exchange/`), and `cmd_update` SHALL fail closed if a host `.env` resolves `PROJECT_DIR` to a Reserved Hub Directory or protected system path.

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

#### Scenario: [LIFE-LN-01] Systemd template generation and manage.py update resolve host-stored .env seamlessly for assistant-attached Gateways
- GIVEN an assistant Gateway `maya` attached via `manage.py attach --assistant` with `.env` stored exclusively in host configuration (`~/.config/agy-telemote/maya.env` or `environments/maya.env`) and NO local `<hub>/maya/.env`
- WHEN `ensure_systemd_template` generates `agy-telemote@.service` and `manage.py update --slug maya` executes
- THEN the generated unit MUST include `EnvironmentFile=-@REPO_DIR@/environments/%I.env` (resolved) and `EnvironmentFile=-%h/.config/agy-telemote/%I.env`
- AND `manage.py update --slug maya` MUST resolve `PROJECT_DIR` from the host `.env`, run `apply_migrations` against `<hub>/maya/.gateway/state.db`, and restart `agy-telemote@maya` with exit code 0.

#### Scenario: [EDGE-LIFE-LN-01] Teardown of an assistant-attached Gateway removes host .env and plugin bundle while preserving assistant identity and hub files
- GIVEN an assistant Gateway `maya` at `<hub>/maya` containing `AGENTS.md`, `.agents/rules/01-identity.md`, `.agents/rules/02-soul.md`, `.agents/plugins/agy-telemote/`, `.gateway/state.db`, sibling `<hub>/shared/USER.md`, `<hub>/exchange/brief.md`, and host config `maya.env` (with no local `<hub>/maya/.env`)
- WHEN executing `manage.py teardown maya --non-interactive --purge-data`
- THEN `cmd_teardown` MUST resolve `<hub>/maya` from the host config, remove `.agents/plugins/agy-telemote/`, purge `.gateway/state.db*` and `.gateway/uploads/`, and remove host `maya.env`
- AND MUST leave `AGENTS.md`, `.agents/rules/01-identity.md`, `.agents/rules/02-soul.md`, `<hub>/shared/USER.md`, and `<hub>/exchange/brief.md` completely intact.

#### Scenario: [ERR-LIFE-LN-01] manage.py update fails closed when host .env is missing or targets a Reserved Hub Directory
- GIVEN `manage.py update --slug ghost` where no host `.env` exists, OR `manage.py update --slug bad-hub` whose host `.env` sets `PROJECT_DIR=<hub>/shared` inside a detected Assistant Hub
- WHEN `cmd_update` resolves the State Database path
- THEN both invocations MUST reject execution with a clear error message and return exit code 1 without creating `.gateway/` inside `shared/` or running migrations.

#### Scenario: [ERR-LIFE-LN-02] Missing systemctl or non-zero service restart failure during host-env assistant update fails cleanly without mutating config
- GIVEN a host-env assistant Gateway `maya` where `apply_migrations` succeeds against `<hub>/maya/.gateway/state.db` but `systemctl --user restart agy-telemote@maya` raises `FileNotFoundError` or exits with status code 1
- WHEN executing `manage.py update --slug maya`
- THEN `cmd_update` MUST print an explicit error message and return a non-zero exit code
- AND MUST leave host `maya.env`, `AGENTS.md`, and `.agents/rules/*` completely untouched without creating any local `<hub>/maya/.env`.

### Requirement: User-First Public Documentation
The root `README.md` SHALL provide an authoritative, public-friendly documentation suite organized into six modular sections: Quickstart, Workspace Plugin Integration, Telegram User Guide, Maintenance, Teardown, and Troubleshooting, accurately documenting deterministic `~/agy-workspaces` defaults, Home Anchor + Per-Topic Binding Override semantics, explicit `/srv` customization, all configuration variables including `WORKSPACE_ROOT`, `ALLOWED_WORKSPACE_ROOTS`, `LOCK_SINGLE_PROJECT`, `ASSISTANT_HUB_ROOT`, and `EXCHANGE_DIR`, and Lightweight Native assistant provisioning (`manage.py new --assistant`, `manage.py attach --assistant`, `--lock-single-project`, `--strict`, and `manage.py doctor <slug>`).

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

#### Scenario: [DOC-LN-01] README documents assistant provisioning flags, manage.py doctor, and ASSISTANT_HUB_ROOT / EXCHANGE_DIR
- GIVEN the root `README.md` file
- WHEN inspecting CLI examples and the `Configuration Reference (.env)` table
- THEN `README.md` MUST document `--assistant`, `--lock-single-project`, `--strict`, and `manage.py doctor <slug>` with bash examples that parse cleanly through `manage.build_parser().parse_args(...)`
- AND the `Configuration Reference (.env)` table MUST document `ASSISTANT_HUB_ROOT` (default empty/auto-detected via `shared/USER.md`) and `EXCHANGE_DIR` (default empty/bounded sibling auto-discovery).

#### Scenario: [ERR-DOC-LN-01] README assistant updates preserve canonical CONTEXT.md terminology and pass parser/drift guards
- GIVEN the updated `README.md` evaluated against `tests/test_packaging.py` and `tests/test_ecosystem.py`
- WHEN checking CLI block syntax and domain terminology guards
- THEN every `manage.py` command in bash code blocks MUST parse without `SystemExit` via `manage.build_parser()`
- AND `README.md` MUST NOT introduce forbidden domain synonyms (`no project`, `scratch`, `conversations`, `conversation context`, `conversation trajectory`, `conversation history`, `multi-workspace`, `target project repository`) or implicit `/srv` auto-detection claims.

### Requirement: Deterministic Public Workspace & Project Path Defaults
The configuration loader (`src/config.py`), onboarding templates (`.env.example`, `environments/example.env`), container orchestration (`docker-compose.yml`), and CLI path helpers (`manage.py`) SHALL deterministically default `WORKSPACE_ROOT` to `~/agy-workspaces` (`(USER_HOME_DIR / "agy-workspaces").resolve()`) and `PROJECT_DIR` to `~/agy-workspaces/default` (`(WORKSPACE_ROOT / "default").resolve()`) without probing `/srv/agy-workspaces` on disk. Tilde-prefixed (`~/`) environment overrides SHALL expand cleanly against `USER_HOME_DIR` / `$HOME` (and relative path overrides MUST resolve deterministically to absolute `Path` objects), custom `/srv` paths MUST apply only when explicitly configured via `.env`, Home Anchor runtime paths (`GATEWAY_DIR`, `DB_PATH`, `UPLOADS_DIR`) MUST remain anchored inside `PROJECT_DIR/.gateway/`, and `.env.example` and `environments/example.env` SHALL expose optional commented home-based `ASSISTANT_HUB_ROOT` and `EXCHANGE_DIR` examples aligned with `src/config.py` and ADR-0020.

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

#### Scenario: [PATH-LN-01] Environment templates expose optional commented ASSISTANT_HUB_ROOT and EXCHANGE_DIR home-based examples
- GIVEN `.env.example` and `environments/example.env`
- WHEN inspecting optional Personal Assistant Hub variables
- THEN both files MUST include commented optional examples for `ASSISTANT_HUB_ROOT` (e.g. `# ASSISTANT_HUB_ROOT="~/my-assistants"`) and `EXCHANGE_DIR` (e.g. `# EXCHANGE_DIR="~/my-assistants/exchange"`).

#### Scenario: [ERR-PATH-LN-01] Environment template additions stay commented by default and never introduce /srv/agy-workspaces defaults
- GIVEN `.env.example` and `environments/example.env` parsed by `dotenv.dotenv_values`
- WHEN loading default active keys from either template
- THEN neither `ASSISTANT_HUB_ROOT` nor `EXCHANGE_DIR` MUST be active (uncommented) by default so non-hub deployments are unaffected
- AND neither file MUST contain `/srv/agy-workspaces` anywhere in active or commented lines.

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

### Requirement: Lightweight Native Assistant Compatibility Audit & Doctor Command
The audit module (`src/assistant_audit.py`) and CLI command `manage.py doctor <slug> [--strict] [--project-dir <path>]` MUST provide a strictly read-only, non-destructive Lightweight Native compatibility and secret-hygiene inspection seam without modifying Target Project files, `.env` files, or Antigravity Desktop IDE configuration files (`~/.gemini/config/projects/*.json`). `is_lightweight_native_assistant(target_project)` MUST return `True` when `(target / ".agents" / "rules" / "01-identity.md").is_file()` OR when `is_assistant_hub(target.parent)` is `True` and `is_reserved_hub_directory(target)` is `False`, returning `False` for ordinary non-hub Target Projects and Reserved Hub Directories. `audit_assistant_workspace(target_project, *, host_env_file=None, check_secret_hygiene=False)` MUST evaluate all Lightweight Native invariants without crashing on IO, encoding, or symlink errors: (1) isolated `.git` boundary inside `target_project` (directory or worktree/submodule `.git` file); (2) clean parent hub root free of conflicting `.git` and workspace-bleeding entries (`.agents`, `.agent`, `_agents`, `_agent`, `AGENTS.md`, `GEMINI.md`); (3) absence of legacy unsupported `.agents/rules.json`; (4) `AGENTS.md` presence with at least one valid **absolute** `@[User](/abs/path/...)` include resolving to a non-empty file and zero relative or broken `@[label](path)` includes (reusing `src.identity.inspect_assistant_context` while explicitly validating `Path(inc.raw_path).is_absolute()`); (5) `.agents/rules/01-identity.md` and `.agents/rules/02-soul.md` presence with well-formed closed YAML frontmatter (`--- ... ---`) containing exact snake_case `trigger: always_on` (flagging camelCase `alwaysOn`, missing/unclosed frontmatter, or empty rule body) and valid optional `.agents/skills.json` if present; and (6) 24 KB (`<= 24_000` UTF-8 bytes, matching `MAX_EXPANDED_AGENTS_BYTES = 24_000`) expanded `AGENTS.md` context budget computed via single-pass inline expansion of resolved absolute `@[label](path)` includes (passing at `<= 24_000` UTF-8 bytes and failing at `>= 24_001` UTF-8 bytes). When `check_secret_hygiene=True` (enabled by `manage.py doctor`), it MUST additionally verify host `.env` existence and `0600` POSIX permissions, flag any local `<target_project>/.env` inside a Git-backed assistant Target Project, verify Target Project `.gitignore` covers both `.gateway/` and `.env`, and surface a strictly passive `[INFO]` Desktop IDE `permissionGrants` reminder whenever `<parent_root>/shared/knowledge/` or `<parent_root>/exchange/` exists. `manage.py doctor <slug>` MUST resolve `PROJECT_DIR` from `--project-dir` if supplied or from `find_agent_config(slug)` (`PROJECT_DIR` or `WORKSPACE_ROOT / "default"`), failing closed with exit code `1` on invalid slug, missing host config, protected system path, Reserved Hub Directory, or missing Target Project directory. By default, `manage.py doctor <slug>` MUST render non-blocking `[WARN]` diagnostics for check failures and exit `0`; when `--strict` is passed, it MUST emit `[FAIL]` diagnostics and exit `1` if any check has `status == "fail"`.

#### Scenario: [DR-LN-01] Healthy Lightweight Native assistant passes all compatibility and secret-hygiene checks in manage.py doctor
- GIVEN a registered assistant Gateway `<slug>` configured exclusively via host `.env` (`0600` permissions) pointing `PROJECT_DIR` to `<hub>/maya`
- AND `<hub>/shared/USER.md` exists, `<hub>` contains no `.git` or workspace-bleeding entries, `<hub>/maya/.git` exists, `<hub>/maya/.gitignore` covers both `.gateway/` and `.env`, no local `<hub>/maya/.env` or `.agents/rules.json` exists, `AGENTS.md` includes `@[User](<hub>/shared/USER.md)` with an absolute path, `.agents/rules/01-identity.md` and `02-soul.md` declare `trigger: always_on` with non-empty bodies, and expanded `AGENTS.md` size is `<= 24,000` UTF-8 bytes
- WHEN executing `manage.py doctor <slug>` and `manage.py doctor <slug> --strict`
- THEN every compatibility and secret-hygiene check MUST report `[PASS]` with zero warnings or failures
- AND both invocations MUST exit with status code 0 without modifying any file on disk.

#### Scenario: [DR-LN-02] Passive Desktop IDE permissionGrants INFO reminder surfaces when shared/knowledge or exchange exists without mutating IDE files
- GIVEN a registered assistant Gateway `<slug>` at `<hub>/maya` where `<hub>/shared/knowledge/` and/or `<hub>/exchange/` exists on disk
- AND a pre-existing Antigravity project JSON file `~/.gemini/config/projects/abc.json` exists without `permissionGrants`
- WHEN executing `manage.py doctor <slug>`
- THEN output MUST include a passive `[INFO]` reminder advising the operator to configure Antigravity Desktop IDE Project Settings `permissionGrants` for `shared/knowledge/` and/or `exchange/` if sharing the Target Project with Desktop IDE
- AND `manage.py doctor` MUST exit with status code 0 (including under `--strict`)
- AND `~/.gemini/config/projects/abc.json` MUST remain byte-for-byte untouched on disk.

#### Scenario: [DR-LN-03] Compatibility audit detects every Lightweight Native violation and 24 KB expanded context overflow
- GIVEN an assistant Target Project `<hub>/broken-bot` missing `.git`, whose parent `<hub>` contains a conflicting `.git` and `AGENTS.md`, containing legacy `.agents/rules.json`, `.agents/rules/01-identity.md` with camelCase `trigger: alwaysOn`, missing `.agents/rules/02-soul.md`, `AGENTS.md` missing a valid absolute `@[User](...)` include (or whose expanded `AGENTS.md` with resolved `@[...]` includes exceeds `24,000` UTF-8 bytes)
- WHEN `audit_assistant_workspace("<hub>/broken-bot")` executes
- THEN the returned `AssistantAuditReport` MUST report `has_failures == True` and `ok == False`
- AND MUST record distinct failed `AuditCheckResult` entries identifying each detected defect (missing `.git`, dirty parent root, legacy `rules.json`, missing/invalid `AGENTS.md` `@[User]` include, invalid `alwaysOn` / missing `02-soul.md` frontmatter, and `expanded_agents_bytes > 24_000`).

#### Scenario: [EDGE-DR-LN-01] Non-strict manage.py doctor emits non-blocking WARN diagnostics while --strict fails closed with exit code 1
- GIVEN a registered assistant Gateway `<slug>` whose Target Project fails one or more Lightweight Native checks (such as missing `.agents/rules/02-soul.md` or legacy `.agents/rules.json`)
- WHEN executing `manage.py doctor <slug>` without `--strict`, followed by `manage.py doctor <slug> --strict`
- THEN the non-strict invocation MUST print `[WARN]` diagnostics for the failed checks and return exit code 0
- AND the `--strict` invocation MUST print `[FAIL]` diagnostics and return exit code 1.

#### Scenario: [EDGE-DR-LN-02] Secret-hygiene audit flags local .env, missing .gitignore entries, and loose .env permissions without mutating files
- GIVEN a Git-backed assistant Gateway `<slug>` configured via host `.env` with loose POSIX mode `0644`, where an accidental local `<target_project>/.env` also exists on disk and `<target_project>/.gitignore` omits `.env`
- WHEN executing `manage.py doctor <slug>`
- THEN the audit MUST flag the local `<target_project>/.env` secret-leakage hazard, missing `.env` `.gitignore` coverage, and non-`0600` host `.env` permissions
- AND MUST NOT delete `<target_project>/.env`, rewrite `.gitignore`, or `chmod` any file during the read-only audit.

#### Scenario: [EDGE-DR-LN-03] Exact 24,000-byte UTF-8 expanded AGENTS.md boundary and relative @[User] include rejection
- GIVEN an otherwise healthy Lightweight Native assistant Target Project `<hub>/maya` tested under three boundary inputs: (a) expanded `AGENTS.md` (with `@[User](<abs>/USER.md)` expanded inline) totaling exactly `24,000` UTF-8 bytes, (b) expanded `AGENTS.md` containing multi-byte UTF-8 characters totaling exactly `24,001` UTF-8 bytes (even if character count `< 24,000`), and (c) `AGENTS.md` using a relative include `@[User](../shared/USER.md)` pointing to an existing file
- WHEN `audit_assistant_workspace` evaluates each configuration
- THEN case (a) MUST record `expanded_agents_bytes == 24_000` and pass the expanded budget check (`status == "pass"`)
- AND case (b) MUST record `expanded_agents_bytes == 24_001` and fail the expanded budget check (`status == "fail"`)
- AND case (c) MUST fail the `AGENTS.md` include check flagging the non-absolute `@[User]` include path.

#### Scenario: [ERR-DR-LN-01] Invalid slug, missing host configuration, protected system path, or Reserved Hub Directory fails closed in manage.py doctor
- GIVEN `manage.py doctor` invoked with an invalid slug (`"bad/slug"`), an unknown slug with no host `.env`, a host `.env` or `--project-dir` pointing to a protected system path (`"/etc"`), a Reserved Hub Directory (`<hub>/shared` or `<hub>/exchange`), or a missing Target Project directory
- WHEN `cmd_doctor` validates arguments and resolves Gateway configuration
- THEN each case MUST print a clear error message and exit with status code 1 without executing partial checks or mutating disk.

#### Scenario: [ERR-DR-LN-02] Unreadable files, broken @[...] includes, and malformed skills.json degrade safely without crashing audit
- GIVEN an assistant Target Project where reading `.agents/rules/01-identity.md` raises `PermissionError`, `AGENTS.md` contains a broken include `@[User](/abs/missing/USER.md)`, and `.agents/skills.json` contains malformed JSON (`"{corrupt"`)
- WHEN `audit_assistant_workspace` and `manage.py doctor <slug>` execute
- THEN neither call MUST crash with an unhandled exception
- AND the report MUST record failed diagnostic checks for the unreadable rule file, broken `@[...]` include, and invalid `.agents/skills.json` while still completing all remaining checks.

#### Scenario: [ERR-DR-LN-03] Malformed frontmatter, non-UTF-8 AGENTS.md, unreadable parent root, and symlink loops degrade safely without crashing
- GIVEN assistant Target Projects exhibiting schema and filesystem faults: (a) `.agents/rules/01-identity.md` with unclosed YAML frontmatter (`"---\ntrigger: always_on\nno closing fence"`) and `.agents/rules/02-soul.md` with valid frontmatter but an empty body, (b) non-UTF-8 binary bytes (`b"\xff\xfe\x00\x80"`) in `AGENTS.md`, (c) a parent hub root raising `PermissionError` / `OSError` on inspection, or (d) an `@[User](/abs/loop/USER.md)` pointing to a circular symlink loop (`ELOOP`)
- WHEN `audit_assistant_workspace` inspects each faulty Target Project
- THEN it MUST NOT raise an unhandled exception (`UnicodeDecodeError`, `PermissionError`, `OSError`, `RuntimeError`) or hang indefinitely
- AND it MUST return an `AssistantAuditReport` with `has_failures == True` containing clear failed `AuditCheckResult` entries for each encountered fault.
