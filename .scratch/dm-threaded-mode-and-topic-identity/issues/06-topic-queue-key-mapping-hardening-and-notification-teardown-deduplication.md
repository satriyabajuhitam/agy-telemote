# 06: Topic Queue Key Mapping Hardening & Notification Teardown Deduplication

## Primary Sources & Contract References
- **Master Specification**: [.scratch/dm-threaded-mode-and-topic-identity/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/dm-threaded-mode-and-topic-identity/spec.md)
- **Relevant Research / Docs**: [docs/research/telegram-dm-topics-analysis.md](file:///srv/agy-workspaces/booster/agy-telemote/docs/research/telegram-dm-topics-analysis.md)
- **ADRs**: [docs/adr/0009-adaptive-dm-threaded-mode-and-composite-topic-identity.md](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0009-adaptive-dm-threaded-mode-and-composite-topic-identity.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (`Topic Queue`, `Topic`, `Session`, `Turn`, `Progress Sink`)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `src/tasks.py` (`_TopicKeyDict` mapping contract refactor, boolean key protection, status teardown deduplication, `TopicQueueStatus` composite identity)
  - `tests/test_tasks.py` (dictionary mapping tests, boolean key type checks, notification deduplication tests)
- **Prohibitions (What NOT to do)**:
  - DO NOT break standard mapping contracts: `_TopicKeyDict` must properly handle all `collections.UserDict` methods (`del`, `setdefault`, `update`, `popitem`) without bypassing key normalization.
  - DO NOT allow Python `bool` types (`True`, `False`) to be coerced into integers `1` or `0` in `_norm`.
  - DO NOT duplicate the `_drained` check and `notify_drained` teardown across `_run_wrapped`, `_consumer`, and `_drain_single`; encapsulate in a single helper `_safe_notify_drained`.
  - DO NOT break backward compatibility for existing callers of `TopicQueue`.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 2: Deep Reasoning` (`pro` class)
- **Recommended Model**: `Gemini 3.8 Pro` (or currently active runtime equivalent)
- **Model Rationale & Fallback**: Requires careful asynchronous data structure design, mapping contract compliance via `UserDict`, and clean lifecycle teardown. If Pro quota is constrained, fall back to `Gemini 3.8 Flash (High)` with strict TDD verification on `tests/test_tasks.py`.

## What to build
Harden the internal data structure contracts and turn notification teardown in `src/tasks.py`:

1. **Refactor `_TopicKeyDict` to `collections.UserDict` (`src/tasks.py`)**:
   - Change `_TopicKeyDict` to inherit from `collections.UserDict` instead of raw `dict`.
   - Ensure all key access (`__getitem__`, `__setitem__`, `__delitem__`, `__contains__`, `get`, `setdefault`, `pop`) routes through `_norm`.
   - Update `_norm` to strictly check `type(key) is int` rather than `isinstance(key, int)` so boolean instances are not coerced to integers.
   - Document in the class docstring that bare integer subscripting (`dict[thread_id]`) is reserved strictly for single-user legacy test backward compatibility.
2. **Encapsulate Status Bubble Teardown (`src/tasks.py`)**:
   - Extract a private helper `async def _safe_notify_drained(self, thread_id: int, turn: QueuedTurn) -> None` on `TopicQueue`.
   - Centralize checking `not getattr(turn, "_drained", False)`, setting `turn._drained = True`, suppressing exceptions, and invoking `await self._notifier.notify_drained(thread_id, turn.prompt, status_msg_id)`.
   - Replace the triplicated notification blocks in `_run_wrapped`, `_consumer`, and `_drain_single` with `await self._safe_notify_drained(...)`.
3. **Enhance `TopicQueueStatus` Dataclass (`src/tasks.py`)**:
   - Add `chat_id: Optional[int] = None` to the `TopicQueueStatus` dataclass.
   - In `TopicQueue.status(self, thread_id: int, chat_id: Optional[int] = None) -> TopicQueueStatus`, pass `chat_id` into the returned status object so composite identity is fully represented.
4. **Test Suite Verification (`tests/test_tasks.py`)**:
   - Add tests verifying `del d[thread_id]`, `d.setdefault(thread_id, default)`, and `update` work properly on `_TopicKeyDict`.
   - Add tests asserting passing `True` or `False` does not normalize to `(0, 1)` or `(0, 0)`.
   - Verify `_safe_notify_drained` deduplicates calls cleanly.

**Blocked by:** None (can start immediately)

**Status:** completed

## Acceptance Criteria
- [x] `_TopicKeyDict` inherits from `collections.UserDict` and properly normalizes keys across `__delitem__`, `setdefault`, and all standard mapping methods.
- [x] `_norm` checks `type(key) is int`, preventing boolean coercion.
- [x] Status bubble notification teardown is deduplicated into `_safe_notify_drained` across `_run_wrapped`, `_consumer`, and `_drain_single`.
- [x] `TopicQueueStatus` includes `chat_id: Optional[int] = None` and is populated by `TopicQueue.status(...)`.
- [x] `tests/test_tasks.py` covers all hardened mapping operations, and `.venv/bin/pytest` and `.venv/bin/ruff check .` pass with zero failures and zero warnings.
