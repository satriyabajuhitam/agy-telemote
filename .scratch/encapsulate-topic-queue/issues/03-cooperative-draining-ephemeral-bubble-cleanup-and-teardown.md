# 03: Cooperative Draining, Ephemeral Bubble Cleanup & Teardown

## Primary Sources & Contract References
- **Master Specification**: [.scratch/encapsulate-topic-queue/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/encapsulate-topic-queue/spec.md)
- **ADRs**:
  - [ADR-0008: Encapsulate Concurrency Control and Dispatch Lifecycle into Topic Queue](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0008-encapsulate-concurrency-control-in-topic-queue.md)
  - [ADR-0007: Consolidate Outbound Delivery & Live Status into a Presentation Module](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0007-consolidate-outbound-delivery-and-live-status-into-presentation-module.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (Topic Queue, Queue Notifier, Ingested Prompt, Turn, Gateway)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `src/tasks.py` (`drain`, `cancel`, `cancel_all`, `_is_shutting_down` lifecycle guards)
  - `tests/test_tasks.py` (Deterministic tests verifying cancellation, unexecuted turn status bubble cleanup, and teardown)
- **Prohibitions (What NOT to do)**:
  - Do NOT leave `drain()` as a synchronous method: `drain` must be defined as `async def drain(self, thread_id: int) -> int:`.
  - Do NOT let a failure during `notify_drained` crash or abort the draining loop; wrap each notification call defensively in `try ... except Exception:`.
  - Do NOT accept new `dispatch()` calls after `cancel_all()` has initiated gateway teardown; raise `RuntimeError("Cannot dispatch turn: TopicQueue is shutting down.")`.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 2: Deep Reasoning` (`pro` class)
- **Recommended Model**: `Gemini 3.8 Pro`
- **Model Rationale & Fallback**: Delicate cancellation timing, asynchronous queue draining loops, defensive Telegram status cleanup, and graceful worker task joins.

## What to build
Implement cooperative task cancellation, queue draining with ephemeral status bubble cleanup, and bounded teardown for `TopicQueue`:
1. Implement `async def drain(self, thread_id: int) -> int`:
   - Cancel the active turn task for `thread_id` via `self.cancel(thread_id)`.
   - Purge all pending queued turns from the topic queue.
   - For every purged turn, call `await self._notifier.notify_drained(thread_id, item.prompt, item.status_msg_id)` wrapped in `try ... except Exception:` to ensure status bubbles and reactions are deleted without interrupting the drain loop.
   - Return the count of drained pending items.
2. Implement `cancel(self, thread_id: int) -> bool`:
   - Retrieve `_active_tasks.get(thread_id)`.
   - If task exists and is not done, invoke `task.cancel()` and return `True`.
   - Return `False` if no active task is running.
3. Implement `async def cancel_all(self, timeout: float = 3.0) -> None`:
   - Set `self._is_shutting_down = True`.
   - Drain all topic queues across all known topics.
   - Cancel and gather all consumer tasks with `asyncio.wait_for(..., timeout=timeout)` and `return_exceptions=True`.
4. In `dispatch()`, check `if self._is_shutting_down:` and raise `RuntimeError("Cannot dispatch turn: TopicQueue is shutting down.")`.
5. Update unit tests in `tests/test_tasks.py` to `await registry.drain(...)`, and assert that drained items trigger `notify_drained` calls and leave queues empty.

**Blocked by:** 02: Deep TopicQueue Engine with RAII Concurrency & FIFO Consumer

**Status:** resolved

## Acceptance Criteria
- [x] `drain(thread_id)` is an async coroutine returning the number of drained queued items.
- [x] Active turn task is cancelled immediately when `drain(thread_id)` is called.
- [x] For all unexecuted items in the queue, `notify_drained` is called with the corresponding `status_msg_id`.
- [x] Network exceptions during `notify_drained` are swallowed defensively so all pending items are drained.
- [x] `cancel(thread_id)` cancels the active task and returns boolean status accurately.
- [x] `cancel_all(timeout=3.0)` sets `_is_shutting_down`, drains all topics, and cleanly terminates consumer tasks.
- [x] `dispatch()` rejects prompts with `RuntimeError` during or after `cancel_all()`.
- [x] Tests in `tests/test_tasks.py` verify async drain, status cleanup, and teardown cleanly.
- [x] All tests and linters pass.
