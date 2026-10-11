Status: ready-for-agent

# Specification: Encapsulate Concurrency Control inside the Topic Queue Module

## Primary Sources & Context References

- **Architecture Review**: `.scratch/architecture-review-20261009-192500.html` (Candidate 4: Encapsulate Concurrency Control inside the Topic Queue Module)
- **Governing ADRs**:
  - [ADR-0008: Encapsulate Concurrency Control and Dispatch Lifecycle into Topic Queue](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0008-encapsulate-concurrency-control-in-topic-queue.md)
  - [ADR-0007: Consolidate Outbound Delivery & Live Status into a Presentation Module](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0007-consolidate-outbound-delivery-and-live-status-into-presentation-module.md)
  - [ADR-0006: Collapse Multi-Part Media & Voice Ingestion into an Intake Module](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0006-collapse-multipart-media-and-voice-into-intake-module.md)
  - [ADR-0005: Collapse Subprocess Runner and Progress Stream Orchestration](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0005-collapse-subprocess-runner-and-progress-stream-orchestration.md)
  - [ADR-0001: Standalone CLI Streaming Decoupling](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0001-standalone-cli-streaming-decoupling.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (Topic Queue, Queue Notifier, Ingested Prompt, Turn, Session, Progress Sink, Presentation, Gateway, Target Project, Subprocess Runner)

## Problem Statement

Currently, `src/tasks.py` (`TaskRegistry`) exposes a low-level, generic callback queue (`QueueItem(execute_fn=...)`) while leaking internal concurrency state across handlers:

1. **Leaked Execution Orchestration**: Callers in `src/handlers/messages.py` must manually inspect queue size, send initial status messages ("Queued at position #N..."), query `db.get_topic` to resolve Target Project directory, model, and conversation ID, construct `TurnSession` and `TelegramProgressSink`, assemble a multi-stage async execution closure calling `TurnRunner().run_turn()`, and wrap it in a generic `QueueItem` object. This forces the message router to act as an execution orchestrator rather than a thin presentation adapter.
2. **Leaked Concurrency Primitives**: `pause_concurrency` and `resume_concurrency` are publicly exposed on `TaskRegistry`. In `src/handlers/commands.py`, `/stop` and `/clear` manually invoke `task_registry.pause_concurrency(thread_id)` alongside `drain(thread_id)` due to unclear interface invariants (even though `drain()` calls it internally).
3. **Obsolete Interactive Pause Logic**: Mid-turn interactive permission pauses were rendered obsolete under ADR-0001 (`--dangerously-skip-permissions`), yet semaphore release/re-acquire logic remains exposed on the public interface and maintained via an ad-hoc tracking set (`_holding_semaphore`).
4. **Abandoned Status Bubbles on Drain**: When pending items in a queue are drained (e.g. during `/stop` or `/clear`), their Telegram status bubbles ("Queued at position #N...") and reactions are left behind in the topic, confusing users with permanent pending indicators.
5. **Wide and Shallow Interface**: The public interface is cluttered with 10 methods (`enqueue`, `pause_concurrency`, `resume_concurrency`, `cancel`, `drain`, `is_active`, `queue_size`, `count`, `queued_count`, `cancel_all`), lacking a cohesive domain dispatch lifecycle.

## Solution

Deepen the Topic Queue module (`src/tasks.py`) into a domain-aligned module centered around the canonical `TopicQueue` class:

1. **Deep Domain Dispatcher**: `TopicQueue.dispatch(prompt: IngestedPrompt) -> int` accepts immutable `IngestedPrompt` objects directly. It coordinates session lookup, progress sink instantiation, queue position announcements, and `TurnRunner` execution, shrinking handler routing in `messages.py` to a single call: `await topic_queue.dispatch(prompt)`.
2. **Encapsulated Concurrency Control**: Cross-topic concurrency (`MAX_CONCURRENT_AGENTS = 2`) is managed strictly via an internal async RAII context manager (`async with self._concurrency_semaphore:`) wrapping Turn execution. `pause_concurrency` and `resume_concurrency` are completely eliminated from the public interface. Standard asyncio cancellation guarantees immediate semaphore permit release upon turn cancellation or draining.
3. **Queue Notification Seam**: Introduce a pluggable `QueueNotifier` protocol (backed in production by `TelegramQueueNotifier` using `src/presentation.py`) that coordinates initial status bubble creation, position decrement updates, and abandoned bubble cleanup without coupling `TopicQueue` to Telegram Bot API details.
4. **Cooperative Draining with Bubble Cleanup**: `await drain(thread_id)` cancels the active turn task (releasing the concurrency permit via RAII), drains pending `IngestedPrompt` objects, and cleans up their status bubbles and reactions via `QueueNotifier.notify_drained`, preventing phantom bubbles in Telegram.
5. **Deterministic Testing Surface**: Provide a centralized, deterministic test suite (`tests/test_tasks.py`) using an injected test runner and `asyncio.Event` barriers to verify FIFO ordering, concurrency saturation (`MAX_CONCURRENT_AGENTS = 2`), cancellation, and queue completion via `await topic_queue.join(thread_id)` without arbitrary sleeps or live subprocesses.
6. **Zero-Ripple Backwards Compatibility**: Export `TopicQueue` as the canonical class and `topic_queue` as the singleton instance in `src/tasks.py`, retaining `TaskRegistry = TopicQueue` and `registry = topic_queue` aliases for seamless migration across existing callers.

## User Stories

1. As a topic participant sending multiple instructions in rapid succession, I want prompts within the same topic to execute in strict FIFO order, so that subsequent agent turns build sequentially upon previous turn outcomes.
2. As a gateway operator hosting multiple concurrent topics, I want concurrent agent executions across all topics to be capped at `MAX_CONCURRENT_AGENTS = 2`, so that CPU and memory on the host machine are not exhausted.
3. As a topic participant whose prompt is queued behind an active turn, I want an immediate status bubble notifying me of my position ("📥 Queued at position #N. Waiting for previous task to complete..."), so that I know my prompt has been acknowledged and is waiting.
4. As a topic participant waiting in a queue, I want my status bubble to automatically update when turns ahead of me finish, so that I can see my position decrement toward active execution.
5. As a topic participant whose queued prompt reaches the head of the queue, I want the status bubble to update smoothly to "⚙️ Connecting to agent..." (if attachments are present) or "🤔 Thinking..." before turn streaming begins.
6. As a topic participant issuing `/stop`, I want the currently running turn in my topic to be immediately aborted and all pending queued prompts to be purged, so that runaway agent executions and queued commands stop immediately.
7. As a topic participant issuing `/stop`, I want status bubbles and message reactions for drained, unexecuted prompts to be cleanly deleted and cleared, so that abandoned "Queued..." messages do not clutter the topic.
8. As a topic participant issuing `/clear`, I want pending queued prompts in the topic to be drained and status indicators cleaned up before conversation history is reset, so that a fresh session starts with a clean queue.
9. As a command user issuing `/status`, I want the status report to query `topic_queue.count()` and `topic_queue.queued_count()` accurately, so that I can see the real-time number of active turns and waiting prompts across all topics.
10. As a command user issuing `/stop` when no turn is active or queued, I want an immediate confirmation that no task is running, without modifying internal concurrency semaphores.
11. As a command user issuing `/stop` when only pending turns are queued (none actively executing yet due to cross-topic saturation), I want the pending turns to be drained and the bot to reply with the exact number of cancelled queued tasks.
12. As a command user issuing `/stop` when both an active turn is running and pending turns are queued, I want both the active turn and queued tasks to be stopped and reported in the reply.
13. As a gateway developer, I want `src/handlers/messages.py` to dispatch prompts with a single asynchronous call `await topic_queue.dispatch(prompt)` without assembling `TurnSession`, `TelegramProgressSink`, or closures, so that the router remains a thin presentation adapter.
14. As a gateway developer, I want `pause_concurrency` and `resume_concurrency` to be completely removed from the public interface of `TopicQueue`, so that no caller can accidentally forget to release permits or mismanage concurrency state.
15. As a gateway developer, I want semaphore acquisition and release to be governed strictly by an internal `async with self._concurrency_semaphore:` RAII context manager around `TurnRunner.run_turn()`, so that slot release is guaranteed on success, error, or cancellation.
16. As a gateway developer, I want `TopicQueue` to coordinate queue notifications via an abstract `QueueNotifier` protocol, so that the core queue logic does not directly depend on Telegram API classes or network calls.
17. As a gateway developer, I want the production `TelegramQueueNotifier` to leverage `presentation.safe_edit_message_text`, `presentation.deliver_text`, and `presentation.set_reaction`, so that rate limits (`RetryAfter`) and markdown errors are handled transparently.
18. As a gateway developer, I want `TopicQueue` to automatically resolve the Target Project directory path, model, and conversation ID from `db.get_topic` during turn dispatch, falling back safely to `config.PROJECT_DIR` and `config.DEFAULT_MODEL` if the topic is not pre-registered.
19. As a gateway operator shutting down the gateway process (`on_shutdown`), I want `topic_queue.cancel_all()` to cleanly reject new dispatches, cancel all active turns, drain all pending queues, clean up status indicators, and await consumer task termination with a bounded timeout, so that the gateway exits without orphaned background tasks.
20. As a test engineer, I want `tests/test_tasks.py` to verify per-topic FIFO turn execution order deterministically using an injected test runner and `asyncio.Event` barriers without arbitrary sleeps.
21. As a test engineer, I want `tests/test_tasks.py` to verify cross-topic concurrency saturation (`max_concurrent=2`) by holding 2 active turns at event barriers and asserting that a 3rd turn across topics waits for a released permit.
22. As a test engineer, I want `tests/test_tasks.py` to verify that cancelling an active turn via `cancel(thread_id)` immediately releases its concurrency permit to waiting topics.
23. As a test engineer, I want `tests/test_tasks.py` to verify that `drain(thread_id)` cleanly cancels the active turn, drains all pending items, notifies the mock `QueueNotifier` of drained items, and leaves the queue empty.
24. As a test engineer, I want `tests/test_tasks.py` to verify that an exception raised inside `TurnRunner.run_turn()` releases the concurrency semaphore and allows subsequent queued turns to execute without stalling the Topic Queue consumer task.
25. As a developer maintaining existing tests and handlers, I want `TaskRegistry` and `registry` exported as aliases to `TopicQueue` and `topic_queue` in `src/tasks.py`, so that unrefactored references continue functioning without immediate breakage.

## Implementation Decisions

### 1. Target Directory & Module Layout

```
src/
├── tasks.py             # Deep Topic Queue module: TopicQueue class, QueueNotifier protocol, TelegramQueueNotifier adapter, topic_queue singleton
├── intake.py            # Deep Intake module: produces IngestedPrompt dataclass
├── presentation.py      # Deep Presentation module: TelegramProgressSink, safe_reply, safe_edit_message_text, set_reaction
├── turn_runner.py       # Headless TurnRunner, TurnSession, TurnResult
└── handlers/
    ├── messages.py      # Thin router: _on_ingested delegates directly to topic_queue.dispatch(prompt)
    ├── commands.py      # Command handlers: /stop, /clear, /status delegate to await topic_queue.drain/count/is_active
    └── topics.py        # Forum topic events: delegates to topic_queue.cancel
```

### 2. Interfaces & Public Contracts

#### A. Public Interface of `TopicQueue` (`src/tasks.py`)

```python
class TopicQueue:
    """Per-topic FIFO queue ensuring serial turn execution and bounded global concurrency."""

    def __init__(
        self,
        max_concurrent: int = MAX_CONCURRENT_AGENTS,
        turn_runner: Optional[Any] = None,
        notifier: Optional[QueueNotifier] = None,
        sink_factory: Optional[Callable[[IngestedPrompt, TurnSession, Optional[int]], ProgressSink]] = None,
    ) -> None: ...

    async def dispatch(self, prompt: IngestedPrompt) -> int:
        """Enqueue an IngestedPrompt for execution. Returns 0-based queue position.
        
        If position > 0, announces queue position via notifier.
        Starts per-topic consumer task if not already running.
        Raises RuntimeError if TopicQueue is currently shutting down.
        """
        ...

    def cancel(self, thread_id: int) -> bool:
        """Cancel the currently executing turn task for a topic. Returns True if task was active."""
        ...

    async def drain(self, thread_id: int) -> int:
        """Cancel active turn AND drain all pending queued prompts for a topic.
        
        Cleans up status bubbles and reactions for unexecuted pending prompts via notifier.
        Returns total number of pending items drained.
        NOTE: Breaking change from legacy synchronous TaskRegistry.drain(); all callers
        must explicitly `await topic_queue.drain(thread_id)`.
        """
        ...

    def is_active(self, thread_id: int) -> bool:
        """Check if an active turn is currently executing for this topic."""
        ...

    def queue_size(self, thread_id: int) -> int:
        """Return the number of pending items waiting in this topic's queue."""
        ...

    def count(self) -> int:
        """Return the total number of active turns executing across all topics."""
        ...

    def queued_count(self) -> int:
        """Return the total number of items currently waiting across all topic queues."""
        ...

    def status(self, thread_id: int) -> TopicQueueStatus:
        """Return a structured snapshot of a topic's queue state."""
        ...

    async def join(self, thread_id: int) -> None:
        """Block until all items currently queued for thread_id have been processed."""
        ...

    async def cancel_all(self, timeout: float = 3.0) -> None:
        """Set shutdown flag, cancel all active tasks, drain all queues, and await consumer termination cleanly."""
        ...
```

#### B. Queue Notifier Protocol & Telegram Adapter

```python
from typing import Protocol, runtime_checkable

@runtime_checkable
class QueueNotifier(Protocol):
    """Adapter interface receiving queue position transitions."""

    async def notify_queued(
        self, thread_id: int, prompt: IngestedPrompt, position: int
    ) -> Optional[int]:
        """Announce that a prompt has been placed at position #N in the queue.
        
        Returns the created status_msg_id if one was created, or existing status_msg_id.
        """
        ...

    async def notify_position_changed(
        self, thread_id: int, prompt: IngestedPrompt, new_position: int, status_msg_id: Optional[int]
    ) -> None:
        """Update an existing status bubble when a preceding queued turn completes."""
        ...

    async def notify_drained(
        self, thread_id: int, prompt: IngestedPrompt, status_msg_id: Optional[int]
    ) -> None:
        """Clean up status bubbles and reactions for a prompt drained before execution."""
        ...


class TelegramQueueNotifier:
    """Production implementation of QueueNotifier backed by src/presentation.py."""

    async def notify_queued(
        self, thread_id: int, prompt: IngestedPrompt, position: int
    ) -> Optional[int]:
        # If position > 0 and prompt.status_msg_id is None, send "📥 Queued at position #N..."
        # If position == 0 and prompt.status_msg_id is None, send "⚙️ Connecting to agent..." / "🤔 Thinking..."
        # Return the created or existing status_msg_id.
        ...

    async def notify_position_changed(
        self, thread_id: int, prompt: IngestedPrompt, new_position: int, status_msg_id: Optional[int]
    ) -> None:
        # If status_msg_id is present:
        # If new_position == 0: edit to "⚙️ Connecting to agent..." / "🤔 Thinking..."
        # Else: edit to "📥 Queued at position #{new_position}. Waiting for previous task to complete..."
        ...

    async def notify_drained(
        self, thread_id: int, prompt: IngestedPrompt, status_msg_id: Optional[int]
    ) -> None:
        # Safely delete status_msg_id and clear prompt reaction via presentation helpers.
        # Wrapped defensively to ensure API errors do not halt the draining loop.
        ...
```

#### C. Structured Status Value Object

```python
@dataclass(frozen=True)
class TopicQueueStatus:
    """Snapshot of topic queue state."""
    thread_id: int
    is_active: bool
    queued_count: int
    active_prompt: Optional[str] = None
```

### 3. Architectural Invariants & Prohibitions (What NOT to do)

1. **NO Public Concurrency Leaks**: `pause_concurrency` and `resume_concurrency` MUST NOT exist on the public interface of `TopicQueue`. Semaphore acquisition and release must be encapsulated entirely inside the internal consumer loop via `async with self._concurrency_semaphore:`.
2. **NO Manual Execution Closures in Handlers**: Handlers in `src/handlers/messages.py` MUST NOT construct `TurnSession`, `TelegramProgressSink`, `TurnRunner`, or ad-hoc `async def execute():` closures. Handlers must simply call `await topic_queue.dispatch(prompt)`.
3. **NO Raw Telegram API Imports in Core Queue**: `TopicQueue` MUST NOT import `telegram.Update`, `telegram.Bot`, or `telegram.constants.ParseMode`. All presentation interactions must flow through the `QueueNotifier` protocol and `ProgressSink`.
4. **NO Zombie Status Bubbles**: When pending queued prompts are purged via `drain()`, their status bubbles and reactions MUST be cleaned up via `QueueNotifier.notify_drained` to prevent permanent phantom status messages.
5. **NO Arbitrary Sleep-Based Tests**: Unit tests in `tests/test_tasks.py` MUST NOT rely on arbitrary `asyncio.sleep` durations to test race conditions or queue ordering. Tests must use injected test runners with `asyncio.Event` barriers and `await topic_queue.join(thread_id)`.
6. **NO Unbounded Consumer Growth**: Per-topic consumer tasks must be cleanly shut down and popped from the internal registry when their topic queue is empty or drained.
7. **NO Unprotected Concurrency Limbo**: The active turn task registered in `_active_tasks[thread_id]` MUST wrap both semaphore acquisition and Turn execution (`async def _run_turn_wrapped(): async with self._concurrency_semaphore: await runner.run_turn(...)`). A prompt dequeued from `q` must immediately register its execution task in `_active_tasks[thread_id]` *before* awaiting the concurrency semaphore, guaranteeing that `cancel(thread_id)` or `drain(thread_id)` will abort tasks waiting in the acquisition queue.

### 4. Data Models & Storage Schemas

- **`IngestedPrompt`**: Consumed as input from `src/intake.py` containing `chat_id`, `thread_id`, `user_message_id`, `prompt`, `files`, `status_msg_id`, and `bot`.
- **`QueuedTurn`**: Private internal item replacing `QueueItem` containing:
  - `prompt: IngestedPrompt`
  - `enqueued_at: float`
  - `status_msg_id: Optional[int]`
- **Internal Topic Queue Buffer**: Each topic queue inspects `list(q._queue)` of the underlying `asyncio.Queue` (or wraps `collections.deque[QueuedTurn]`) to snapshot waiting items. Upon turn completion, the consumer task iterates over remaining queued turns, recalculates each turn's 1-based position, and awaits `notifier.notify_position_changed(thread_id, turn.prompt, new_pos, turn.status_msg_id)`.
- **`TopicQueueStatus`**: Immutable public status snapshot for command introspection.

### 5. Security & Validation Rules

- **Target Project Directory Isolation**: When resolving the project directory path from `db.get_topic()`, verify that the path exists and is a valid directory within the Target Project boundary. If invalid or empty, fall back strictly to `config.PROJECT_DIR` per ADR-0003 single-project containment.
- **Topic Queue Consumer Disambiguation**: In-process asyncio tasks consuming topic queues are denoted as *Topic Queue consumer tasks*, strictly distinct from the isolated *Subprocess Runner* CLI processes governed by ADR-0001 and ADR-0005.
- **Worker Exception & Cancellation Containment**: The per-topic consumer task MUST structure its turn execution with explicit cancellation and error containment:
  ```python
  try:
      await turn_task
  except asyncio.CancelledError:
      logger.info("Thread %d: turn execution cancelled", thread_id)
  except Exception as e:
      logger.exception("Thread %d: turn execution failed: %s", thread_id, e)
  finally:
      self._active_tasks.pop(thread_id, None)
      q.task_done()
  ```
  `q.task_done()` and task registry cleanup MUST reside in `finally:` to guarantee execution under both `CancelledError` and arbitrary exceptions.
- **Worker Lifecycle Synchronization**: To avoid consumer teardown races, `dispatch()` must verify not only `thread_id not in self._workers or self._workers[thread_id].done()`, but also whether the active consumer is currently shutting down. If a consumer has exited its polling loop, `dispatch()` must await consumer cleanup or re-instantiate the topic consumer task before placing items into the queue.
- **Defensive Draining Notification**: In `TopicQueue.drain()`, all invocations of `notifier.notify_drained` must be wrapped in `try ... except Exception:` (or `contextlib.suppress(Exception)`). A network failure or Telegram API error during status bubble deletion for one item must never prevent draining subsequent queued items or returning the drained count.
- **Shutdown Rejection**: `dispatch()` must check `self._is_shutting_down` and immediately raise `RuntimeError("Cannot dispatch turn: TopicQueue is shutting down.")` if gateway teardown has commenced.

## Testing Decisions

### 1. The Seam

All tests must interact strictly with the public interface of `TopicQueue`:
- `dispatch(prompt: IngestedPrompt) -> int`
- `cancel(thread_id: int) -> bool`
- `drain(thread_id: int) -> int`
- `status(thread_id: int) -> TopicQueueStatus`
- `count() -> int`
- `queued_count() -> int`
- `join(thread_id: int) -> None`
- `cancel_all() -> None`

### 2. Modules Under Test

- Primary: `src/tasks.py` (`TopicQueue`, `QueueNotifier`, `TelegramQueueNotifier`)
- Collaborators: `tests/test_tasks.py`, `src/handlers/messages.py`, `src/handlers/commands.py`

### 3. Behavioral Invariants to Verify

1. **Per-Topic FIFO Ordering**: Prompts dispatched to the same `thread_id` must execute in strict sequential order.
2. **Cross-Topic Concurrency Bound**: When `max_concurrent=2`, running turns across 3 different topics must ensure at most 2 turns execute concurrently, with the 3rd turn waiting until one of the active turns releases its permit.
3. **Deterministic RAII Permit Release**: When an active turn finishes, throws an exception, or is cancelled, its concurrency permit must be released immediately to allow waiting topics to proceed.
4. **Queue Position Notification**: When a prompt is dispatched while another turn is active, `QueueNotifier.notify_queued` must be called with `position = 1`.
5. **Position Decrement Notification**: When the active turn completes, the waiting prompt's `QueueNotifier.notify_position_changed` must be invoked with `new_position = 0` and the stored `status_msg_id`.
6. **Cooperative Draining**: Calling `await drain(thread_id)` while turns are queued must cancel the active turn, purge all pending items, call `QueueNotifier.notify_drained` for every purged item, and return the drained count.
7. **Clean Teardown (`cancel_all`)**: `cancel_all()` must set `_is_shutting_down`, cancel all active turns, and drain all topic queues without leaving orphan consumer tasks.
8. **Backward Compatibility**: `TaskRegistry` and `registry` aliases must provide equivalent behavior for existing callers.

### 4. Prior Art & Test Notifier Pattern

Tests in `tests/test_tasks.py` should inject a `TestQueueNotifier` and `sink_factory` exposing `asyncio.Event` synchronization points:
```python
class TestQueueNotifier:
    def __init__(self):
        self.queued_events = []
        self.drained_events = []
    async def notify_queued(self, thread_id, prompt, pos):
        ev = asyncio.Event(); self.queued_events.append((pos, ev)); ev.set()
        return 1000 + pos
    async def notify_position_changed(self, thread_id, prompt, new_pos, status_msg_id): ...
    async def notify_drained(self, thread_id, prompt, status_msg_id):
        ev = asyncio.Event(); self.drained_events.append(ev); ev.set()
```

## Out of Scope

- Modifying `TurnRunner` execution engine or `ProgressStream` JSON parsing (governed by ADR-0005).
- Modifying `MessageIntake` album debouncing or file upload validation (governed by ADR-0006).
- Altering the SQLite schema in `src/db.py`.
- Persistent, disk-backed queue storage across Gateway process restarts (in-process `asyncio.Queue` is preserved per ADR-0004).

## Further Notes

- **Migration Strategy**:
  - Handlers in `src/handlers/commands.py` (`stop_handler` and `clear_handler`) MUST be updated to `await task_registry.drain(thread_id)` (or `await topic_queue.drain(thread_id)`).
  - Handlers in `src/handlers/messages.py` must adopt `await topic_queue.dispatch(prompt)` inside `_on_ingested`.
  - All test call sites in `tests/test_tasks.py` must update from synchronous `registry.drain(...)` to `await registry.drain(...)`.
