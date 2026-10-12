Status: ready-for-agent

# Specification: Telegram DM Threaded Mode Support & Composite Topic Relational Identity

## Primary Sources & Context References

- **Research Notes**: [docs/research/telegram-dm-topics-analysis.md](file:///srv/agy-workspaces/booster/agy-telemote/docs/research/telegram-dm-topics-analysis.md)
- **Governing ADRs**:
  - [ADR-0009 in docs/adr/](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0009-adaptive-dm-threaded-mode-and-composite-topic-identity.md) (Adaptive DM Threaded Mode Support and Composite Topic Relational Identity)
  - [ADR-0003 in docs/adr/](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0003-lock-gateway-to-single-project-mode.md) (Lock Gateway to 100% Single-Project Mode)
  - [ADR-0005 in docs/adr/](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0005-collapse-subprocess-runner-and-progress-stream-orchestration.md) (Packaging Modernization, Pre-Flight Verification & Transparent Dual-Interface Paradigm)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (`Gateway`, `Topic`, `Session`, `Target Project`, `Turn`, `State Database`, `Presentation`, `Subprocess Runner`)

---

## Problem Statement

Historically, Telegram forum topics were strictly restricted to Supergroups (`is_forum = True`), leading `agy-telemote`'s documentation and operational guidelines to state that 1-on-1 private direct messages (DMs) could only function as a "Single Continuous Session" without topic tabs. Developers and remote engineers were forced to create private Supergroups to organize multiple parallel tasks.

However, with **Telegram Bot API 9.3** (December 31, 2025) and **Bot API 9.4** (February 9, 2026), Telegram introduced **Threaded Mode for Bots**, allowing native forum topic tabs directly inside 1-on-1 private DMs when enabled via `@BotFather`.

Continuing to assert that DMs cannot support topic tabs creates immediate developer confusion. Furthermore, three critical architectural vulnerabilities exist in the current implementation:
1. **Relational Collision in Flat DM Mode**: `migrations/001_initial.sql` defines `topics` with `thread_id INTEGER PRIMARY KEY`. In flat fallback DM mode (`thread_id = 0`), multiple authorized users in `TELEGRAM_ALLOWED_USERS` collide on `thread_id = 0`, corrupting multi-user state.
2. **Transient Network Errors Triggering Destructive Resets**: Indiscriminately catching generic `Exception` during `create_forum_topic` causes HTTP 429 (`RetryAfter`), `TimedOut`, and `NetworkError` to be misidentified as disabled Threaded Mode, destructively wiping the user's active session in `origin_thread`.
3. **Execution Runner Zero-Falsiness Defect**: In `src/turn_runner.py`, persistence updates are guarded by `if sess.thread_id:`. In Python, `0` is falsy (`bool(0) == False`), preventing `TurnRunner` from ever persisting `conversation_id` or `last_synced_step_index` for flat DM sessions (`thread_id = 0`).

---

## Solution

Deliver an adaptive, resilient architecture across the Gateway that:

1. **Introspects Threaded Mode at Boot**: Queries `bot.get_me()` in `post_init` and logs whether Threaded Mode is active (`has_topics_enabled = True`) or disabled.
2. **Natively Supports Topics in Private DMs**: Allows `createForumTopic` and native Telegram topic events (`StatusUpdate.FORUM_TOPIC_CREATED`, `EDITED`, `CLOSED`) to function seamlessly in private 1-on-1 DMs with proper title sanitization (1–128 UTF-16 code units).
3. **Differentiates Transient vs. Terminal Errors**: Preserves active sessions on transient network errors (`RetryAfter`, `TimedOut`, `NetworkError`) and only triggers flat fallback on terminal capability failures (`BadRequest`, `Forbidden`).
4. **Guarantees Clean Session Resets**: Cancels running background tasks via `task_registry.cancel(origin_thread)` before resetting session state, preventing zombie processes from resurrecting wiped sessions.
5. **Hardens State Database Schema**: Introduces migration `003_composite_topic_pk.sql` wrapped in a transaction block upgrading `topics` to composite `PRIMARY KEY (chat_id, thread_id)`, and updates all database queries in `src/db.py` to require `(chat_id, thread_id)`.
6. **Fixes Execution Runner Flat DM Persistence**: Updates `src/turn_runner.py` to use `if sess.thread_id is not None:` and forwards `sess.chat_id` into all database updates.
7. **Overhauls Documentation & Domain Terms**: Updates `README.md` to explain how to enable Threaded Mode in `@BotFather` and cleanses all user-facing command outputs to use canonical `Target Project` instead of `Workspace`.

---

## User Stories

1. As a remote engineer using 1-on-1 private DM with Threaded Mode enabled in @BotFather, I want to send `/new <title>`, so that a fresh native forum topic tab is created in my private chat with its own isolated Session context.
2. As a remote engineer using 1-on-1 private DM with Threaded Mode and "Allow users to create topics" enabled in @BotFather, I want to tap the native Telegram "New Topic" button in my DM, so that the Gateway automatically registers the topic and binds it to `PROJECT_DIR`.
3. As a remote engineer inside a DM topic tab, I want all agent turns, voice messages, document uploads, and progress bubbles to stay strictly contained within that topic tab, so that parallel tasks do not cross-contaminate.
4. As a remote engineer inside a DM topic tab, I want `/status` to display the specific metrics, step index, and model tier for my active topic thread, so that I have complete visibility into that task.
5. As a remote engineer inside a DM topic tab, I want `/delete` to delete the topic on Telegram and purge its record from `state.db`, so that I can clean up completed tasks without affecting other topics.
6. As a remote engineer using 1-on-1 private DM with Threaded Mode disabled in @BotFather, I want `/new [title]` to cleanly reset my active Session context in-place, so that I can start a fresh turn sequence without crashes.
7. As a remote engineer using 1-on-1 private DM with Threaded Mode disabled, I want `/new` fallback output to provide a friendly, step-by-step tip on how to enable Threaded Mode in @BotFather, so that I know how to unlock native topic tabs in my DM.
8. As a Gateway administrator deploying a multi-user environment, I want user A and user B to both use flat DM mode (`thread_id = 0`) simultaneously without overwriting or colliding each other's database records, so that data isolation is preserved.
9. As a Gateway operator reviewing service startup logs, I want `post_init` to log whether Threaded Mode is active or disabled, so that I can diagnose Telegram interface configuration issues immediately.
10. As a remote engineer sending `/new` during a Telegram transient network glitch (HTTP 429 `RetryAfter` or `TimedOut`), I want the Gateway to preserve my active Session context and notify me to retry, so that temporary network issues do not destructively wipe my work.
11. As a remote engineer in flat DM mode running `/delete`, I want clear guidance directing me to `/clear`, so that I understand flat sessions cannot be deleted from Telegram.
12. As a remote engineer in flat DM mode (`thread_id = 0`), I want `TurnRunner` to persist `conversation_id` and `last_synced_step_index` reliably after each turn, so that my turn history is not lost across runs.
13. As a new user reading `README.md`, I want accurate, up-to-date documentation on how to configure Threaded Mode in @BotFather, so that I can take full advantage of native topic tabs in 1-on-1 chats.
14. As an existing deployment administrator upgrading `agy-telemote`, I want database migration `003_composite_topic_pk.sql` to execute automatically and idempotently inside a transaction without data loss, so that upgrades are zero-maintenance.
15. As a CI engineer, I want all tests to verify both Threaded DM and Flat DM fallback code paths deterministically without network flakiness, so that regressions are prevented.

---

## Implementation Decisions

### 1. Target Directory & Module Layout

```
migrations/
└── 003_composite_topic_pk.sql       # Transactional schema migration upgrading topics table to composite PK
src/
├── bot.py                           # post_init introspection of has_topics_enabled & logging
├── db.py                            # SQLite operations updated for composite PK (chat_id, thread_id)
├── turn_runner.py                   # Fix zero-thread falsiness and forward chat_id to persistence calls
└── handlers/
    ├── commands.py                  # new_handler error taxonomy, delete_handler, clear_handler, and status
    └── topics.py                    # Forum topic event handling in private DMs
README.md                            # Documentation overhaul of Threaded Mode in DMs
tests/
├── test_db.py                       # Migration & composite PK multi-user isolation tests
├── test_commands.py                 # /new (Threaded DM, Flat DM, 429 rate limit, title truncation)
├── test_topics.py                   # Topic creation and rename tests in DMs
├── test_turn_runner.py              # Flat DM (thread_id=0) persistence tests
└── test_ecosystem.py                # Documentation and terminology assertions
```

### 2. Interfaces & Public Contracts

#### A. State Database (`src/db.py`) & Execution Seam (`src/turn_runner.py`)
- **All Topic Queries Require Composite Relational Coordinates `(chat_id, thread_id)`**:
  ```python
  async def save_topic(
      chat_id: int,
      thread_id: int,
      topic_name: str,
      workspace_path: Optional[Union[str, Path]] = None,
      conversation_id: Optional[str] = None,
      model: str = "flash",
      last_synced_step_index: Optional[int] = None,
      db_path: Optional[Path] = None,
  ) -> None:
      ...
      # ON CONFLICT(chat_id, thread_id) DO UPDATE SET ...

  async def get_topic(chat_id: int, thread_id: int, db_path: Optional[Path] = None) -> Optional[Dict[str, Any]]
  async def delete_topic(chat_id: int, thread_id: int, db_path: Optional[Path] = None) -> None

  async def update_last_synced_step(chat_id: int, thread_id: int, step_index: int, db_path: Optional[Path] = None) -> None:
      # UPDATE topics SET last_synced_step_index = ?, updated_at = CURRENT_TIMESTAMP WHERE chat_id = ? AND thread_id = ?

  async def update_conversation_id(chat_id: int, thread_id: int, conversation_id: Optional[str], db_path: Optional[Path] = None) -> None:
      # UPDATE topics SET conversation_id = ?, updated_at = CURRENT_TIMESTAMP WHERE chat_id = ? AND thread_id = ?

  async def update_topic_model(chat_id: int, thread_id: int, model: str, db_path: Optional[Path] = None) -> None:
      # UPDATE topics SET model = ?, updated_at = CURRENT_TIMESTAMP WHERE chat_id = ? AND thread_id = ?

  async def update_topic_name(chat_id: int, thread_id: int, topic_name: str, db_path: Optional[Path] = None) -> None:
      # UPDATE topics SET topic_name = ?, updated_at = CURRENT_TIMESTAMP WHERE chat_id = ? AND thread_id = ?
  ```
- **`TurnRunner` Persistence Alignment (`src/turn_runner.py`)**:
  - Replace all occurrences of `if sess.thread_id:` with `if sess.thread_id is not None:` (thread 0 is a valid fallback thread).
  - Forward `sess.chat_id` into all `db.update_*` calls alongside `sess.thread_id`.

#### B. Command Handlers (`src/handlers/commands.py:new_handler`)
- When invoked in any chat (Supergroup or DM):
  ```python
  from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter, TimedOut

  # 1. Sanitize and bound topic name (1-128 chars)
  clean_title = (custom_title or f"{config.PROJECT_DIR.name} (New Session)").replace("\n", " ").strip()
  topic_name = clean_title[:128] if clean_title else f"{config.PROJECT_DIR.name} (New Session)"

  created_topic = False
  thread_id = origin_thread

  try:
      topic = await context.bot.create_forum_topic(chat_id=chat_id, name=topic_name)
      thread_id = topic.message_thread_id
      created_topic = True
  except RetryAfter as e:
      config.logger.warning("Rate-limited creating forum topic in chat %d: retry in %ss", chat_id, e.retry_after)
      await safe_reply(update.message, f"⏳ Telegram rate limit reached. Please retry creating topic in {int(e.retry_after) + 1}s.")
      return
  except (TimedOut, NetworkError) as e:
      config.logger.warning("Network failure creating forum topic in chat %d: %s", chat_id, e)
      await safe_reply(update.message, "⚠️ Network timeout communicating with Telegram. Active session preserved; please retry.")
      return
  except (BadRequest, Forbidden) as e:
      # Terminal capability failure (Threaded Mode disabled, chat is not a forum, or missing permissions)
      config.logger.info("Terminal failure creating forum topic in chat %d (falling back to flat DM): %s", chat_id, e)
      thread_id = origin_thread
      created_topic = False
  except Exception as e:
      config.logger.error("Unexpected error creating forum topic in chat %d: %s", chat_id, e, exc_info=True)
      thread_id = origin_thread
      created_topic = False
  ```
- If `created_topic is True`:
  - Register topic in DB (`chat_id`, `thread_id`).
  - Deliver welcome message to `chat_id, thread_id` using canonical `Target Project` terminology.
  - Send confirmation in originating thread if `origin_thread != thread_id`.
- If `created_topic is False`:
  - **Cancel In-Flight Process**: Call `await task_registry.cancel(origin_thread)` before mutating state to prevent zombie tasks.
  - Reset Session context: Update `conversation_id = None`, `last_synced_step_index = 0` for `(chat_id, origin_thread)`.
  - Deliver confirmation for Target Project and BotFather onboarding tip if `chat_id > 0`.

#### C. Topic Management Commands (`delete_handler` & `clear_handler`)
- **`clear_handler`**:
  - Updates `last_synced_step_index = 0` and `conversation_id = None` scoped strictly to `(chat_id, thread_id)`.
  - Cancels active tasks via `task_registry.cancel(thread_id)`.
- **`delete_handler`**:
  - If `thread_id == 0`:
    - In private DM (`chat_id > 0`): Reply `"⚠️ Flat DM session cannot be deleted. Use /clear to reset session history, or enable Threaded Mode in @BotFather to use deletable topic tabs."`
    - In supergroup: Reply `"⚠️ The General thread cannot be deleted. Use /delete inside a specific topic."`
  - If `thread_id > 0`:
    - Purges topic record via `db.delete_topic(chat_id, thread_id)`.
    - Invokes `context.bot.delete_forum_topic(chat_id=chat_id, message_thread_id=thread_id)`.

#### D. Startup Introspection (`src/bot.py:post_init`)
```python
try:
    me = await application.bot.get_me()
    has_topics = getattr(me, "has_topics_enabled", False)
    allows_user_topics = getattr(me, "allows_users_to_create_topics", False)
    if has_topics:
        config.logger.info(
            "Telegram Threaded Mode is ACTIVE (allows_user_topics=%s): Forum topics enabled in 1-on-1 DMs.",
            allows_user_topics,
        )
    else:
        config.logger.info(
            "Telegram Threaded Mode is DISABLED: 1-on-1 DMs will operate as single continuous sessions."
        )
except Exception as e:
    config.logger.warning("Failed to introspect bot capabilities during post_init: %s", e)
```

### 3. Data Models & Storage Schemas

#### Migration `migrations/003_composite_topic_pk.sql`
```sql
-- Migration 003: Recreate topics table with composite primary key (chat_id, thread_id)
BEGIN TRANSACTION;

CREATE TABLE IF NOT EXISTS topics_new (
    chat_id INTEGER NOT NULL,
    thread_id INTEGER NOT NULL,
    topic_name TEXT NOT NULL,
    workspace_path TEXT NOT NULL,
    conversation_id TEXT,
    model TEXT DEFAULT 'flash',
    last_synced_step_index INTEGER DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (chat_id, thread_id)
);

INSERT OR REPLACE INTO topics_new (
    chat_id, thread_id, topic_name, workspace_path, conversation_id, model, last_synced_step_index, created_at, updated_at
)
SELECT 
    chat_id, thread_id, topic_name, workspace_path, conversation_id, COALESCE(model, 'flash'), COALESCE(last_synced_step_index, 0), created_at, updated_at
FROM topics;

DROP TABLE topics;
ALTER TABLE topics_new RENAME TO topics;
CREATE INDEX IF NOT EXISTS idx_topics_chat_id ON topics(chat_id);

COMMIT;
```

### 4. Architectural Invariants & Prohibitions (What NOT to do)

- **DO NOT** assume `chat_id > 0` cannot have `thread_id > 0`.
- **DO NOT** wipe active sessions upon transient network errors (`RetryAfter`, `TimedOut`, `NetworkError`).
- **DO NOT** evaluate `if sess.thread_id:` as falsy when `thread_id = 0`.
- **DO NOT** leave background Subprocess Runner tasks executing when resetting a session in-place.
- **DO NOT** execute single `thread_id` database updates that mutate all users' flat sessions.
- **DO NOT** break 100% Single-Project Mode; every topic must bind strictly to `PROJECT_DIR`.
- **DO NOT** log, print, or expose bot tokens or sensitive secrets in startup logging.
- **DO NOT** emit non-canonical domain synonyms like "Workspace" in user-facing output (`Target Project` strictly enforced).

---

## Testing Decisions

### 1. The Seam
All verifications occur at external behavioral seams:
- **Database Seam**: SQLite migrations and CRUD operations exercised via `src/db.py`.
- **Execution Seam**: `src/turn_runner.py` exercised verifying `thread_id = 0` persistence.
- **Command & Event Seam**: Telegram handlers exercised via mocked `Update`, `ContextTypes.DEFAULT_TYPE`, and `Bot` instances.
- **Documentation Seam**: Static verification of `README.md` content and terminology in `tests/test_ecosystem.py`.

### 2. Modules Under Test
- `src/db.py` (`apply_migrations`, `save_topic`, `get_topic`, `delete_topic`, `update_*`)
- `src/turn_runner.py` (Flat DM persistence for `thread_id = 0`)
- `src/handlers/commands.py` (`new_handler`, `delete_handler`, `clear_handler`, `status_handler`)
- `src/handlers/topics.py` (`topic_created_handler`, `topic_edited_handler`)
- `README.md`

### 3. Behavioral Invariants to Verify (Expanded Matrix)
- **Rate-Limiting & Transient Errors**:
  - When `bot.create_forum_topic` raises `RetryAfter(retry_after=5)`, `/new` emits rate-limit notification and preserves `(chat_id, origin_thread)` session state untouched.
  - When `bot.create_forum_topic` raises `TimedOut`, `/new` emits retry notice without mutating session state.
- **Boundary Sanitization**:
  - `/new` with title > 128 chars is truncated to 128 chars before calling `create_forum_topic`.
- **Multi-Tenant Flat DM Isolation**:
  - User 1 (`chat_id=101, thread_id=0`) and User 2 (`chat_id=202, thread_id=0`) both run turns; updates to `update_conversation_id` and `update_last_synced_step` on User 1 do not affect User 2.
- **Active Task Cancellation on Fallback Reset**:
  - Calling `/new` on a thread with an active running task triggers `task_registry.cancel(origin_thread)` before resetting session state.
- **Zero-Thread Flat DM Persistence**:
  - `TurnRunner` persists `conversation_id` and `last_synced_step_index` when `thread_id = 0`.
- **Supergroup Consistency**:
  - Supergroup behavior (`chat_id < 0`) remains 100% identical and backward compatible.
- **Zero Lints & Warnings**:
  - `.venv/bin/pytest` passes with 0 failures and 0 warnings.
  - `.venv/bin/ruff check .` passes with 0 errors.

---

## Out of Scope

- Automated MTProto/Userbot scripting to toggle settings in `@BotFather` (user must manually toggle Threaded Mode in Telegram).
- Custom forum topic icon sticker selection via Bot API (uses standard Telegram topic icons/colors).
- Multi-project routing per topic (100% Single-Project Mode anchored to `PROJECT_DIR` remains strictly enforced per ADR-003).

---

## Further Notes

### Enabling Threaded Mode in `@BotFather` (Mandatory Setup for DM Topics)
1. Open [@BotFather](https://t.me/BotFather) in Telegram.
2. Tap **Open App** (BotFather Mini App) or send `/mybots` → Select Bot → **Bot Settings**.
3. Toggle **Threaded Mode** to **Enabled**.
4. Toggle **Allow users to create topics** to **Enabled** (required for native "New Topic" button support in the Telegram client).
