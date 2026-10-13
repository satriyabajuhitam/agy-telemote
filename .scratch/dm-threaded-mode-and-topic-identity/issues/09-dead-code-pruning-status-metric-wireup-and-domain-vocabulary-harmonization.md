# 09: Dead Code Pruning, Scoped Status Metric Wireup & Domain Vocabulary Harmonization

## Primary Sources & Contract References
- **Master Specification**: [.scratch/dm-threaded-mode-and-topic-identity/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/dm-threaded-mode-and-topic-identity/spec.md)
- **Relevant Research / Docs**: [docs/research/telegram-dm-topics-analysis.md](file:///srv/agy-workspaces/booster/agy-telemote/docs/research/telegram-dm-topics-analysis.md)
- **ADRs**: [docs/adr/0009-adaptive-dm-threaded-mode-and-composite-topic-identity.md](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0009-adaptive-dm-threaded-mode-and-composite-topic-identity.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (`Topic Queue`, `Topic`, `Session`, `Turn`, `Target Project`, `Voice Transcriber`)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `src/tasks.py` (`_TopicKeyDict.__ior__` pruning, `TopicQueue.status` deterministic tie-breaking)
  - `src/handlers/commands.py` (`status_handler` topic queue status wireup, domain vocabulary harmonization, project display info consolidation)
  - `src/bot.py` (menu descriptions and shutdown log vocabulary cleanup)
  - `tests/test_topics.py` (prune duplicate `test_truncate_topic_title_utf16_units`)
  - `tests/test_commands.py` (unit tests for `/status` topic queue status and vocabulary)
  - `tests/test_bot.py` (menu command descriptions assertions)
  - `tests/test_ecosystem.py` (regression assertions for canonical terms)
- **Prohibitions (What NOT to do)**:
  - DO NOT emit `"Tasks"` or `"active task"` where `"Turns"` or `"active Turn"` is required by `CONTEXT.md`.
  - DO NOT emit `"this project"` where `"Target Project"` is required.
  - DO NOT leave redundant `__ior__` in `_TopicKeyDict`.
  - DO NOT duplicate `truncate_topic_title` tests across both `test_topics.py` and `test_presentation.py`.
  - DO NOT break backward-compatibility for `/status` when queried without an active session.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 1: Fast / Standard` (`flash` class)
- **Recommended Model**: `Gemini 3.8 Flash (High)` (or currently active runtime equivalent)
- **Model Rationale & Fallback**: Bounded refactoring across command handlers, dead code pruning, string glossary alignment, and regression tests.

## What to build
Complete remaining code-review remediations, eliminate orphan methods, and enforce strict domain vocabulary compliance across user-facing handlers:

1. **Dead Code Pruning (`src/tasks.py` & `tests/test_topics.py`)**:
   - Prune redundant `__ior__` method from `_TopicKeyDict` ([`src/tasks.py:274-276`](file:///srv/agy-workspaces/booster/agy-telemote/src/tasks.py#L274-L276)).
   - Prune duplicated test `test_truncate_topic_title_utf16_units` from [`tests/test_topics.py:460-489`](file:///srv/agy-workspaces/booster/agy-telemote/tests/test_topics.py#L460-L489), relying on [`tests/test_presentation.py:896-924`](file:///srv/agy-workspaces/booster/agy-telemote/tests/test_presentation.py#L896-L924).
2. **Topic Queue Status Wireup & Deterministic Resolution (`src/tasks.py` & `src/handlers/commands.py`)**:
   - In `TopicQueue.status` ([`src/tasks.py:735`](file:///srv/agy-workspaces/booster/agy-telemote/src/tasks.py#L735)), update sort key to `key=lambda k: (0 if k[0] != 0 else 1, k[0])` for deterministic tie-breaking across multiple non-zero chats.
   - In `status_handler` ([`src/handlers/commands.py:489-575`](file:///srv/agy-workspaces/booster/agy-telemote/src/handlers/commands.py#L489-L575)), call `topic_queue.status(thread_id, chat_id=chat_id)` and surface topic queue metrics under `"💬 Active Session:"` (e.g., `• Topic Queue: Executing turn` or `• Topic Queue: Idle (0 queued)`), resolving the orphan method and fulfilling the command contract advertised in `bot.py:73`.
3. **Domain Vocabulary Harmonization (`src/handlers/commands.py` & `src/bot.py`)**:
   - In `src/handlers/commands.py:569-570`, update VPS status strings:
     ```python
     f"• Active Turns: `{active_tasks}` active\n"
     f"• Queued Turns: `{queued_tasks}` waiting\n"
     ```
   - In `src/bot.py:69, 72, 92`, update command menu descriptions and logs:
     - Line 69: `BotCommand("new", "Start a new Topic Session for this Target Project"),`
     - Line 72: `BotCommand("stop", "Cancel active Turn or drain Topic Queue"),`
     - Line 92: `config.logger.info("Shutting down... cancelling active Turns.")`
   - In `src/handlers/commands.py:62, 87, 224`, standardize capitalization to `"Session"` / `"Topic Session"`.
4. **Target Project Display Formatting Consolidation (`src/handlers/commands.py`)**:
   - Extract `_get_project_display_info() -> tuple[str, str]` helper in `src/handlers/commands.py` to eliminate 6 identical occurrences of `safe_ws_name` and `safe_ws_path` backtick stripping.
5. **Ecosystem & Regression Testing**:
   - Update `tests/test_commands.py` asserting `/status` emits `"Active Turns"`, `"Queued Turns"`, and topic queue metrics.
   - Update `tests/test_bot.py` and `tests/test_ecosystem.py` asserting updated command descriptions and zero prohibited term violations.
   - Ensure full test suite `.venv/bin/pytest` and `.venv/bin/ruff check .` pass cleanly with zero failures and zero warnings.

**Blocked by:** None (can start immediately)

**Status:** closed

## Acceptance Criteria
- [x] `_TopicKeyDict.__ior__` in `src/tasks.py` is pruned.
- [x] Duplicated `test_truncate_topic_title_utf16_units` in `tests/test_topics.py` is pruned, relying on `tests/test_presentation.py`.
- [x] `TopicQueue.status` includes deterministic tie-breaking across multiple non-zero chats.
- [x] `status_handler` calls `topic_queue.status(thread_id, chat_id=chat_id)` and surfaces topic queue metrics under `"💬 Active Session:"`.
- [x] `/status` output in `src/handlers/commands.py` emits `"• Active Turns:"` and `"• Queued Turns:"`.
- [x] `src/bot.py` command menu descriptions and shutdown logs strictly adhere to canonical `CONTEXT.md` terms (`Topic Session`, `Target Project`, `Turn`, `Topic Queue`).
- [x] Backtick-stripping formatting in `src/handlers/commands.py` is consolidated via a helper function.
- [x] Full test suite `.venv/bin/pytest` and `.venv/bin/ruff check .` pass with zero failures and zero warnings.
