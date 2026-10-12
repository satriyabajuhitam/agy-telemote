# 09: Polish Dispatch Position Races, Shutdown Cleanup & Test Timing

## Primary Sources & Contract References
- **Master Specification**: [.scratch/encapsulate-topic-queue/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/encapsulate-topic-queue/spec.md) (Section 3: Invariant 4 "NO Zombie Status Bubbles", Invariant 5 "NO Arbitrary Sleep-Based Tests"; Section 4 Lines 236–237)
- **ADRs**:
  - [ADR-0008: Encapsulate Concurrency Control and Dispatch Lifecycle into Topic Queue](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0008-encapsulate-concurrency-control-in-topic-queue.md)
  - [ADR-0003: Lock Gateway to Single-Project Mode](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0003-lock-gateway-to-single-project-mode.md)
- **Code Review Findings**:
  - `[CRIT-01]` / `[EDGE-02]`: In-flight dispatches race in position calculation causing collisions and suppressed execution transitions.
  - `[CRIT-02]` / `[EDGE-01]`: Zombie status bubble leaked upon shutdown rejection during `dispatch()` notification.
  - `[DIV-01]`: 0-Based vs 1-Based position decrement recalculation emitting duplicate "Thinking..." edits.
  - `[WARN-02]`: Duplicated position calculation in `dispatch()` and `enqueue()`.
  - `[WARN-05]` / `[NEG-01]`: Arbitrary sleep in `tests/test_tasks.py#L932`.

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `src/tasks.py` (`TopicQueue._calculate_position`, `TopicQueue.dispatch`, `TopicQueue._consumer`)
  - `tests/test_tasks.py` (Regression tests for concurrent dispatches, shutdown cleanup, and deterministic barrier tests)
- **Prohibitions (What NOT to do)**:
  - Do NOT leak any status bubbles or reactions if `cancel_all()` / shutdown interrupts `dispatch()` right after `notify_queued`.
  - Do NOT compute identical queue positions for multiple in-flight dispatches arriving concurrently.
  - Do NOT use arbitrary sleeps (`asyncio.sleep`) in tests; use deterministic synchronization.
  - Do NOT emit `new_pos = 0` to items still waiting in queue; reserve `position == 0` for active execution transitions.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 1: Fast / Standard` (`flash` class)
- **Recommended Model**: `Gemini 3.8 Flash (High)`
- **Model Rationale & Fallback**: Concrete position offset calculation, shutdown exception cleanup guard, 1-based index adjustment, and test sleep removal.

## What to build
1. **Deduplicate & Fix In-Flight Dispatch Position Accounting**:
   - Extract `_calculate_position(self, thread_id: int, q: _TopicQueueBuffer) -> int` to serve both `dispatch()` and `enqueue()`.
   - Incorporate in-flight dispatches ahead of the current turn using `in_flight = max(0, self._dispatching.get(thread_id, 0) - 1)` so that rapid concurrent dispatches receive strictly sequential queue positions (`position = offset + q.qsize() + in_flight`).
2. **Defensive Cleanup on Shutdown Interruption During Dispatch**:
   - In `TopicQueue.dispatch()`, if `self._is_shutting_down` is detected after `notify_queued()` returns, safely invoke `await self._notifier.notify_drained(thread_id, prompt, status_msg_id)` before raising `RuntimeError` to prevent permanent zombie status bubbles in Telegram.
3. **1-Based Position Decrement Recalculation**:
   - In `TopicQueue._consumer`, update waiting turns recalculation to use `enumerate(q.get_pending(), 1)` (1-based position). Items waiting in queue receive `"📥 Queued at position #N..."`, reserving `position == 0` transitions strictly for when semaphore acquisition occurs.
4. **Eliminate Arbitrary Sleep in Unit Tests**:
   - In `tests/test_tasks.py` (`test_topic_queue_dispatch_shutdown_during_notification`), remove `await asyncio.sleep(0.01)` and synchronize deterministically against `queue._is_shutting_down` or an event barrier.
5. **Deterministic Verification Tests**:
   - Add unit tests verifying concurrent dispatches on the same thread receive monotonically increasing queue positions.
   - Add unit tests verifying `notify_drained` is called if shutdown occurs while `dispatch()` is in-flight.

**Blocked by:** 08 (unblocked — Frontier)

**Status:** resolved

## Acceptance Criteria
- [x] `_calculate_position()` is extracted and shared between `dispatch()` and `enqueue()`.
- [x] Concurrent in-flight dispatches on the same thread compute sequential, collision-free queue positions using `_dispatching` offset.
- [x] If `cancel_all()` or shutdown interrupts `dispatch()` after `notify_queued()`, `notify_drained()` is invoked to clean up the status bubble before `RuntimeError` is raised.
- [x] `_consumer` recalculates waiting turn positions using 1-based indexing (`enumerate(..., 1)`), eliminating duplicate `"Thinking..."` edits.
- [x] Arbitrary `asyncio.sleep(0.01)` in `tests/test_tasks.py` is replaced with deterministic event synchronization.
- [x] All tests in `tests/test_tasks.py` pass and `.venv/bin/ruff check .` succeeds.
