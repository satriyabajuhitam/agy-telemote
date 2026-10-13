# 08: Topic Queue Resolution Hardening, Scoped Status Metrics & Vocabulary Polish

## Primary Sources & Contract References
- **Master Specification**: [.scratch/dm-threaded-mode-and-topic-identity/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/dm-threaded-mode-and-topic-identity/spec.md)
- **Relevant Research / Docs**: [docs/research/telegram-dm-topics-analysis.md](file:///srv/agy-workspaces/booster/agy-telemote/docs/research/telegram-dm-topics-analysis.md)
- **ADRs**: [docs/adr/0009-adaptive-dm-threaded-mode-and-composite-topic-identity.md](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0009-adaptive-dm-threaded-mode-and-composite-topic-identity.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (`Topic Queue`, `Topic`, `Session`, `Presentation`, `Target Project`)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `src/tasks.py` (`TopicQueue._resolve_keys` strict type guard, `TopicQueue.status` scoped metrics, `_TopicKeyDict` pruning)
  - `src/bot.py` (sanitize registered `/status` command description)
  - `src/handlers/commands.py` (reuse `presentation.get_retry_delay` in `new_handler`)
  - `tests/test_tasks.py` (unit tests for boolean key isolation and scoped multi-user status metrics)
  - `tests/test_topics.py` (import `truncate_topic_title` from `src.presentation`)
- **Prohibitions (What NOT to do)**:
  - DO NOT allow Python `bool` types (`True`, `False`) to match integer thread IDs `1` or `0` in `TopicQueue._resolve_keys`.
  - DO NOT use the prohibited domain term `"state"` in command descriptions in `src/bot.py`.
  - DO NOT return aggregated multi-chat queue counts in `TopicQueue.status` when `resolved_chat_id` has been narrowed to a specific chat.
  - DO NOT leave sibling handler cross-import leakage in `tests/test_topics.py`.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 1: Fast / Standard` (`flash` class)
- **Recommended Model**: `Gemini 3.8 Flash (High)` (or currently active runtime equivalent)
- **Model Rationale & Fallback**: Bounded precision fixes across data structure resolution, presentation utility reuse, glossary strings, and regression test assertions.

## What to build
Harden resolution contracts, polish domain glossary compliance, and decouple presentation utilities:

1. **Strict Type Guard in `TopicQueue._resolve_keys` (`src/tasks.py`)**:
   - In `TopicQueue._resolve_keys` (line 327), update the key match condition to verify `type(k[1]) is int and type(k[0]) is int` alongside `k[1] == thread_id`.
   - In `_TopicKeyDict._resolve_int_key` (line 237), enforce `and type(k[0]) is int` in the secondary fallback loop to guarantee symmetric type checking.
   - Prune the redundant `__ior__` override in `_TopicKeyDict` (lines 271–273) and redundant `except TypeError:` in `cancel_all` (lines 749–752).
2. **Scope Metrics in `TopicQueue.status` (`src/tasks.py`)**:
   - In `TopicQueue.status`, define `effective_chat_id = chat_id if chat_id is not None else resolved_chat_id`.
   - Pass `effective_chat_id` into `self.is_active(thread_id, chat_id=effective_chat_id)` and `self.queue_size(thread_id, chat_id=effective_chat_id)`.
   - When `resolved_chat_id` is determined, the returned `is_active` and `queued_count` metrics accurately reflect that chat's queue rather than the aggregated sum across all chats.
3. **Purge Prohibited Word `"state"` in Command Menu (`src/bot.py`)**:
   - In `src/bot.py:73`, update `BotCommand("status", ...)`:
     ```python
     BotCommand("status", "Check system resources, active Session, and topic queue"),
     ```
4. **Reuse Presentation Utility in `new_handler` (`src/handlers/commands.py`)**:
   - In `src/handlers/commands.py:125-129`, replace manual `raw_s = getattr(e, "retry_after", 1)` calculation with `get_retry_delay(e)` imported from `..presentation`.
5. **Decouple Test Imports (`tests/test_topics.py`)**:
   - In `tests/test_topics.py:460-488`, update `truncate_topic_title` imports to import directly from `src.presentation import truncate_topic_title`.
6. **Regression & Isolation Tests (`tests/test_tasks.py`)**:
   - Add a test verifying `queue._resolve_keys(1)` does not match composite keys with boolean thread IDs `(10, True)`.
   - Add a test verifying `queue.status(0)` in multi-user flat DM returns the scoped queue count for the resolved chat rather than the global sum.

**Blocked by:** None (can start immediately)

**Status:** closed

## Acceptance Criteria
- [x] `TopicQueue._resolve_keys(1)` does not match composite keys with boolean thread IDs `(chat_id, True)` or `(chat_id, False)`.
- [x] In multi-user flat DMs, `TopicQueue.status(0)` returns `queued_count` and `is_active` scoped to `resolved_chat_id` when `chat_id` is omitted.
- [x] Registered `/status` command menu description in `src/bot.py` contains zero occurrences of `"state"`, using `"active Session"`.
- [x] `new_handler` in `src/handlers/commands.py` uses `presentation.get_retry_delay(e)`.
- [x] `tests/test_topics.py` imports `truncate_topic_title` directly from `src.presentation`.
- [x] Full test suite `.venv/bin/pytest` and `.venv/bin/ruff check .` pass with zero failures and zero warnings.
