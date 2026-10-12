# 03: Startup Threaded Mode Introspection, Topic Event Handlers & Documentation Overhaul

## Primary Sources & Contract References
- **Master Specification**: [.scratch/dm-threaded-mode-and-topic-identity/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/dm-threaded-mode-and-topic-identity/spec.md)
- **Relevant Research / Docs**: [docs/research/telegram-dm-topics-analysis.md](file:///srv/agy-workspaces/booster/agy-telemote/docs/research/telegram-dm-topics-analysis.md)
- **ADRs**: [docs/adr/0009-adaptive-dm-threaded-mode-and-composite-topic-identity.md](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0009-adaptive-dm-threaded-mode-and-composite-topic-identity.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (`Gateway`, `Topic`, `Session`, `Target Project`)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `src/bot.py` (`post_init` capability introspection and logging)
  - `src/handlers/topics.py` (`topic_created_handler`, `topic_edited_handler`)
  - `README.md` (Dual-interface paradigm update, BotFather Mini App setup guide)
  - `tests/test_ecosystem.py` (documentation assertions & terminology checks)
  - `tests/test_topics.py` (topic lifecycle tests in DMs)
- **Prohibitions (What NOT to do)**:
  - DO NOT log or expose bot tokens or sensitive secrets during `post_init` capability introspection.
  - DO NOT break 100% Single-Project Mode; every topic created via native Telegram buttons in DM must bind strictly to `PROJECT_DIR`.
  - DO NOT leave obsolete statements in `README.md` claiming Telegram does not support forum topics in 1-on-1 private DMs.
  - DO NOT use forbidden domain synonyms like "Workspace" in `topics.py` status messages (`Target Project` strictly enforced).

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 1: Fast / Standard` (`flash` class)
- **Recommended Model**: `Gemini 3.8 Flash (High)` (active runtime equivalent)
- **Model Rationale & Fallback**: Declarative startup introspection logging, documentation editing, event handler vocabulary sanitization, and ecosystem assertion testing.

## What to build
Introspect Telegram bot capabilities on startup, harmonize native forum topic handlers for private DMs, and overhaul onboarding documentation:
1. In `src/bot.py:post_init`:
   - After database initialization, query `me = await application.bot.get_me()`.
   - Read `has_topics = getattr(me, "has_topics_enabled", False)` and `allows_user_topics = getattr(me, "allows_users_to_create_topics", False)`.
   - Log explicit status:
     - If `has_topics` is True: log info `"Telegram Threaded Mode is ACTIVE (allows_user_topics=%s): Forum topics enabled in 1-on-1 DMs."`
     - If `has_topics` is False: log info `"Telegram Threaded Mode is DISABLED: 1-on-1 DMs will operate as single continuous sessions."`
   - Wrap safely in try/except so startup never crashes if network fails.
2. In `src/handlers/topics.py`:
   - In `topic_created_handler`: ensure topic registration uses `(chat_id, thread_id)`.
   - Sanitize welcome and status messages: replace `"Workspace:"` and `"Path:"` with `"Target Project:"` and `"Path:"`.
   - In `topic_edited_handler`: ensure `update_topic_name` passes both `chat_id` and `thread_id`.
3. In `README.md`:
   - Overhaul Section "Dual-Interface Paradigm: 1-on-1 DM vs. Supergroup Topics":
     - Update comparison table to document Threaded 1-on-1 DM (enabled via `@BotFather`), Flat 1-on-1 DM (fallback), and Supergroups.
     - Clarify that Telegram Bot API 9.3/9.4 natively supports forum topics in private DMs when Threaded Mode is enabled.
     - Add step-by-step setup guide for enabling Threaded Mode in `@BotFather` Mini App (*Bot Settings → Threaded Mode → Enabled* and *Allow users to create topics*).
     - Remove obsolete claim that Telegram Bot API does not support forum topics in 1-on-1 private direct messages.
4. In `tests/test_ecosystem.py` and `tests/test_topics.py`:
   - Verify `tests/test_ecosystem.py` asserts that `README.md` documents Threaded Mode and contains zero forbidden domain synonyms.
   - Verify topic event tests pass cleanly for both positive `chat_id` (DM) and negative `chat_id` (Supergroup).

**Blocked by:** Ticket 02

**Status:** closed

## Acceptance Criteria
- [x] `src/bot.py:post_init` introspects `has_topics_enabled` and logs Threaded Mode status clearly at startup.
- [x] Native Telegram "New Topic" button events in private DMs (`chat_id > 0`) are properly registered and bound to `PROJECT_DIR`.
- [x] `src/handlers/topics.py` emits clean messages using canonical `Target Project` terminology.
- [x] `README.md` accurately documents Threaded Mode setup in `@BotFather` and eliminates obsolete statements.
- [x] `tests/test_ecosystem.py` passes asserting accurate documentation and clean terminology.
- [x] Full test suite `.venv/bin/pytest` and `.venv/bin/ruff check .` pass with zero failures and zero warnings.
