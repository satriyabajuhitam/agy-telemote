# ADR-0009: Adaptive DM Threaded Mode Support and Composite Topic Relational Identity

## Context
Historically, Telegram forum topics were strictly restricted to Supergroups (`is_forum = True`), forcing `agy-telemote` to treat 1-on-1 private direct messages (DMs) as a single continuous session without topic tabs. With Telegram Bot API 9.3 (Dec 2025) and 9.4 (Feb 2026), Telegram introduced **Threaded Mode for Bots**, allowing native forum topic tabs directly inside private DMs when enabled via `@BotFather`.

However, supporting DM topics introduces architectural trade-offs:
1. **Configurability Variance**: A bot may or may not have Threaded Mode enabled in `@BotFather`. Forcing Threaded Mode would break existing installations that operate in standard flat DMs; ignoring it leaves powerful multi-topic capabilities inaccessible in private chats.
2. **Relational Identity Defect in State Database**: The initial database schema (`migrations/001_initial.sql`) declared `thread_id INTEGER PRIMARY KEY`. In flat DM mode, incoming messages carry `thread_id = 0`. If multiple authorized users (`TELEGRAM_ALLOWED_USERS`) interact with the gateway in flat mode, their state collides on `thread_id = 0`.
3. **Command Semantics for `/new`**: In a threaded DM, `/new [title]` should spawn a distinct topic tab, whereas in a flat DM it must reset the active session in-place while providing onboarding guidance.

## Decision
1. **Adopt Adaptive Dual-Mode Architecture**:
   - Introspect bot capabilities on startup (`bot.get_me().has_topics_enabled`).
   - If Threaded Mode is active: Allow full native forum topic creation in 1-on-1 DMs via `createForumTopic(chat_id=<user_id>, ...)`.
   - If Threaded Mode is disabled: Gracefully fall back to single continuous session in thread `0`. If `/new` fails due to disabled Threaded Mode, inform the user with actionable instructions to enable Threaded Mode in `@BotFather` Mini App → Bot Settings.
2. **Upgrade State Database to Composite Relational Identity `(chat_id, thread_id)`**:
   - Introduce migration `migrations/003_composite_topic_pk.sql` creating the `topics` table with `PRIMARY KEY (chat_id, thread_id)`.
   - Update `save_topic` in `src/db.py` to use `ON CONFLICT(chat_id, thread_id) DO UPDATE`.
   - Guarantee strict isolation between different users' fallback thread `0` and between topics across multiple chats.
3. **Standardize `/new` Semantics**:
   - In any forum-enabled context (Supergroup or Threaded DM), `/new [title]` always creates a new topic tab via `create_forum_topic`, saves the record, and posts the greeting into the new tab.
   - In flat fallback mode, `/new` resets the session context in-place.

## Consequences
- **Positive:** Full multi-topic parallel task workflows become natively available in 1-on-1 private DMs without requiring users to set up a Supergroup.
- **Positive:** Backward compatibility preserved for bots without Threaded Mode enabled.
- **Positive:** Multi-user isolation in the State Database is hardened against collision at `thread_id = 0`.
- **Negative:** Schema migration required for existing deployments (handled automatically by `src/db.py:apply_migrations`).
