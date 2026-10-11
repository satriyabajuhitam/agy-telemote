# 06: Consumer Lifecycle Synchronization & Immediate Dispatch Acknowledgement

## Primary Sources & Contract References
- **Master Specification**: [.scratch/encapsulate-topic-queue/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/encapsulate-topic-queue/spec.md) (Section 5: Worker Lifecycle Synchronization; Section 2.B)
- **ADRs**:
  - [ADR-0008: Encapsulate Concurrency Control and Dispatch Lifecycle into Topic Queue](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0008-encapsulate-concurrency-control-in-topic-queue.md)
  - [ADR-0007: Consolidate Outbound Delivery & Live Status into a Presentation Module](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0007-consolidate-outbound-delivery-and-live-status-into-presentation-module.md)
- **Code Review Findings**:
  - `[SPEC-CRIT-01]`: Teardown race between `notify_queued` and `q.put` leading to `KeyError: thread_id` and orphaned turns.
  - `[SPEC-DIV-01]`: Head-of-queue immediate status acknowledgement suppressed (`position == 0`).

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `src/tasks.py` (`TopicQueue.dispatch`, `TopicQueue._consumer`, `TopicQueue._get_or_create_queue`)
  - `tests/test_tasks.py` (Concurrency and lifecycle edge cases)
- **Prohibitions (What NOT to do)**:
  - Do NOT allow `_consumer` to pop or delete queues from `self._queues` while a dispatch is in progress or when the queue still contains items.
  - Do NOT suppress `notify_queued` when `position == 0`.
  - Do NOT use arbitrary sleeps in tests; synchronize using `asyncio.Event`.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 2: Complex / Architecture` (`pro` class)
- **Recommended Model**: `Gemini 3.8 Pro (High)`
- **Model Rationale & Fallback**: Solves an asynchronous race condition between consumer worker termination and concurrent dispatch task execution.

## What to build
1. **Fix Worker & Queue Lifecycle Teardown Race**:
   - In `_consumer`, replace bare dictionary lookup `q = self._queues[thread_id]` with safe retrieval via `self._get_or_create_queue(thread_id)` to prevent `KeyError` crashes.
   - Synchronize queue lifecycle so that if `dispatch()` creates or retrieves a queue and suspends during `notify_queued`, the finishing consumer does not discard the queue from `self._queues` or strand prompts. Ensure `self._queues[thread_id]` remains stable while dispatches are in flight or workers are running.
2. **Restore Immediate Head-of-Queue Acknowledgement**:
   - In `TopicQueue.dispatch()`, remove the restrictive `if position > 0:` guard. Always invoke `notified_id = await self._notifier.notify_queued(thread_id, prompt, position)` so that `position == 0` turns receive their initial `"⚙️ Connecting to agent..."` / `"🤔 Thinking..."` status bubble and reaction acknowledgement.
3. **Deterministic Verification Tests**:
   - Add unit tests in `tests/test_tasks.py` verifying `dispatch()` for an idle topic invokes `notify_queued` with `position == 0` and attaches `status_msg_id`.
   - Add unit tests reproducing the race condition: simulate an active worker completing its turn while a new dispatch is awaiting `notify_queued`, verifying that the prompt is not dropped, no `KeyError` is thrown, and the turn executes successfully.

**Blocked by:** None (can start immediately — Frontier)

**Status:** resolved

## Acceptance Criteria
- [x] In `src/tasks.py`, `_consumer` accesses queues safely via `self._get_or_create_queue(thread_id)` without risk of `KeyError`.
- [x] In `src/tasks.py`, `dispatch()` maintains queue stability across `await self._notifier.notify_queued(...)` calls so no dispatched prompts are lost in orphaned queues.
- [x] In `src/tasks.py`, `dispatch()` invokes `self._notifier.notify_queued` for both `position == 0` and `position > 0`, updating `turn.status_msg_id`.
- [x] Unit tests in `tests/test_tasks.py` deterministically verify immediate head-of-queue notifications and rapid sequential dispatches.
- [x] All tests in `tests/test_tasks.py` and across the test suite pass with zero regressions (`.venv/bin/pytest`).
- [x] Code formatting and linting pass with `.venv/bin/ruff check .`.

