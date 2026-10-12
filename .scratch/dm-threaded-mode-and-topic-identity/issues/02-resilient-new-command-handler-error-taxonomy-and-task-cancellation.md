# 02: Resilient `/new` Command Handler, Error Taxonomy & Task Cancellation

## Primary Sources & Contract References
- **Master Specification**: [.scratch/dm-threaded-mode-and-topic-identity/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/dm-threaded-mode-and-topic-identity/spec.md)
- **Relevant Research / Docs**: [docs/research/telegram-dm-topics-analysis.md](file:///srv/agy-workspaces/booster/agy-telemote/docs/research/telegram-dm-topics-analysis.md)
- **ADRs**: [docs/adr/0009-adaptive-dm-threaded-mode-and-composite-topic-identity.md](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0009-adaptive-dm-threaded-mode-and-composite-topic-identity.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (`Gateway`, `Topic`, `Session`, `Target Project`, `Subprocess Runner`)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `src/handlers/commands.py` (`new_handler`, `delete_handler`, `clear_handler`, `status_handler`)
  - `tests/test_commands.py` (rate limiting, network timeouts, fallback cancellation tests)
- **Prohibitions (What NOT to do)**:
  - DO NOT wipe active sessions upon transient Telegram errors (`RetryAfter`, `TimedOut`, `NetworkError`).
  - DO NOT pass raw unsanitized titles > 128 characters or multi-line strings to `create_forum_topic`.
  - DO NOT leave background Subprocess Runner tasks running when resetting a session in flat DM mode (`task_registry.cancel` must be called).
  - DO NOT emit non-canonical domain synonyms like "Workspace" in user-facing status or confirmation messages (`Target Project` strictly enforced).

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 2: Deep Reasoning` (`pro` class)
- **Recommended Model**: `Gemini 3.8 Pro` (active runtime equivalent)
- **Model Rationale & Fallback**: Multi-branch exception classification, in-flight process cancellation race mitigation, and deterministic mock testing of Telegram API error types.

## What to build
Harden `/new`, `/delete`, and `/clear` command handlers against network faults, title boundaries, and background zombie turns:
1. In `src/handlers/commands.py:new_handler`:
   - Sanitize and bound topic name: clean newlines, strip whitespace, and truncate to maximum 128 characters (`clean_title[:128]`). Default to `{config.PROJECT_DIR.name} (New Session)` if empty.
   - Classify errors from `context.bot.create_forum_topic`:
     - Catch `RetryAfter`: Log warning with `retry_after`, send user notification `⏳ Telegram rate limit reached. Please retry in {s}s.`, and return without modifying session.
     - Catch `TimedOut` and `NetworkError`: Log warning, send user notification `⚠️ Network timeout communicating with Telegram. Active session preserved; please retry.`, and return without modifying session.
     - Catch `BadRequest` and `Forbidden`: Log info, set `created_topic = False` and `thread_id = origin_thread` (valid terminal fallback to flat DM).
   - In fallback branch (`created_topic is False`):
     - Cancel any active turn via `await task_registry.cancel(origin_thread)` before mutating state.
     - Reset session context via `save_topic(chat_id=chat_id, thread_id=origin_thread, conversation_id=None, last_synced_step_index=0, ...)`.
     - Deliver confirmation and if `chat_id > 0` (Private DM), append helpful BotFather onboarding tip:
       `💡 Tip: To enable dedicated topic tabs in 1-on-1 private chat, open @BotFather → Mini App → Bot Settings → enable Threaded Mode.`
   - Cleanse user-facing messages: Replace `"Workspace:"` and `"for workspace"` with `"Target Project:"` and `"for Target Project"` across `welcome_msg`, `confirm_msg`, and `status_msg`.
2. In `src/handlers/commands.py:delete_handler` and `clear_handler`:
   - For `delete_handler` where `thread_id == 0`: If `chat_id > 0`, reply `"⚠️ Flat DM session cannot be deleted. Use /clear to reset session history, or enable Threaded Mode in @BotFather to use deletable topic tabs."`
   - For `clear_handler`: Call `await task_registry.cancel(thread_id)` and reset `(chat_id, thread_id)`.
3. In `tests/test_commands.py`:
   - Add unit test verifying that `RetryAfter` preserves active session without wiping database.
   - Add unit test verifying that `TimedOut` preserves active session.
   - Add unit test verifying that titles > 128 chars are safely truncated before `create_forum_topic`.
   - Add unit test verifying that active task in `task_registry` is cancelled when flat fallback `/new` executes.
   - Add unit test verifying `delete_handler` guidance on `thread_id = 0`.

**Blocked by:** Ticket 01

**Status:** resolved

## Acceptance Criteria
- [x] Topic title is sanitized and truncated to <= 128 characters before calling `create_forum_topic`.
- [x] `RetryAfter` rate-limiting preserves active session and notifies user to retry.
- [x] `TimedOut` and `NetworkError` preserve active session and notify user to retry.
- [x] Terminal errors (`BadRequest`, `Forbidden`) trigger flat DM fallback safely.
- [x] In flat fallback mode, active background tasks are cancelled via `task_registry.cancel(origin_thread)` before resetting state.
- [x] Fallback `/new` in private DM includes actionable `@BotFather` Threaded Mode onboarding guidance.
- [x] `/delete` on `thread_id = 0` provides clear guidance to use `/clear` in flat DMs.
- [x] All command response strings use canonical `Target Project` terminology.
- [x] Comprehensive tests in `tests/test_commands.py` pass cleanly.
- [x] Full test suite `.venv/bin/pytest` and `.venv/bin/ruff check .` pass with zero regressions.
