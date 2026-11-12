# Spec: Topic-Scoped Workspace Binding

Domain: topic-scoped-workspace-binding
Status: ready-for-agent

## Context & Motivation

Under [ADR-0003](docs/adr/0003-lock-gateway-to-single-project-mode.md), `agy-telemote` forced every Forum Supergroup Topic and 1-on-1 Flat DM Session onto a single directory (`PROJECT_DIR`), overwriting per-topic `workspace_path` columns during Gateway boot via `sync_all_topics_workspace()` and stubbing `/bind` out as disabled. That forced teams managing parallel projects (e.g., `default`, `marketing`, `backend`) from one Telegram Supergroup to spin up separate Gateway processes and bot tokens for every directory.

To reconcile per-topic multi-project flexibility with the Home Anchor layout and zero-sudo defaults established in [ADR-0019](docs/adr/0019-topic-scoped-workspace-binding-and-deterministic-root.md) (complementing the deterministic root and configuration knobs specified in `.scratch/deterministic-public-root/spec.md`), this specification defines the runtime architecture for **Topic-Scoped Workspace Binding**:

1. **Home Anchor & Per-Topic Binding Preservation**: Retain `PROJECT_DIR` as the default Target Project and Home Anchor hosting `.gateway/state.db` ([ADR-0004](docs/adr/0004-multi-agent-colocated-state-and-passive-soul-awareness.md), [ADR-0010](docs/adr/0010-workspace-plugin-packaging-and-vps-lifecycle.md)). When `LOCK_SINGLE_PROJECT` is `False` (the default), boot-time synchronization preserves existing non-empty Topic Bindings across Gateway restarts while defaulting new or unbound Topics to `PROJECT_DIR`. Setting `LOCK_SINGLE_PROJECT=true` restores strict ADR-0003 enforcement.
2. **Strict Workspace Root Containment Jail & Shorthand Resolution**: Validate every `/bind` and `/new --dir` target path via canonical `Path.resolve()` realpath inspection against `WORKSPACE_ROOT` (proper subdirectories) and `ALLOWED_WORKSPACE_ROOTS` (plus the exact Home Anchor `PROJECT_DIR`), blocking traversal (`..`), protected system roots, symbolic link escapes, and non-directory targets while supporting shorthand relative names (`marketing` -> `${WORKSPACE_ROOT}/marketing`, nested `team/app`).
3. **Missing Directory Confirmation Gate & One-Step `--create`**: Protect against accidental directory creation on typos by pausing missing contained `/bind` paths behind an inline Confirmation Gate (`[📁 Buat Folder & Bind]` / `[❌ Batal]`) secured by `TELEGRAM_ALLOWED_USERS`, user/topic scoping, 5-minute TTL, atomic single-use consumption, and callback-time re-verification, while supporting explicit `--create` for one-step provisioning.
4. **Mid-Turn Guard, Atomic Session Reset, Dual-Context Scope & `/new --dir`**: Enforce per-topic mid-turn isolation via `Topic Queue` (`src/tasks.py`), reset `conversation_id = None` and `last_synced_step_index = 0` on Target Project switches (while treating identical re-binds as idempotent no-ops), support `/bind` in both Supergroup Forum Topics (`thread_id > 0`) and 1-on-1 Flat DMs (`thread_id = 0`) while rejecting Forum Supergroup Threaded Roots, extend `/new` with `--dir <path>` (and `--create`), and fail closed in `Topic Queue` / `Subprocess Runner` if a bound Target Project becomes missing or inaccessible.
5. **Per-Project Upload Isolation & `.gitignore` Hygiene**: Route incoming Telegram documents, photos, multi-part albums (`media_group_id`), and temporary voice assets for a Topic into `<Bound_Target_Project>/.gateway/uploads/` without cross-topic concurrency races, while automatically ensuring `.gateway/` is ignored in `<Bound_Target_Project>/.gitignore`.

## Testing Seams

- **Greenfield Workspace Containment & Binding Seam**: `src/workspace.py` (new public interface contract: `ResolvedWorkspace`, `WorkspaceContainmentError`, `PendingBindRequest`, `PendingBindTracker`, `get_allowed_containment_roots`, `is_workspace_contained`, `resolve_workspace_target`, `resolve_topic_uploads_dir`, `ensure_project_gateway_gitignore`)
- **Configuration Seam**: `src/config.py` (`PROJECT_DIR`, `WORKSPACE_ROOT`, `ALLOWED_WORKSPACE_ROOTS`, `LOCK_SINGLE_PROJECT`, `USER_HOME_DIR`, `GATEWAY_DIR`, `DB_PATH`, `UPLOADS_DIR`, `TELEGRAM_ALLOWED_USERS`, `DEFAULT_MODEL`, `ALLOW_DM_TOPICS`)
- **Persistence & Boot Lifecycle Seams**: `src/db.py` (`init_db`, `get_topic`, `save_topic`, `update_workspace_path`, `bind_topic_workspace`, `sync_all_topics_workspace`), `src/bot.py` (`post_init`, `build_application`)
- **Telegram Command & Topic Seams**: `src/handlers/commands.py` (`bind_handler`, `bind_callback_handler`, `new_handler`, `status_handler`, `help_handler`), `src/handlers/messages.py` (`message_router`, `is_threaded_mode`, `get_intake`, `intake`), `src/handlers/topics.py` (`topic_created_handler`, `BOT_COMMAND_ALIASES`)
- **Queue, Runner, Project & Intake Seams**: `src/tasks.py` (`TopicQueue`, `topic_queue`), `src/turn_runner.py` (`TurnRunner`, `TurnSession`, `TurnResult`), `src/projects.py` (`get_or_create_project_id`), `src/agentapi.py` (`get_antigravity_env`), `src/intake.py` (`MessageIntake`, `AlbumDebouncer`, `UploadStorage`, `PendingDirectiveTracker`, `IngestedPrompt`)
- **Verification Test Suites**: `tests/test_workspace.py` (greenfield test suite to be created), `tests/test_db.py`, `tests/test_bot.py`, `tests/test_commands.py`, `tests/test_messages.py`, `tests/test_intake.py`, `tests/test_tasks.py`, `tests/test_projects.py`, `tests/test_turn_runner.py`

## Requirements

### Requirement: Home Anchor & Boot-Time Topic Binding Preservation
The Gateway boot lifecycle (`src/bot.py`) and State Database module (`src/db.py`) MUST keep `PROJECT_DIR` as the Home Anchor hosting `.gateway/state.db` (`DB_PATH`) and MUST preserve existing non-empty Topic Bindings across Gateway restarts when `LOCK_SINGLE_PROJECT` is `False` (default). During `post_init`, `db.sync_all_topics_workspace()` MUST honor `LOCK_SINGLE_PROJECT`: when `False` (default), it MUST preserve all existing non-null, non-empty `workspace_path` values along with their `conversation_id`, `last_synced_step_index`, and `updated_at`, while backfilling only `NULL`, empty, or whitespace-only `workspace_path` rows to `str(config.PROJECT_DIR)` (resetting `conversation_id = None` and `last_synced_step_index = 0` on backfilled rows). When `LOCK_SINGLE_PROJECT` is `True`, `sync_all_topics_workspace()` MUST enforce strict ADR-0003 behavior by overwriting every Topic whose `workspace_path` differs from `PROJECT_DIR` (after trailing-slash normalization) to `str(config.PROJECT_DIR)` and resetting its `conversation_id` and `last_synced_step_index`. In `post_init`, `BotCommand("bind", ...)` MUST be registered in Telegram's command menu (`set_my_commands`) when `LOCK_SINGLE_PROJECT` is `False` and omitted from the menu when `LOCK_SINGLE_PROJECT` is `True`, while `build_application` MUST always register `CommandHandler("bind", ...)` and `CallbackQueryHandler(..., pattern=r"^bind_(confirm|cancel):")`.

#### Scenario: [BOOT-01] Gateway boot preserves custom per-topic bindings when LOCK_SINGLE_PROJECT is False
- GIVEN a State Database at `PROJECT_DIR/.gateway/state.db` containing Topic `(chat_id=-1001, thread_id=42)` bound to `"~/agy-workspaces/marketing"` with `conversation_id="conv-mkt-42"` and `last_synced_step_index=7`, and Topic `(chat_id=-1001, thread_id=43)` bound to `"/var/www/site"` with `conversation_id="conv-web-43"` and `last_synced_step_index=3`
- AND `config.LOCK_SINGLE_PROJECT` evaluates to `False`
- WHEN `bot.post_init(application)` initializes the Gateway and executes boot-time synchronization
- THEN `.gateway/state.db` MUST remain anchored under `config.PROJECT_DIR`
- AND Topic `42` MUST retain `workspace_path="~/agy-workspaces/marketing"` (resolved path), `conversation_id="conv-mkt-42"`, and `last_synced_step_index=7`
- AND Topic `43` MUST retain `workspace_path="/var/www/site"` (resolved path), `conversation_id="conv-web-43"`, and `last_synced_step_index=3`
- AND `set_my_commands` MUST include the `bind` `BotCommand`.

#### Scenario: [BOOT-02] Boot-time synchronization backfills unbound or NULL topics to PROJECT_DIR without overwriting bound topics
- GIVEN a State Database containing a bound Topic `(chat_id=-1001, thread_id=10)` with `workspace_path="/srv/ws/backend"` and `conversation_id="conv-10"`, alongside legacy/unbound Topics `(chat_id=-1001, thread_id=11)` with `workspace_path=""`, `(chat_id=-1001, thread_id=12)` with `workspace_path=NULL` and `conversation_id="stale-12"`, and `(chat_id=-1001, thread_id=13)` with `workspace_path="   "`
- AND `config.LOCK_SINGLE_PROJECT` is `False`
- WHEN `db.sync_all_topics_workspace(str(config.PROJECT_DIR))` executes at boot
- THEN Topic `10` MUST retain its `workspace_path`, `conversation_id="conv-10"`, and `last_synced_step_index` unmodified
- AND Topics `11`, `12`, and `13` MUST be backfilled to `workspace_path=str(config.PROJECT_DIR)` with `conversation_id=None` and `last_synced_step_index=0`.

#### Scenario: [BOOT-03] LOCK_SINGLE_PROJECT=true restores strict ADR-0003 boot synchronization
- GIVEN a State Database containing Topic `101` bound to `"/srv/ws/marketing"` with `conversation_id="conv-mkt"`, and Topic `102` already at `str(config.PROJECT_DIR)` with `conversation_id="conv-def"` and `last_synced_step_index=4`
- AND `config.LOCK_SINGLE_PROJECT` evaluates to `True`
- WHEN `bot.post_init(application)` executes boot initialization
- THEN Topic `101` MUST be overwritten to `workspace_path=str(config.PROJECT_DIR)` with `conversation_id=None` and `last_synced_step_index=0`
- AND Topic `102` MUST preserve `conversation_id="conv-def"` and `last_synced_step_index=4`
- AND `set_my_commands` MUST omit `bind` from the registered menu commands.

#### Scenario: [EDGE-BOOT-01] Trailing-slash normalization and repeated boot syncs remain idempotent
- GIVEN a Topic bound to `"/srv/ws/marketing/"` (with trailing slash) and `config.LOCK_SINGLE_PROJECT` set to `True` with `PROJECT_DIR="/srv/ws/marketing"`, OR a Topic bound to `"/srv/ws/other"` with `config.LOCK_SINGLE_PROJECT` set to `False`
- WHEN `db.sync_all_topics_workspace(config.PROJECT_DIR)` runs twice in succession
- THEN trailing slashes MUST normalize identically without resetting `conversation_id`, `last_synced_step_index`, or mutating `updated_at` unnecessarily.

#### Scenario: [ERR-BOOT-01] Unwritable PROJECT_DIR or Telegram set_my_commands failure during post_init degrades safely
- GIVEN `config.PROJECT_DIR.mkdir` raises `OSError("Permission denied")` or `application.bot.set_my_commands` raises `TelegramError("Network timeout")`
- WHEN `bot.post_init(application)` runs
- THEN the exception MUST be caught and logged on `config.logger`
- AND `post_init` MUST NOT raise an unhandled exception aborting Gateway startup.

### Requirement: Strict Workspace Root Containment Jail & Shorthand Path Resolution
The workspace resolution module (`src/workspace.py`) MUST resolve and validate candidate paths for `/bind` and `/new --dir` against a strict containment jail before any directory creation, Confirmation Gate prompt, or State Database mutation occurs. Relative shorthand inputs (such as `"marketing"` or nested `"team/app"`) MUST resolve beneath `config.WORKSPACE_ROOT`; tilde-prefixed inputs (`"~/..."`) MUST expand against `config.USER_HOME_DIR`; and absolute paths MUST resolve via `Path.resolve()` (realpath traversal resolution). Resolved paths MUST be accepted ONLY if they are NOT a dangerous or protected system path (`/` and `/etc`, `/usr`, `/bin`, `/sbin`, `/lib`, `/lib64`, `/sys`, `/proc`, `/dev`, `/boot`, `/root`, `/var`, and descendants of protected system roots), are NOT `config.USER_HOME_DIR` itself, are NOT a regular file or broken symbolic link, and satisfy at least one containment rule: (a) a strict proper subdirectory beneath `config.WORKSPACE_ROOT.resolve()`, (b) equal to or beneath an allowed path in `config.ALLOWED_WORKSPACE_ROOTS`, or (c) exact equality with the Home Anchor `config.PROJECT_DIR.resolve()`. Any path containing null bytes, control characters, `".."` path segments, foreign user tilde (`~otheruser/...`), `"."` shorthand, escaping symbolic links, or out-of-bounds directories MUST raise `WorkspaceContainmentError`.

#### Scenario: [JAIL-01] Shorthand single-segment and nested relative paths resolve inside WORKSPACE_ROOT
- GIVEN `config.WORKSPACE_ROOT` configured as `~/agy-workspaces`
- WHEN `resolve_workspace_target("marketing")` and `resolve_workspace_target("team/app/")` are called
- THEN `"marketing"` MUST resolve to `(config.WORKSPACE_ROOT / "marketing").resolve()` with `matched_root == config.WORKSPACE_ROOT.resolve()`
- AND `"team/app/"` MUST resolve to `(config.WORKSPACE_ROOT / "team" / "app").resolve()` with `exists` reflecting whether the directory exists on disk.

#### Scenario: [JAIL-02] Absolute and tilde paths resolve cleanly inside ALLOWED_WORKSPACE_ROOTS and Home Anchor
- GIVEN `config.WORKSPACE_ROOT` at `~/agy-workspaces`, `config.PROJECT_DIR` at `/srv/anchors/default`, and `config.ALLOWED_WORKSPACE_ROOTS = (Path("/var/www"),)`
- WHEN `resolve_workspace_target("~/agy-workspaces/docs")`, `resolve_workspace_target("/var/www/client-a")`, and `resolve_workspace_target("/srv/anchors/default")` are called
- THEN all three targets MUST pass containment validation
- AND `"/srv/anchors/default"` MUST set `is_home_anchor = True` even though it resides outside `WORKSPACE_ROOT`.

#### Scenario: [EDGE-JAIL-01] Symbolic link inside WORKSPACE_ROOT pointing into ALLOWED_WORKSPACE_ROOTS resolves canonically
- GIVEN a symbolic link `~/agy-workspaces/site-link` pointing to `/var/www/site` where `/var/www` is explicitly listed in `config.ALLOWED_WORKSPACE_ROOTS`
- WHEN `resolve_workspace_target("site-link")` executes
- THEN realpath resolution MUST resolve the target to `Path("/var/www/site").resolve()`
- AND containment validation MUST accept the canonical target because `/var/www` is in `ALLOWED_WORKSPACE_ROOTS`.

#### Scenario: [EDGE-JAIL-02] Folder names containing spaces, Unicode, and mixed case inside WORKSPACE_ROOT resolve and normalize cleanly
- GIVEN `config.WORKSPACE_ROOT` configured at `~/agy-workspaces`
- AND existing directories `${WORKSPACE_ROOT}/Project Alpha`, `${WORKSPACE_ROOT}/proyek-utama`, and `${WORKSPACE_ROOT}/team/Design Sprint`
- WHEN `resolve_workspace_target("Project Alpha")`, `resolve_workspace_target("proyek-utama")`, and `resolve_workspace_target("team/Design Sprint")` are called
- THEN all targets MUST pass containment validation without path splitting corruption
- AND each returned `ResolvedWorkspace` MUST maintain exact canonical casing and path resolution.

#### Scenario: [ERR-JAIL-01] Path traversal segments, control bytes, foreign tildes, and empty or dot shorthand are rejected
- GIVEN malicious or malformed path inputs including `"../secret"`, `"marketing/../../etc"`, `"~/agy-workspaces/../.ssh"`, `"~root/.ssh"`, `"."`, `""`, `"   "`, `"proj\x00dir"`, and `"~"`
- WHEN `resolve_workspace_target` evaluates each input
- THEN every input MUST raise `WorkspaceContainmentError` immediately before filesystem creation or State Database access.

#### Scenario: [ERR-JAIL-02] Out-of-bounds paths, bare WORKSPACE_ROOT, and protected system roots are rejected
- GIVEN `config.WORKSPACE_ROOT` at `~/agy-workspaces`, `config.PROJECT_DIR` at `~/agy-workspaces/default`, and empty `config.ALLOWED_WORKSPACE_ROOTS`
- WHEN `resolve_workspace_target` evaluates `"/etc/systemd"`, `"/"`, `"/var"`, `"/tmp/unlisted"`, `str(config.USER_HOME_DIR)`, and `str(config.WORKSPACE_ROOT)`
- THEN every input MUST raise `WorkspaceContainmentError` explaining the containment boundary and `ALLOWED_WORKSPACE_ROOTS` configuration requirement.

#### Scenario: [ERR-JAIL-03] Escaping symbolic links, broken symbolic links, and regular files are rejected fail-closed
- GIVEN an existing symbolic link `~/agy-workspaces/escape` pointing to `/etc`, a broken symbolic link `~/agy-workspaces/dangling` pointing to `~/agy-workspaces/missing-target`, and a regular file `~/agy-workspaces/README.md`
- WHEN `resolve_workspace_target` evaluates `"escape"`, `"escape/sub"`, `"dangling"`, and `"README.md"`
- THEN `"escape"` and `"escape/sub"` MUST raise `WorkspaceContainmentError` because realpath escapes containment into `/etc`
- AND `"dangling"` and `"README.md"` MUST raise `WorkspaceContainmentError` rejecting non-directory / broken link targets.

### Requirement: Topic Binding Command (`/bind`), Inspection, Dual-Context Scope & Session Reset
The Command Handler (`src/handlers/commands.py`) and State Database (`src/db.py`) MUST implement `/bind` to inspect or change the active Target Project for a Topic across both Forum Supergroup Topics (`thread_id > 0`) and 1-on-1 Flat DMs (`thread_id = 0` when `is_threaded_mode(...)` is `False`). Every `/bind` command call MUST verify `check_auth(update)` first and reject Forum Supergroup Threaded Roots (`is_threaded_mode(...)` is `True` and `thread_id == 0`) with an actionable notice directing the user to a Topic tab or `/new <title> --dir <path>`. When `config.LOCK_SINGLE_PROJECT` is `True`, `/bind` MUST fail closed with an informative Single-Project Mode notice without mutating `state.db`. When invoked without arguments in a valid Topic, `/bind` MUST read-only inspect and reply with the Topic's active Target Project, Home Anchor (`PROJECT_DIR`), `WORKSPACE_ROOT`, and `ALLOWED_WORKSPACE_ROOTS`. When invoked with a target path, `/bind` MUST reject execution while `topic_queue.is_active(thread_id, chat_id=chat_id)` or `topic_queue.queue_size(thread_id, chat_id=chat_id) > 0` (mid-turn guard). Switching to an existing contained directory distinct from the Topic's current `workspace_path` MUST atomically invoke `db.bind_topic_workspace(chat_id, thread_id, target_path)` to persist the new `workspace_path`, reset `conversation_id = None` and `last_synced_step_index = 0` in `state.db` (inserting a new row with `topic_name="General"` for `thread_id == 0` or `f"Topic-{thread_id}"` for `thread_id > 0`, `model=config.DEFAULT_MODEL`, and `effort=config.DEFAULT_EFFORT` if the Topic is not yet registered, or preserving `topic_name`, `model`, and `effort` if already registered), and clear any pending directive in `PendingDirectiveTracker` for `(chat_id, thread_id)`. Re-binding to the already active resolved Target Project MUST be an idempotent no-op preserving `conversation_id` and `last_synced_step_index`. In addition, `status_handler` (`/status`) and `help_handler` (`/help`) MUST reflect the Topic's active bound Target Project, `project_id`, and `Agent Profile` (`parse_agent_profile`), noting the Home Anchor when distinct and warning if the bound directory is missing on disk.

#### Scenario: [BIND-01] Bare /bind inspects active Target Project, Home Anchor, and containment roots without DB mutation
- GIVEN a Forum Supergroup Topic `(chat_id=-1001, thread_id=42)` bound to `"~/agy-workspaces/marketing"` and `config.ALLOWED_WORKSPACE_ROOTS = (Path("/var/www"),)`
- AND a 1-on-1 Flat DM `(chat_id=500, thread_id=0)` not yet registered in `state.db` (defaulting to `PROJECT_DIR`)
- WHEN authorized users run bare `/bind` in each context
- THEN the reply in Topic `42` MUST display `"~/agy-workspaces/marketing"` (resolved) as the active Target Project, `PROJECT_DIR` as Home Anchor, `WORKSPACE_ROOT`, and `"/var/www"` under allowed roots
- AND the reply in Flat DM `500` MUST display `PROJECT_DIR` as the active Target Project without inserting an extraneous DB row.

#### Scenario: [BIND-02] Switching a Forum Topic to a different Target Project resets Session state atomically and updates /status
- GIVEN an authorized Forum Topic `(chat_id=-1001, thread_id=42)` currently bound to `PROJECT_DIR` with `conversation_id="conv-default"`, `last_synced_step_index=9`, `model="claude-sonnet-4-6"`, `effort="high"`, and a pending directive in `PendingDirectiveTracker`
- AND an existing directory `${WORKSPACE_ROOT}/marketing` containing `.agents/identity/SOUL.md` defining Agent Profile `"Marketing Lead"`
- WHEN the user sends `/bind marketing` while the Topic Queue for `(chat_id=-1001, thread_id=42)` is idle
- THEN `state.db` MUST atomically update `(chat_id=-1001, thread_id=42)` via `db.bind_topic_workspace` to `workspace_path=str((WORKSPACE_ROOT / "marketing").resolve())`, `conversation_id=None`, and `last_synced_step_index=0`
- AND `topic_name`, `model="claude-sonnet-4-6"`, and `effort="high"` MUST be preserved
- AND `PendingDirectiveTracker` for `(-1001, 42)` MUST be cleared
- AND invoking `/status` in Topic `42` MUST display `"marketing"`, its path, its `project_id`, and Agent Profile `"Marketing Lead"`.

#### Scenario: [BIND-03] 1-on-1 Flat DM /bind isolates Target Project per user chat_id without affecting other users or topics
- GIVEN two authorized 1-on-1 Flat DM users (`chat_id=101` and `chat_id=202`, both `thread_id=0`, `chat.type="private"`, `is_threaded_mode=False`)
- AND existing directories `${WORKSPACE_ROOT}/alpha` and `${WORKSPACE_ROOT}/beta`
- WHEN user `101` runs `/bind alpha` and user `202` runs `/bind beta`
- THEN `db.get_topic(101, 0)` MUST record `workspace_path` for `alpha` and `db.get_topic(202, 0)` MUST record `workspace_path` for `beta` independently without touching `PROJECT_DIR` or other Topics.

#### Scenario: [EDGE-BIND-01] Re-binding to the already active resolved Target Project is an idempotent no-op preserving conversation_id
- GIVEN Topic `(chat_id=-1001, thread_id=42)` bound to `str((WORKSPACE_ROOT / "marketing").resolve())` with `conversation_id="conv-mkt-active"` and `last_synced_step_index=12`
- WHEN the user runs `/bind marketing` or `/bind ~/agy-workspaces/marketing/` (or via an allowed symbolic link resolving to the exact same path)
- THEN the handler MUST confirm the Topic is already bound to `marketing`
- AND `conversation_id="conv-mkt-active"` and `last_synced_step_index=12` MUST remain completely untouched in `state.db`.

#### Scenario: [EDGE-BIND-02] Mid-turn guard isolates per-topic blocking without blocking concurrent idle topics
- GIVEN Forum Topic `(chat_id=-1001, thread_id=42)` has an actively running Turn (`topic_queue.is_active(42, chat_id=-1001) == True`), while sibling Topic `(chat_id=-1001, thread_id=43)` is idle
- WHEN the user sends `/bind marketing` in Topic `42` and `/bind marketing` in Topic `43`
- THEN Topic `42` MUST reject the binding switch with an actionable mid-turn notice without modifying `state.db`
- AND Topic `43` MUST bind to `marketing` immediately without interference.

#### Scenario: [EDGE-BIND-03] Switching Target Project in Flat DM preserves active model and effort while resetting session trajectory
- GIVEN an authorized 1-on-1 Flat DM `(chat_id=303, thread_id=0)` currently bound to `PROJECT_DIR` with `model="claude-opus-4-6-thinking"`, `effort="high"`, `conversation_id="conv-flat-prior"`, and `last_synced_step_index=15`
- AND an existing directory `${WORKSPACE_ROOT}/analytics`
- WHEN the user sends `/bind analytics`
- THEN `db.bind_topic_workspace` MUST update `(chat_id=303, thread_id=0)` to `workspace_path=str((WORKSPACE_ROOT / "analytics").resolve())`
- AND `conversation_id=None` and `last_synced_step_index=0` MUST be reset
- AND `model="claude-opus-4-6-thinking"` and `effort="high"` MUST be preserved in `state.db`.

#### Scenario: [ERR-BIND-01] Unauthorized user or Forum Supergroup Threaded Root /bind invocations are rejected
- GIVEN an unauthorized user (`user_id=99999`) or an authorized user in a Forum Supergroup Threaded Root (`chat.is_forum=True`, `thread_id=0`)
- WHEN `/bind marketing` or bare `/bind` is invoked
- THEN unauthorized requests MUST return silently with zero reply and zero DB mutations
- AND Forum Supergroup Threaded Root requests MUST reply with an actionable rejection guiding the user to a Topic tab or `/new <title> --dir <path>` without registering or mutating `(chat_id, 0)`.

#### Scenario: [ERR-BIND-02] LOCK_SINGLE_PROJECT=true and malformed /bind CLI arguments fail closed
- GIVEN `config.LOCK_SINGLE_PROJECT=True`, OR `config.LOCK_SINGLE_PROJECT=False` with malformed `/bind` arguments (`"/bind --create"`, `"/bind --unknown foo"`, `"/bind \"unclosed quote"`, `"/bind foo bar"`, `"/bind \"\""`, `"/bind \"   \""`)
- WHEN `commands.bind_handler(update, context)` executes
- THEN under `LOCK_SINGLE_PROJECT=True` the handler MUST reply with the Single-Project Mode lock notice and leave `state.db` untouched
- AND malformed arguments MUST reply with syntax validation guidance without creating directories or mutating `state.db`.

#### Scenario: [ERR-BIND-03] Queued Turn in Topic Queue blocks /bind even before subprocess execution starts
- GIVEN Topic `(chat_id=-1001, thread_id=42)` where `topic_queue.is_active(42, chat_id=-1001)` is `False` but `topic_queue.queue_size(42, chat_id=-1001) == 1` (Turn waiting on concurrency semaphore)
- WHEN an authorized user sends `/bind marketing` or `/bind new-proj --create` in Topic `42`
- THEN the mid-turn guard MUST reject `/bind` without creating directories, resetting `conversation_id`, or updating `workspace_path`.

### Requirement: Missing Directory Confirmation Gate & One-Step `--create` Provisioning
When `/bind <path>` resolves to a valid contained path that does not yet exist on disk and `--create` is not passed, `commands.bind_handler` MUST NOT create the directory automatically; instead it MUST register an in-memory `PendingBindRequest` (5-minute / 300-second TTL) keyed by an opaque cryptographically random token in `PendingBindTracker` and reply with an interactive Confirmation Gate keyboard containing `[📁 Buat Folder & Bind]` (`callback_data="bind_confirm:<token>"`) and `[❌ Batal]` (`callback_data="bind_cancel:<token>"`), keeping `callback_data` strictly within Telegram's 64-byte UTF-8 limit. `commands.bind_callback_handler` MUST verify `check_auth(update)`, look up and validate the token's existence and 300-second TTL, verify matching `(chat_id, thread_id, user_id)` scoping, atomically consume the single-use token before mutation, re-verify `LOCK_SINGLE_PROJECT`, the `Topic Queue` mid-turn guard, and containment boundaries at callback execution time, create the directory via `mkdir(parents=True, exist_ok=True)`, and atomically bind the Topic and reset Session coordinates if the target changed. Clicking `[❌ Batal]` MUST consume the token and dismiss the prompt without filesystem or State Database side effects. When `--create` is passed explicitly (`/bind <path> --create` or `/bind --create <path>`), `bind_handler` MUST validate `LOCK_SINGLE_PROJECT`, Threaded Root guard, mid-turn guard, and containment jail first, then create the missing directory immediately and bind the Topic in one step.

#### Scenario: [GATE-01] Missing contained directory pauses behind Confirmation Gate without creating filesystem folders
- GIVEN `${WORKSPACE_ROOT}/new-campaign` does not exist on disk and `LOCK_SINGLE_PROJECT` is `False`
- WHEN an authorized user (`user_id=123`) sends `/bind new-campaign` in Topic `(chat_id=-1001, thread_id=55)`
- THEN `${WORKSPACE_ROOT}/new-campaign` MUST NOT be created on disk
- AND `state.db` MUST NOT be mutated
- AND `safe_reply` MUST deliver a Confirmation Gate message naming the resolved target path with inline buttons `[📁 Buat Folder & Bind]` (`bind_confirm:<token>`) and `[❌ Batal]` (`bind_cancel:<token>`) each at most 64 bytes
- AND `PendingBindTracker` MUST record `(chat_id=-1001, thread_id=55, user_id=123, target_path)`.

#### Scenario: [GATE-02] Confirming Confirmation Gate creates directory, binds Topic, and resets Session coordinates
- GIVEN an active `PendingBindRequest` for `(chat_id=-1001, thread_id=55, user_id=123, target_path=${WORKSPACE_ROOT}/new-campaign)` and Topic `55` previously bound to `PROJECT_DIR` with `conversation_id="conv-old"`
- WHEN user `123` taps `[📁 Buat Folder & Bind]` in Topic `55` while no Turn is active or queued
- THEN `${WORKSPACE_ROOT}/new-campaign` MUST be created on disk
- AND Topic `55` in `state.db` MUST update `workspace_path` to `${WORKSPACE_ROOT}/new-campaign` with `conversation_id=None` and `last_synced_step_index=0`
- AND the confirmation message MUST be updated via `query.edit_message_text` (or `safe_edit_message_text`) confirming the new binding.

#### Scenario: [GATE-03] Explicit --create flag provisions missing contained directory and binds in one step
- GIVEN `${WORKSPACE_ROOT}/brand-new`, `${WORKSPACE_ROOT}/team/micro`, and `${WORKSPACE_ROOT}/nested proj` do not exist on disk
- WHEN an authorized user runs `/bind brand-new --create` in Topic `60`, `/bind --create team/micro` in Topic `61`, and `/bind "nested proj" --create` in Topic `62`
- THEN all three directories MUST pass containment validation first, be created on disk immediately without a Confirmation Gate keyboard, and persist as the respective Topic Bindings in `state.db`.

#### Scenario: [EDGE-GATE-01] Cancel button dismisses Confirmation Gate cleanly without filesystem or DB mutation
- GIVEN an active `PendingBindRequest` for `(chat_id=-1001, thread_id=55, user_id=123, target_path=${WORKSPACE_ROOT}/typo-dir)`
- WHEN user `123` taps `[❌ Batal]` (`bind_cancel:<token>`)
- THEN the pending token MUST be removed from `PendingBindTracker`
- AND `${WORKSPACE_ROOT}/typo-dir` MUST NOT exist on disk
- AND `state.db` MUST remain unchanged
- AND the Confirmation Gate message MUST be deleted or edited to indicate cancellation.

#### Scenario: [EDGE-GATE-02] Rapid concurrent duplicate clicks on confirm button execute atomically once
- GIVEN an active `PendingBindRequest` for `(chat_id=-1001, thread_id=55, user_id=123)`
- WHEN two `bind_confirm:<token>` callback updates arrive concurrently
- THEN atomic single-use consumption MUST allow exactly ONE callback to perform `mkdir` and Topic Binding
- AND the concurrent second callback MUST answer cleanly as already processed/expired without duplicate DB writes or errors.

#### Scenario: [EDGE-GATE-03] Confirmation Gate token expires after 5-minute TTL
- GIVEN a `PendingBindRequest` created at monotonic timestamp `T0`
- WHEN user `123` taps `[📁 Buat Folder & Bind]` at `T0 + 301` seconds
- THEN `PendingBindTracker` MUST reject and prune the expired token
- AND no directory MUST be created and `state.db` MUST remain untouched
- AND the callback MUST inform the user that the Confirmation Gate expired and to re-run `/bind`.

#### Scenario: [ERR-GATE-01] Unauthorized user, wrong user, wrong topic, or malformed callback token is rejected safely
- GIVEN an active `PendingBindRequest` initiated by authorized user `123` in `(chat_id=-1001, thread_id=55)`
- WHEN an unauthorized user (`user_id=999`), a different authorized user (`user_id=456`), a callback from `thread_id=99`, or a malformed `bind_confirm:` callback is received
- THEN the callback MUST be rejected with a clear alert/answer without creating any directory or updating `state.db`
- AND the original `PendingBindRequest` owned by user `123` in Topic `55` MUST remain intact on user/topic mismatch.

#### Scenario: [ERR-GATE-02] Mid-turn Turn started after Confirmation Gate creation blocks callback execution
- GIVEN an active `PendingBindRequest` created while Topic `55` was idle
- AND a Turn subsequently begins executing or enters `topic_queue` for `(chat_id=-1001, thread_id=55)` before the user clicks confirm
- WHEN user `123` taps `[📁 Buat Folder & Bind]`
- THEN `bind_callback_handler` MUST detect `topic_queue.is_active` / `queue_size > 0` at callback execution time
- AND MUST abort without creating the directory or modifying `state.db`, informing the user of the active Turn.

#### Scenario: [ERR-GATE-03] PermissionError during mkdir or --create containment violation leaves State Database untouched
- GIVEN `Path.mkdir` raises `PermissionError("Read-only filesystem")` during Confirmation Gate confirm or `/bind new-dir --create`, OR `/bind /etc/evil --create` fails containment
- WHEN the handler processes the request
- THEN `/bind /etc/evil --create` MUST reject before touching the filesystem
- AND `PermissionError` MUST be caught, logged, and reported to the user
- AND `state.db` (`workspace_path`, `conversation_id`, `last_synced_step_index`) MUST remain completely unmodified.

#### Scenario: [ERR-GATE-04] Telegram API errors when deleting or editing Confirmation Gate message are caught gracefully
- GIVEN `query.answer`, `query.edit_message_text`, or `query.message.delete` raises `TelegramError` / `NetworkError` / `BadRequest` during `bind_callback_handler`
- WHEN the user confirms or cancels a valid `PendingBindRequest`
- THEN the Telegram error MUST be caught and logged as a warning without crashing the handler or leaving orphaned tokens.

#### Scenario: [ERR-GATE-05] LOCK_SINGLE_PROJECT=True at callback execution time rejects pending confirmation token
- GIVEN an active `PendingBindRequest` for `${WORKSPACE_ROOT}/marketing-campaign` created when `LOCK_SINGLE_PROJECT` was `False`
- AND `config.LOCK_SINGLE_PROJECT` was subsequently reloaded or toggled to `True` before the user clicked confirm
- WHEN user `123` taps `[📁 Buat Folder & Bind]`
- THEN `commands.bind_callback_handler` MUST re-verify `LOCK_SINGLE_PROJECT` and reject the callback execution
- AND the pending token MUST be consumed and invalidated
- AND `${WORKSPACE_ROOT}/marketing-campaign` MUST NOT be created on disk
- AND `state.db` MUST remain unmodified
- AND the user MUST receive an actionable Single-Project Mode notice.

### Requirement: Session Creation Directory Binding (`/new --dir`)
The `/new` command handler (`commands.new_handler` in `src/handlers/commands.py`) MUST support optional `--dir <path>` (including `--dir=<path>` and quoted paths) and `--create` flags in any position relative to multi-word session titles (such as `/new Refactor Auth --dir backend`, `/new --dir backend Refactor Auth`, `/new --dir backend`, or `/new Audit --dir new-proj --create`) across both Forum Supergroups and 1-on-1 Flat DMs. Argument parsing MUST validate flag syntax, enforce `LOCK_SINGLE_PROJECT`, resolve `--dir` through the containment jail, and verify directory existence (or create it when `--create` is explicitly specified) STRICTLY BEFORE calling `context.bot.create_forum_topic` in Forum Supergroups or draining/resetting `(chat_id, 0)` in 1-on-1 Flat DMs. When `--dir` is omitted: in Forum Supergroups `/new` MUST continue defaulting to `config.PROJECT_DIR`; in 1-on-1 Flat DMs `/new` MUST preserve `(chat_id, 0)`'s existing valid bound `workspace_path` when `LOCK_SINGLE_PROJECT` is `False` (falling back to `PROJECT_DIR` when unbound or locked). When a title is omitted alongside `--dir <path>`, the default title MUST derive from the bound Target Project name (`<Target_Project.name> (New Session)`), preserving `ForceReply` title prompting in Forum Supergroups.

#### Scenario: [NEWDIR-01] Forum Supergroup /new --dir creates new topic bound to target directory regardless of flag placement
- GIVEN an authorized user in a Forum Supergroup (`chat.is_forum=True`) and an existing `${WORKSPACE_ROOT}/backend` directory
- WHEN the user executes `/new Refactor Auth --dir backend` (or `/new --dir backend Refactor Auth`) from Threaded Root or an existing topic
- THEN `create_forum_topic` MUST be called with `name="Refactor Auth"`
- AND `state.db` MUST persist the newly returned `thread_id` with `workspace_path=str((WORKSPACE_ROOT / "backend").resolve())`, `conversation_id=None`, and `last_synced_step_index=0`
- AND the welcome banner in the new topic MUST display Target Project `"backend"` and its resolved path.

#### Scenario: [NEWDIR-02] 1-on-1 Flat DM /new --dir performs Flat Session Refresh bound to target directory
- GIVEN an authorized user in a 1-on-1 Flat DM (`chat.type="private"`, `is_threaded_mode=False`) with an active Session at `(chat_id=101, thread_id=0)` bound to `PROJECT_DIR` and `conversation_id="conv-prev"`
- AND an existing `${WORKSPACE_ROOT}/backend` directory
- WHEN the user sends `/new API Sprint --dir backend`
- THEN `topic_queue.drain(0, chat_id=101)` and `agentapi.delete_conversation("conv-prev")` MUST run
- AND `context.bot.create_forum_topic` MUST NOT be called
- AND `(chat_id=101, thread_id=0)` in `state.db` MUST update to `topic_name="API Sprint"`, `workspace_path=str((WORKSPACE_ROOT / "backend").resolve())`, `conversation_id=None`, and `last_synced_step_index=0`
- AND the Flat Session Refresh confirmation MUST display `"backend"` as Target Project.

#### Scenario: [NEWDIR-03] /new --dir with --create provisions new contained directory before topic creation or flat reset
- GIVEN `${WORKSPACE_ROOT}/fresh-service`, `${WORKSPACE_ROOT}/team/proto`, and `${WORKSPACE_ROOT}/fresh-app` do not exist on disk and `LOCK_SINGLE_PROJECT` is `False`
- WHEN authorized users run `/new Service Bootstrap --dir fresh-service --create`, `/new --create --dir team/proto Prototype`, and `/new --dir=fresh-app --create Standalone App` in Forum Supergroups or Flat DMs
- THEN all directories MUST pass containment validation and be created on disk before topic creation or flat reset
- AND the created or refreshed Topics MUST bind to their respective resolved paths.

#### Scenario: [EDGE-NEWDIR-01] /new --dir without title derives Target Project session name and Flat DM /new preserves existing binding
- GIVEN `${WORKSPACE_ROOT}/backend` exists on disk, and a Flat DM user `(chat_id=101, thread_id=0)` is already bound to `${WORKSPACE_ROOT}/marketing`
- WHEN a Forum Supergroup user sends `/new --dir backend` (no title) AND the Flat DM user sends `/new Next Campaign` (no `--dir`)
- THEN the Forum Supergroup topic MUST be named `"backend (New Session)"`, bound to `backend`, and trigger `ForceReply` for a custom title
- AND the Flat DM Session refresh MUST preserve `workspace_path=str((WORKSPACE_ROOT / "marketing").resolve())` while resetting `conversation_id=None`.

#### Scenario: [EDGE-NEWDIR-02] Late-arriving forum_topic_created event preserves custom workspace_path under Opportunistic Placeholder Reconciliation
- GIVEN a new Topic created via `/new Feature X --dir backend` bound in `state.db` to `str((WORKSPACE_ROOT / "backend").resolve())` with `thread_id=77`
- WHEN Telegram subsequently delivers the native `forum_topic_created` service message to `topics.topic_created_handler`
- THEN `topic_created_handler` MUST detect the pre-existing topic registration in `state.db`
- AND MUST NOT overwrite `workspace_path` to `PROJECT_DIR`
- AND Topic `77` MUST remain bound to `backend` with `conversation_id=None` and `last_synced_step_index=0`.

#### Scenario: [ERR-NEWDIR-01] Out-of-bounds --dir or missing directory without --create fails closed without orphaned topics or session loss
- GIVEN a Forum Supergroup and a Flat DM with active session `conversation_id="conv-keep"` at `(chat_id=101, thread_id=0)`
- WHEN a user executes `/new Bad Task --dir ../../etc` or `/new Typo Task --dir missing-dir` (without `--create`)
- THEN `context.bot.create_forum_topic`, `topic_queue.drain`, and `agentapi.delete_conversation` MUST NOT be called
- AND no directory MUST be created and `state.db` MUST remain intact (including `conversation_id="conv-keep"`)
- AND an explicit error reply MUST guide the user (mentioning `--create` when missing-but-contained).

#### Scenario: [ERR-NEWDIR-02] Malformed /new --dir flags or LOCK_SINGLE_PROJECT=true fail closed cleanly
- GIVEN invocations `/new Task --dir`, `/new --dir=`, `/new Task --dir ""`, `/new Task --dir "   "`, `/new Task --dir a --dir b`, `/new Task --create` (without `--dir`), or `/new Task --dir backend` when `LOCK_SINGLE_PROJECT=True`
- WHEN `commands.new_handler(update, context)` parses and validates arguments
- THEN every case MUST fail closed with an actionable error reply before calling `create_forum_topic`, draining queues, or modifying `state.db`.

#### Scenario: [ERR-NEWDIR-03] PermissionError during /new --dir --create or Telegram create_forum_topic failure preserves clean state
- GIVEN `Path.mkdir` raises `PermissionError` during `/new Task --dir blocked --create`, OR `context.bot.create_forum_topic` raises `BadRequest`/`NetworkError` after `--dir` resolves
- WHEN `commands.new_handler` executes
- THEN a `PermissionError` MUST abort before `create_forum_topic` is invoked
- AND a Telegram `create_forum_topic` failure MUST NOT register an invalid `thread_id` in `state.db`.

### Requirement: Turn Execution Containment & Missing Bound Directory Fail-Safe
Before spawning the `agy` Subprocess Runner for any Turn, `TopicQueue` (`src/tasks.py`) and `TurnRunner.run_turn` (`src/turn_runner.py`) MUST resolve and enforce the Topic's Target Project boundary according to `config.LOCK_SINGLE_PROJECT`. When `LOCK_SINGLE_PROJECT` is `True`, `TopicQueue` MUST enforce strict ADR-0003 containment against `PROJECT_DIR` (falling back to `str(config.PROJECT_DIR)`). When `LOCK_SINGLE_PROJECT` is `False`, `TopicQueue` MUST resolve `topic["workspace_path"]` against `get_allowed_containment_roots()` (`WORKSPACE_ROOT` subdirectories, `ALLOWED_WORKSPACE_ROOTS`, and `PROJECT_DIR` exact/child) and pass the resolved Target Project path as `cwd` and `session.workspace_path` to `TurnRunner.run_turn`, ensuring `agentapi.get_antigravity_env(workspace_path=working_dir)` and `projects.get_or_create_project_id(working_dir)` configure `--add-dir`, `--project`, and `ANTIGRAVITY_PROJECT_ID` for that bound Target Project. If a Topic is bound to a Target Project distinct from `PROJECT_DIR` and that directory is missing on disk, is not a directory, is inaccessible (`PermissionError` / `OSError`), or no longer satisfies containment (e.g., via an external symbolic link swap or removal from `ALLOWED_WORKSPACE_ROOTS`), `TopicQueue` MUST fail closed before calling `runner.run_turn` (and `TurnRunner.run_turn` MUST NOT recreate a missing non-`PROJECT_DIR` bound directory via `mkdir`), MUST notify the Topic via `sink.on_error(...)` with instructions to re-bind via `/bind`, and MUST clear any `⚡` reaction on the user's message.

#### Scenario: [TURN-BIND-01] Bound Topic executes Subprocess Runner in bound Target Project with matching project ID
- GIVEN Topic `(chat_id=-1001, thread_id=42)` bound to existing `${WORKSPACE_ROOT}/marketing` and `LOCK_SINGLE_PROJECT=False`
- WHEN a prompt is dispatched through `TopicQueue` for Topic `42`
- THEN `TopicQueue` MUST invoke `TurnRunner.run_turn` with `cwd == str((WORKSPACE_ROOT / "marketing").resolve())` and `session.workspace_path == str((WORKSPACE_ROOT / "marketing").resolve())`
- AND the Subprocess Runner process MUST be launched with `cwd`, `--add-dir`, `--project`, and `ANTIGRAVITY_PROJECT_ID` resolved for `marketing`.

#### Scenario: [TURN-BIND-02] Topic bound under ALLOWED_WORKSPACE_ROOTS executes without falling back to PROJECT_DIR
- GIVEN `config.ALLOWED_WORKSPACE_ROOTS = (Path("/var/www"),)` and Topic `(chat_id=-1001, thread_id=43)` bound to an existing directory `/var/www/client-a` outside `PROJECT_DIR`
- WHEN a Turn executes for Topic `43`
- THEN `TopicQueue` MUST NOT clamp or fall back to `PROJECT_DIR`
- AND `TurnRunner.run_turn` MUST run in `"/var/www/client-a"` (resolved).

#### Scenario: [EDGE-TURN-BIND-01] Default Home Anchor or unbound Topic continues executing inside PROJECT_DIR
- GIVEN an unbound Topic or a Topic bound to `str(config.PROJECT_DIR)`
- WHEN a Turn executes through `TopicQueue`
- THEN `TopicQueue` MUST resolve workspace to `str(config.PROJECT_DIR.resolve())` and run the Turn inside `PROJECT_DIR`.

#### Scenario: [ERR-TURN-BIND-01] Externally deleted or file-replaced bound directory fails closed without falling back or recreating folder
- GIVEN Topic `(chat_id=-1001, thread_id=42)` bound in `state.db` to `${WORKSPACE_ROOT}/marketing` (distinct from `PROJECT_DIR`)
- AND `${WORKSPACE_ROOT}/marketing` was subsequently deleted from disk (or replaced with a regular file) before Turn execution starts
- WHEN `TopicQueue` executes the queued Turn (or `TurnRunner.run_turn` runs with a missing non-default directory)
- THEN `TurnRunner` MUST NOT spawn `agy` in `PROJECT_DIR` and MUST NOT recreate `${WORKSPACE_ROOT}/marketing` via `mkdir`
- AND `sink.on_error` MUST be called with an actionable message naming the missing path and suggesting `/bind <path> --create` or `/bind default`
- AND the `⚡` reaction on `prompt.user_message_id` MUST be cleared.

#### Scenario: [ERR-TURN-BIND-02] Post-bind containment escape or PermissionError on bound directory fails closed safely
- GIVEN Topic `(chat_id=-1001, thread_id=42)` whose stored `workspace_path` now resolves outside containment (e.g., symbolic link swapped to `/etc` or root removed from `ALLOWED_WORKSPACE_ROOTS`) or lacks directory read/execute permissions (`PermissionError`)
- WHEN `TopicQueue` evaluates the Target Project
- THEN the Turn MUST abort before spawning `agy`, invoke `sink.on_error(...)`, clear the user message reaction, and log a security/filesystem warning without crashing the queue consumer loop.

### Requirement: Per-Project Upload Isolation & `.gitignore` Hygiene
The Intake module (`src/intake.py`), message router (`src/handlers/messages.py`), and workspace helpers (`src/workspace.py`) MUST dynamically isolate all incoming Telegram documents, photos, multi-part albums (`media_group_id`), and temporary voice notes for a Topic `(chat_id, thread_id)` inside `<Bound_Target_Project>/.gateway/uploads/` rather than writing into a single shared `config.UPLOADS_DIR` when `LOCK_SINGLE_PROJECT` is `False`. `MessageIntake` MUST resolve a topic-scoped `UploadStorage` instance per incoming message and bind each media group buffer to its Topic's own `UploadStorage` without mutating a shared global storage across concurrent Topics. Before creating `.gateway/uploads/` for a Topic bound outside `PROJECT_DIR`, Intake MUST verify that `<Bound_Target_Project>` passes containment and already exists as an accessible directory (failing closed without recreating deleted bound directories via `mkdir(parents=True)`). Whenever `.gateway/uploads/` is initialized inside `<Bound_Target_Project>`, `ensure_project_gateway_gitignore(<Bound_Target_Project>)` MUST automatically ensure `.gateway/` is listed in `<Bound_Target_Project>/.gitignore` without duplicating existing `.gateway` / `.gateway/` / `/.gateway/` entries or clobbering existing rules, while handling read-only `.gitignore` `PermissionError` / `OSError` safely by recording a warning log without aborting upload ingestion.

#### Scenario: [UPLOAD-01] Document, photo, and multi-part album in bound Topic persist inside Bound Target Project uploads
- GIVEN Forum Topic `(chat_id=-1001, thread_id=42)` bound to existing `${WORKSPACE_ROOT}/marketing`, distinct from Home Anchor `PROJECT_DIR`
- WHEN an authorized user uploads a single document (`report.pdf`), a single photo, or a multi-photo album (`media_group_id`) to Topic `42`
- THEN every downloaded file and synthesized `IngestedPrompt` `files` entry MUST reside strictly under `(WORKSPACE_ROOT / "marketing" / ".gateway" / "uploads").resolve()`
- AND `PROJECT_DIR / ".gateway" / "uploads"` MUST remain completely empty of Topic `42`'s files.

#### Scenario: [UPLOAD-02] Voice note downloads temporarily into Bound Target Project uploads and cleans up post-transcription
- GIVEN Topic `(chat_id=-1001, thread_id=42)` bound to `${WORKSPACE_ROOT}/marketing`
- WHEN an authorized user sends a voice note in Topic `42`
- THEN the temporary `.oga` audio asset MUST download to `(WORKSPACE_ROOT / "marketing" / ".gateway" / "uploads" / f"voice_{file_id}.oga").resolve()`
- AND MUST be deleted in `finally` cleanup after transcription completes or fails without touching `PROJECT_DIR/.gateway/uploads`.

#### Scenario: [UPLOAD-03] Bound Target Project .gitignore automatically ignores .gateway/ idempotently without clobbering rules
- GIVEN `<Bound_Target_Project>` has either (a) no `.gitignore`, (b) an existing `.gitignore` containing `"node_modules/\n.env"` (without trailing newline), or (c) an existing `.gitignore` already containing `".gateway/"` or `".gateway"`
- WHEN `ensure_project_gateway_gitignore(<Bound_Target_Project>)` runs during upload storage initialization
- THEN case (a) MUST create `.gitignore` containing `".gateway/\n"`
- AND case (b) MUST preserve `"node_modules/"` and `".env"` intact and append `".gateway/\n"` cleanly on its own line
- AND case (c) MUST leave `.gitignore` byte-for-byte unchanged without inserting duplicate `.gateway/` entries.

#### Scenario: [EDGE-UPLOAD-01] Concurrent multi-part albums and documents across differently bound Topics do not bleed
- GIVEN Topic `42` bound to `${WORKSPACE_ROOT}/marketing` and Topic `43` bound to `${WORKSPACE_ROOT}/backend`
- WHEN multi-part album `"mg_mkt"` arrives in Topic `42` and concurrently multi-part album `"mg_be"` arrives in Topic `43` within the 0.6-second debounce window
- THEN `"mg_mkt"` files MUST download strictly into `marketing/.gateway/uploads/` and `"mg_be"` files MUST download strictly into `backend/.gateway/uploads/`
- AND neither topic's `UploadStorage` or `IngestedPrompt.files` MUST observe or leak files from the sibling topic.

#### Scenario: [ERR-UPLOAD-01] Read-only .gitignore PermissionError records warning log without aborting upload ingestion
- GIVEN `<Bound_Target_Project>/.gitignore` is read-only (or `Path.write_text` raises `PermissionError`) while `<Bound_Target_Project>/.gateway/uploads/` is writable
- WHEN a user uploads a document to that bound Topic
- THEN `ensure_project_gateway_gitignore` MUST catch the `PermissionError`/`OSError` and record a warning log on `agy-telemote`
- AND the document MUST still download into `<Bound_Target_Project>/.gateway/uploads/` and dispatch the `IngestedPrompt` normally.

#### Scenario: [ERR-UPLOAD-02] Externally deleted bound directory or unwritable uploads directory fails closed without writing to Home Anchor
- GIVEN Topic `42` bound to `${WORKSPACE_ROOT}/marketing`, and `${WORKSPACE_ROOT}/marketing` was deleted from disk (or `.gateway/uploads` raises `PermissionError` on `mkdir`)
- WHEN a user sends a document, photo, or voice note in Topic `42`
- THEN Intake / `message_router` MUST fail closed, notify the user with an actionable error message, and clear the `⚡` reaction
- AND MUST NOT recreate `${WORKSPACE_ROOT}/marketing` on disk via `mkdir(parents=True)`
- AND MUST NOT fall back to writing Topic `42`'s files into `PROJECT_DIR/.gateway/uploads/`.
