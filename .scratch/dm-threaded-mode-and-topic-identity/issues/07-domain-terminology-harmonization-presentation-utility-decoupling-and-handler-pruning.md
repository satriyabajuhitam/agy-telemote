# 07: Domain Terminology Harmonization, Presentation Utility Decoupling & Handler Pruning

## Primary Sources & Contract References
- **Master Specification**: [.scratch/dm-threaded-mode-and-topic-identity/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/dm-threaded-mode-and-topic-identity/spec.md)
- **Relevant Research / Docs**: [docs/research/telegram-dm-topics-analysis.md](file:///srv/agy-workspaces/booster/agy-telemote/docs/research/telegram-dm-topics-analysis.md)
- **ADRs**: [docs/adr/0009-adaptive-dm-threaded-mode-and-composite-topic-identity.md](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0009-adaptive-dm-threaded-mode-and-composite-topic-identity.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (`Topic Queue`, `Topic`, `Session`, `Presentation`, `Target Project`)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `src/handlers/commands.py` (replace `task_registry` with `topic_queue`, prune duplicate `BadRequest` keywords, remove dead `_topic_queue_status`, harmonize `"Active Session preserved"` capitalization)
  - `src/handlers/topics.py` (replace `task_registry` with `topic_queue`, import `truncate_topic_title` from `presentation`)
  - `src/handlers/messages.py` (verify `topic_queue` usage)
  - `src/bot.py` (replace `from .tasks import registry as task_registry` with `from .tasks import topic_queue`)
  - `src/presentation.py` (host `truncate_topic_title(title: Optional[str], max_utf16_units: int = 128) -> str`)
  - `src/tasks.py` (deprecate aliases `TaskRegistry` / `registry`)
  - `tests/test_ecosystem.py` (assert zero occurrences of `task_registry` across handler and bot source code)
  - `tests/test_commands.py`, `tests/test_topics.py`, `tests/test_bot.py` (update imports and mock references)
- **Prohibitions (What NOT to do)**:
  - DO NOT use the prohibited domain term `task_registry` in imports or call sites; strictly use `topic_queue` per `CONTEXT.md`.
  - DO NOT leave `truncate_topic_title` in `src/handlers/topics.py`; sibling handler modules must not cross-import transport presentation formatting helpers.
  - DO NOT leave redundant underscore keyword checks in `new_handler`.
  - DO NOT leave dead unused variable assignments (`_topic_queue_status`) in `status_handler`.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 1: Fast / Standard` (`flash` class)
- **Recommended Model**: `Gemini 3.8 Flash (High)` (or currently active runtime equivalent)
- **Model Rationale & Fallback**: Straightforward import and domain terminology harmonizations, presentation utility extraction, dead code pruning, and static ecosystem assertion checks.

## What to build
Harmonize domain terminology and decouple handlers across the codebase:

1. **Purge Prohibited Domain Term `task_registry`**:
   - In [`src/handlers/commands.py`](file:///srv/agy-workspaces/booster/agy-telemote/src/handlers/commands.py#L21), [`src/handlers/topics.py`](file:///srv/agy-workspaces/booster/agy-telemote/src/handlers/topics.py#L9), and [`src/bot.py`](file:///srv/agy-workspaces/booster/agy-telemote/src/bot.py#L25), replace `from ..tasks import registry as task_registry` with `from ..tasks import topic_queue`.
   - Update call sites (`task_registry.drain(...)` $\rightarrow$ `topic_queue.drain(...)`, `task_registry.cancel(...)` $\rightarrow$ `topic_queue.cancel(...)`, etc.).
   - In [`src/tasks.py`](file:///srv/agy-workspaces/booster/agy-telemote/src/tasks.py#L729-L731), mark `TaskRegistry = TopicQueue` and `registry = topic_queue` as deprecated backwards-compatibility aliases.
2. **Relocate `truncate_topic_title` to `src/presentation.py`**:
   - Move `truncate_topic_title` into [`src/presentation.py`](file:///srv/agy-workspaces/booster/agy-telemote/src/presentation.py) alongside existing formatting and outbound delivery adapters.
   - Update signature to `def truncate_topic_title(title: Optional[str], max_utf16_units: int = 128) -> str` and export in `__all__`.
   - Update imports in `src/handlers/commands.py` and `src/handlers/topics.py` to import from `..presentation` (or `.presentation`).
3. **Prune Redundant `BadRequest` Checking in `new_handler`**:
   - In [`src/handlers/commands.py`](file:///srv/agy-workspaces/booster/agy-telemote/src/handlers/commands.py#L155-L167), remove the redundant underscore-separated `any(...)` check. The preceding space-separated `clean_err = err_msg.replace("_", " ")` check covers all variations.
4. **Clean Status Handler Dead Code & Harmonize Capitalization**:
   - In `status_handler` ([`src/handlers/commands.py#L551`](file:///srv/agy-workspaces/booster/agy-telemote/src/handlers/commands.py#L551)), remove the dead `_topic_queue_status = ...` assignment.
   - Standardize `"Active Session preserved"` capitalization across command replies (e.g. line 193).
5. **Ecosystem & Regression Testing**:
   - Add assertion in `tests/test_ecosystem.py` verifying zero occurrences of `task_registry` across `src/handlers/` and `src/bot.py`.
   - Update existing test files referencing `task_registry` to use `topic_queue`.

**Blocked by:** Ticket 06

**Status:** completed

## Acceptance Criteria
- [x] `src/handlers/commands.py`, `src/handlers/topics.py`, and `src/bot.py` import and call `topic_queue`, with zero occurrences of `task_registry`.
- [x] `truncate_topic_title` is hosted in `src/presentation.py` and safely accepts `Optional[str]`.
- [x] Redundant `BadRequest` underscore keyword check in `new_handler` is pruned.
- [x] Dead variable `_topic_queue_status` in `status_handler` is removed.
- [x] `"Active Session preserved"` capitalization is standardized across `commands.py`.
- [x] `tests/test_ecosystem.py` asserts zero occurrences of `task_registry`, and `.venv/bin/pytest` and `.venv/bin/ruff check .` pass with zero failures and zero warnings.
