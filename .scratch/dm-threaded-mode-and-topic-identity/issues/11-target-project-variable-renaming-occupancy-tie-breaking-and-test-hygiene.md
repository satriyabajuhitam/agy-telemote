# 11: Target Project Variable Renaming, Occupancy-Aware Queue Tie-Breaking & Test Hygiene

## Primary Sources & Contract References
- **Master Specification**: [.scratch/dm-threaded-mode-and-topic-identity/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/dm-threaded-mode-and-topic-identity/spec.md)
- **Relevant Research / Docs**: [docs/research/telegram-dm-topics-analysis.md](file:///srv/agy-workspaces/booster/agy-telemote/docs/research/telegram-dm-topics-analysis.md)
- **ADRs**: [docs/adr/0009-adaptive-dm-threaded-mode-and-composite-topic-identity.md](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0009-adaptive-dm-threaded-mode-and-composite-topic-identity.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (`Topic Queue`, `Topic`, `Session`, `Turn`, `Target Project`, `Subprocess Runner`, `Voice Transcriber`)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `src/handlers/commands.py` (`target_workspace` rename, casing polish)
  - `src/handlers/topics.py` (logger vocabulary cleanup)
  - `src/tasks.py` (`TopicQueue.status` occupancy-aware idle tie-breaking)
  - `src/bot.py` (menu description casing)
  - `tests/test_commands.py` (docstring vocabulary synchronization)
  - `tests/test_tasks.py` (asymmetric idle queue occupancy tie-breaking test)
  - `tests/test_ecosystem.py` (case-insensitive vocabulary regression assertions)
- **Prohibitions (What NOT to do)**:
  - DO NOT use the variable name `target_workspace` or any `workspace` identifier for Target Project paths.
  - DO NOT resolve `TopicQueue.status` to an empty queue when an alternative non-zero chat on the same thread has pending queued turns.
  - DO NOT leave stale `"active task"` or `"queued tasks"` phrases in test docstrings.
  - DO NOT break backward-compatibility for `/new`, `/status`, or `/stop`.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 1: Fast / Standard` (`flash` class)
- **Recommended Model**: `Gemini 3.8 Flash (High)` (or currently active runtime equivalent)
- **Model Rationale & Fallback**: Bounded variable refactoring, queue tie-breaking refinement, docstring updates, and unit test coverage.

## What to build
Eliminate prohibited `"workspace"` variable names, harden idle queue tie-breaking to prioritize non-empty buffers, and synchronize test docstrings with canonical vocabulary:

1. **Rename Prohibited Variable Name (`src/handlers/commands.py`)**:
   - In `src/handlers/commands.py:116`, rename `target_workspace = str(config.PROJECT_DIR)` to `target_project_path = str(config.PROJECT_DIR)`.
   - In `src/handlers/commands.py:208`, update argument passing to `workspace_path=target_project_path`.

2. **Occupancy-Aware Idle Queue Tie-Breaking (`src/tasks.py`)**:
   - In `src/tasks.py:744-752` (`TopicQueue.status`), when resolving chat ID for idle queues on a shared thread, first scan for a non-zero chat that actually has queued turns (`self.queue_size(thread_id, chat_id=key[0]) > 0`):
     ```python
     if resolved_chat_id is None and active_key is None:
         for key in keys:
             if key[0] != 0 and self.queue_size(thread_id, chat_id=key[0]) > 0:
                 resolved_chat_id = key[0]
                 break
         if resolved_chat_id is None:
             for key in keys:
                 if key[0] != 0:
                     resolved_chat_id = key[0]
                     break
     ```
   - In `tests/test_tasks.py`, add a unit test verifying that when chat `100` has 0 queued items and chat `200` has 3 queued items on thread `42`, `TopicQueue.status(42)` resolves to `chat_id == 200` and reports `queued_count == 3`.

3. **Test Docstring & Regression Suite Synchronization**:
   - In `tests/test_commands.py:705, 722, 739, 756`, update test docstrings from `"active task"` and `"queued tasks"` to `"active Turn"` and `"queued Turn(s)"`.
   - In `tests/test_ecosystem.py:383-396`, harden regression assertions to be case-insensitive:
     ```python
     commands_lower = commands_source.lower()
     assert "active task" not in commands_lower
     assert "queued task" not in commands_lower
     ```

4. **Domain Vocabulary & Logging Polish**:
   - In `src/handlers/topics.py:133`, update logger from `"Active agent task cancelled and %d queued tasks drained."` to `"Active Turn cancelled and %d queued turns drained."`.
   - In `src/handlers/commands.py:540, 542`, standardize `"Executing turn"` to `"Executing Turn"`.
   - In `src/bot.py:74`, standardize `"session memory"` to `"Session memory"`.

5. **Full Test Suite & Verification**:
   - Ensure `.venv/bin/pytest` passes with zero failures and zero warnings.
   - Ensure `.venv/bin/ruff check .` passes cleanly.

**Blocked by:** None (can start immediately)

**Status:** resolved

## Acceptance Criteria
- [x] `src/handlers/commands.py` contains zero occurrences of `target_workspace`, using `target_project_path`.
- [x] `TopicQueue.status` in `src/tasks.py` prioritizes non-zero chats with non-empty queues (`queue_size > 0`) during idle tie-breaking.
- [x] `tests/test_tasks.py` covers asymmetric idle queue occupancy tie-breaking.
- [x] `tests/test_commands.py:705-756` docstrings use canonical `"Turn"` terminology.
- [x] `tests/test_ecosystem.py` asserts case-insensitive absence of `"active task"` and `"queued task"`.
- [x] `src/handlers/topics.py:133` logger emits canonical `"Active Turn"`.
- [x] Capitalization of `"Executing Turn"` and `"Session memory"` is standardized.
- [x] Full test suite `.venv/bin/pytest` and `.venv/bin/ruff check .` pass with zero failures and zero warnings.
