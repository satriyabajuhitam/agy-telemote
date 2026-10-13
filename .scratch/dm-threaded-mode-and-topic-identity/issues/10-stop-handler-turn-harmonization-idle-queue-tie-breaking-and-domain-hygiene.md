# 10: Stop Handler Turn Harmonization, Idle Queue Tie-Breaking & Domain Hygiene

## Primary Sources & Contract References
- **Master Specification**: [.scratch/dm-threaded-mode-and-topic-identity/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/dm-threaded-mode-and-topic-identity/spec.md)
- **Relevant Research / Docs**: [docs/research/telegram-dm-topics-analysis.md](file:///srv/agy-workspaces/booster/agy-telemote/docs/research/telegram-dm-topics-analysis.md)
- **ADRs**: [docs/adr/0009-adaptive-dm-threaded-mode-and-composite-topic-identity.md](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0009-adaptive-dm-threaded-mode-and-composite-topic-identity.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (`Topic Queue`, `Topic`, `Session`, `Turn`, `Target Project`, `Subprocess Runner`, `Voice Transcriber`)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `src/handlers/commands.py` (`stop_handler` user message harmonization, variable renaming, casing consistency)
  - `src/tasks.py` (`TopicQueue.status` deterministic key sorting consolidation)
  - `src/bot.py` (menu description capitalization)
  - `tests/test_commands.py` (`stop_handler` assertion updates)
  - `tests/test_tasks.py` (idle queue deterministic resolution unit test)
  - `tests/test_bot.py` (menu command description assertion)
  - `tests/test_ecosystem.py` (domain vocabulary regression test assertions)
- **Prohibitions (What NOT to do)**:
  - DO NOT emit `"Tasks"`, `"task"`, or `"active task"` where `"Turns"` or `"active Turn"` is required by `CONTEXT.md`.
  - DO NOT iterate `keys` unsorted in `TopicQueue.status` when resolving chat IDs.
  - DO NOT use the legacy abbreviation `ws_` or term `"workspace"` for variables holding Target Project references.
  - DO NOT break backward-compatibility for `/stop` or `/status`.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 1: Fast / Standard` (`flash` class)
- **Recommended Model**: `Gemini 3.8 Flash (High)` (or currently active runtime equivalent)
- **Model Rationale & Fallback**: Bounded string harmonization, key sorting consolidation, and regression test updates.

## What to build
Harmonize `/stop` handler replies with canonical `CONTEXT.md` terms, ensure 100% deterministic key resolution in `TopicQueue.status` across idle states, and eliminate internal workspace naming smells:

1. **Harmonize `stop_handler` Replies (`src/handlers/commands.py`)**:
   - In `src/handlers/commands.py:369-389`, update all user messages to use canonical `Turn`:
     ```python
     if was_active and drained > 0:
         await safe_reply(
             update.message,
             f"🛑 Active Turn and {drained} queued Turn(s) cancelled!",
         )
     elif drained > 0:
         await safe_reply(
             update.message,
             f"🛑 {drained} queued Turn(s) cancelled.",
         )
     elif was_active:
         await safe_reply(
             update.message,
             "🛑 Active Turn stopped!",
         )
     else:
         await safe_reply(
             update.message,
             "ℹ️ No active Turn is currently running.",
         )
     ```
   - Update string assertions in `tests/test_commands.py:717, 734, 751, 768`.
   - Add negative assertions in `tests/test_ecosystem.py:test_commands_turns_and_topic_session_domain_vocabulary` asserting `"active task"` and `"queued task"` are not in `commands.py`.

2. **Deterministic Tie-Breaking in `TopicQueue.status` (`src/tasks.py`)**:
   - In `src/tasks.py:726-753`, sort `keys` once at function entry:
     ```python
     keys = sorted(
         self._resolve_keys(thread_id, chat_id),
         key=lambda k: (0 if k[0] != 0 else 1, k[0]),
     )
     ```
   - Remove inline `sorted(keys, ...)` from line 731 and ensure the idle fallback loop (lines 741-745) iterates over the sorted `keys`.
   - Add a unit test in `tests/test_tasks.py` verifying that when two non-zero chats have queued turns on the same thread without active tasks, `TopicQueue.status` resolves deterministically to the lowest non-zero chat ID.

3. **Casing & Domain Terminology Hygiene (`src/bot.py` & `src/handlers/commands.py`)**:
   - In `src/bot.py:73`, update menu command description to title case `"Topic Queue"`:
     `BotCommand("status", "Check system resources, active Session, and Topic Queue")`
   - Update `tests/test_bot.py:81` to assert `"Topic Queue"`.
   - In `src/handlers/commands.py`:
     - Rename unpacked variables from `safe_ws_name, safe_ws_path` and `ws_name, ws_path` to `project_name, project_path`.
     - Remove redundant alias `safe_workspace = safe_ws_path` at line 216.
     - Rename local metrics `active_tasks, queued_tasks` in `status_handler` to `active_turns, queued_turns`.
     - Standardize `"All sessions"` to `"All Sessions"` (line 259) and `"Flat DM session"` to `"Flat DM Session"` (line 439).

4. **Full Test Suite & Regression Verification**:
   - Ensure `.venv/bin/pytest` passes with zero failures and zero warnings.
   - Ensure `.venv/bin/ruff check .` passes cleanly.

**Blocked by:** None (can start immediately)

**Status:** resolved

## Acceptance Criteria
- [x] `stop_handler` in `src/handlers/commands.py` emits `"Active Turn"`, `"queued Turn(s)"`, and `"No active Turn"`.
- [x] Unit tests in `tests/test_commands.py` assert canonical `"Turn"` strings for `/stop`.
- [x] `tests/test_ecosystem.py` asserts zero occurrences of `"active task"` and `"queued task"` in `src/handlers/commands.py`.
- [x] `TopicQueue.status` in `src/tasks.py` sorts `keys` once at entry, guaranteeing deterministic tie-breaking for idle queues.
- [x] A dedicated unit test in `tests/test_tasks.py` verifies deterministic tie-breaking for idle multi-chat queues.
- [x] `/status` command menu description in `src/bot.py:73` capitalizes `"Topic Queue"`.
- [x] Legacy `ws_` variables and `safe_workspace` alias in `src/handlers/commands.py` are cleaned up.
- [x] Full test suite `.venv/bin/pytest` and `.venv/bin/ruff check .` pass with zero failures and zero warnings.
