# 07: Remedy Concurrency Contention Drain & Status Bubble Cleanup

## Primary Sources & Contract References
- **Master Specification**: [.scratch/encapsulate-topic-queue/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/encapsulate-topic-queue/spec.md) (Section 3: Invariant 4 "NO Zombie Status Bubbles"; Section 2.A US 7 & US 8)
- **ADRs**:
  - [ADR-0008: Encapsulate Concurrency Control and Dispatch Lifecycle into Topic Queue](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0008-encapsulate-concurrency-control-in-topic-queue.md)
  - [ADR-0007: Consolidate Outbound Delivery & Live Status into a Presentation Module](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0007-consolidate-outbound-delivery-and-live-status-into-presentation-module.md)
- **Code Review Findings**:
  - `[CRIT-01]` / `[SPEC-HIGH-01]`: Status bubble and reaction leak when cancelling a turn waiting on cross-topic `_concurrency_semaphore`.

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `src/tasks.py` (`TopicQueue._consumer`, `TopicQueue.drain`, `TopicQueue.cancel`, active turn tracking)
  - `tests/test_tasks.py` (Contention draining & bubble deletion tests)
- **Prohibitions (What NOT to do)**:
  - Do NOT allow any cancelled turn to leak its Telegram status bubble or emoji reaction, regardless of whether it was queued in `q`, waiting on `_concurrency_semaphore`, or executing in `TurnRunner`.
  - Do NOT return a false count of `0` from `drain()` when a turn waiting on semaphore contention was cancelled.
  - Do NOT use arbitrary sleeps in tests; synchronize using `asyncio.Event` barriers.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 2: Complex / Architecture` (`pro` class)
- **Recommended Model**: `Gemini 3.8 Pro (High)`
- **Model Rationale & Fallback**: Fixes asynchronous cancellation cleanup invariants and status synchronization under saturated semaphore contention.

## What to build
1. **Active Turn Record Tracking**:
   - In `TopicQueue`, track the current active turn object per thread: `self._active_turns: dict[int, QueuedTurn] = {}`.
   - Update `self._active_turns[thread_id] = turn` upon dequeuing in `_consumer`, and clear it when the turn finishes or is cancelled.
2. **Cooperative Cleanup on Concurrency Contention Cancellation**:
   - In `TopicQueue._consumer`, wrap `async with self._concurrency_semaphore:` with a cancellation handler: if `asyncio.CancelledError` occurs before `_execute_turn` starts (or during semaphore acquisition), ensure `await self._notifier.notify_drained(thread_id, turn.prompt, turn.status_msg_id)` is invoked cleanly before re-raising `CancelledError`.
   - In `drain(thread_id)`: accurately account for turns that were dequeued from `q` but cancelled before execution completed, ensuring their status bubbles and reactions are safely cleaned up and counted in `drain()`'s return value.
3. **Deterministic Verification Tests**:
   - In `tests/test_tasks.py`, write a dedicated test using `asyncio.Event` barriers:
     - Saturate `MAX_CONCURRENT_AGENTS` with 2 active tasks.
     - Dispatch a 3rd turn in Topic C. Verify it reaches `position == 1` and registers status bubble ID.
     - Call `await topic_queue.drain(C)`.
     - Verify `drain()` returns `1`, the notifier receives `notify_drained(C, prompt, status_msg_id)`, and no zombie status bubbles remain.

**Blocked by:** 06

**Status:** resolved

## Acceptance Criteria
- [x] `TopicQueue` tracks active turn objects (`self._active_turns`) across the turn lifecycle.
- [x] When a turn is cancelled while waiting on `self._concurrency_semaphore`, its status bubble is deleted and reaction removed via `notify_drained`.
- [x] `drain(thread_id)` accounts for semaphore-contended cancelled turns in its returned integer count.
- [x] Deterministic unit tests in `tests/test_tasks.py` verify that draining a semaphore-blocked turn triggers `notify_drained` and returns `1`.
- [x] All tests in `tests/test_tasks.py` pass and `.venv/bin/ruff check .` succeeds.
