# 04: Composite Topic Queue Isolation & Active Turn Cancellation Status Teardown

## Primary Sources & Contract References
- **Master Specification**: [.scratch/dm-threaded-mode-and-topic-identity/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/dm-threaded-mode-and-topic-identity/spec.md)
- **Relevant Research / Docs**: [docs/research/telegram-dm-topics-analysis.md](file:///srv/agy-workspaces/booster/agy-telemote/docs/research/telegram-dm-topics-analysis.md)
- **ADRs**: [docs/adr/0009-adaptive-dm-threaded-mode-and-composite-topic-identity.md](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0009-adaptive-dm-threaded-mode-and-composite-topic-identity.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (`Topic Queue`, `Topic`, `Session`, `Turn`, `Progress Sink`)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `src/tasks.py` (`TopicQueue` composite `(chat_id, thread_id)` partitioning & active turn cancellation status bubble cleanup)
  - `src/handlers/commands.py` (pass `chat_id` into `task_registry` calls and eliminate triplicated `inspect.isawaitable` cancellation boilerplate)
  - `src/handlers/topics.py` (pass `chat_id` into `task_registry.drain`)
  - `tests/test_tasks.py` (multi-user flat DM queue isolation & active turn cancellation status teardown tests)
  - `tests/test_commands.py` & `tests/test_topics.py` (verify `task_registry` invocations with `chat_id`)
- **Prohibitions (What NOT to do)**:
  - DO NOT break backward compatibility for existing unit tests or callers invoking `cancel(thread_id)`, `drain(thread_id)`, `is_active(thread_id)`, `queue_size(thread_id)`, `status(thread_id)`, or `join(thread_id)` with only a positional `thread_id: int` (resolve default/fallback key cleanly when `chat_id` is `None`).
  - DO NOT allow User A's `/stop`, `/clear`, or flat-fallback `/new` in flat DM (`thread_id = 0`) to cancel or drain User B's active or queued turns on `thread_id = 0`.
  - DO NOT leave orphaned `"⚙️ Running..."` status bubbles when an actively executing turn (`turn.is_executing == True`) is cancelled via `drain()`.
  - DO NOT introduce arbitrary `asyncio.sleep` delays in tests; use deterministic `asyncio.Event` primitives.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 2: Deep Reasoning` (`pro` class)
- **Recommended Model**: `Gemini 3.8 Pro` (or currently active runtime equivalent)
- **Model Rationale & Fallback**: Requires careful asynchronous state partitioning across `TopicQueue` internal dictionaries (`_queues`, `_workers`, `_active_tasks`, `_active_turns`, `_active_prompts`, `_dispatching`), backward-compatible key resolution, and deterministic cancellation cleanup. If Pro quota is constrained, fall back to `Gemini 3.8 Flash (High)` with strict TDD verification on `tests/test_tasks.py`.

## What to build
Complete end-to-end multi-user concurrency isolation for flat 1-on-1 DMs (`thread_id = 0`) in the in-memory `TopicQueue` and ensure clean status bubble deletion when active turns are cancelled:

1. **Composite Relational Keying in `TopicQueue` (`src/tasks.py`)**:
   - Upgrade internal state dictionaries (`_queues`, `_workers`, `_active_tasks`, `_active_turns`, `_active_prompts`, `_dispatching`) to key by composite coordinate `(chat_id, thread_id)` (where `chat_id` defaults to `prompt.chat_id or 0` during `dispatch(prompt)`).
   - Update `cancel`, `drain`, `is_active`, `queue_size`, `status`, and `join` signatures to accept `chat_id: Optional[int] = None` (e.g. `drain(self, thread_id: int, chat_id: Optional[int] = None) -> int`). When `chat_id` is explicitly provided, operate strictly on `(chat_id, thread_id)`; when `chat_id is None`, resolve matching keys for `thread_id` (preserving 100% backward compatibility with single-argument callers and tests).
2. **Deterministic Status Bubble Cleanup on Active Turn Cancellation (`src/tasks.py`)**:
   - In `TopicQueue.drain()` and `_consumer()`, ensure that when an actively executing turn (`turn.is_executing == True`) is cancelled, `notifier.notify_drained` is invoked (if not already drained) alongside `sink._safe_delete_status()` so that `"⚙️ Running..."` status messages and user message reactions are deterministically cleaned up.
3. **Caller Wiring & Boilerplate Elimination (`src/handlers/commands.py`, `src/handlers/topics.py`)**:
   - Pass `chat_id=chat_id` to `task_registry.drain(thread_id, chat_id=chat_id)`, `task_registry.cancel(thread_id, chat_id=chat_id)`, and `task_registry.status(thread_id, chat_id=chat_id)` across `new_handler`, `stop_handler`, `clear_handler`, `delete_handler`, `status_handler`, and `topic_closed_handler`.
   - Remove the triplicated `cancel_res = task_registry.cancel(...); if inspect.isawaitable(cancel_res): await cancel_res` boilerplate in `new_handler`, `clear_handler`, and `delete_handler` where `await task_registry.drain(...)` is already called.

**Blocked by:** None (can start immediately)

**Status:** resolved

## Acceptance Criteria
- [x] `TopicQueue` isolates concurrent flat DM sessions (`thread_id = 0`) across distinct `chat_id`s so User 1 (`chat_id=101, thread_id=0`) calling `drain` / `cancel` does not affect User 2 (`chat_id=202, thread_id=0`).
- [x] Existing single-argument calls (`cancel(thread_id)`, `drain(thread_id)`, `status(thread_id)`, etc.) remain 100% backward compatible.
- [x] Cancelling an actively executing turn (`turn.is_executing == True`) via `drain()` cleans up the status bubble and reaction via `notify_drained` without leaving orphaned messages.
- [x] Triplicated `inspect.isawaitable` cancellation boilerplate in `src/handlers/commands.py` is removed in favor of `await task_registry.drain(..., chat_id=chat_id)`.
- [x] All handlers in `src/handlers/commands.py` and `src/handlers/topics.py` forward `chat_id` to `task_registry`.
- [x] Full test suite `.venv/bin/pytest` and `.venv/bin/ruff check .` pass with zero failures and zero warnings.
