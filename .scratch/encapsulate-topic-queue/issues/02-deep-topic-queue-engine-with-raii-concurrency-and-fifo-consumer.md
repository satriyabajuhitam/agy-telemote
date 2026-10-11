# 02: Deep TopicQueue Engine with RAII Concurrency & FIFO Consumer

## Primary Sources & Contract References
- **Master Specification**: [.scratch/encapsulate-topic-queue/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/encapsulate-topic-queue/spec.md)
- **ADRs**:
  - [ADR-0008: Encapsulate Concurrency Control and Dispatch Lifecycle into Topic Queue](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0008-encapsulate-concurrency-control-in-topic-queue.md)
  - [ADR-0005: Collapse Subprocess Runner and Progress Stream Orchestration](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0005-collapse-subprocess-runner-and-progress-stream-orchestration.md)
  - [ADR-0003: Lock Gateway to Single-Project Mode](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0003-lock-gateway-to-single-project-mode.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (Topic Queue, Queue Notifier, Ingested Prompt, Turn, Session, Target Project, Subprocess Runner)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `src/tasks.py` (Canonical `TopicQueue` implementation, `sink_factory` dependency injection, RAII concurrency semaphore, position decrement loop, `join` method, and `TaskRegistry` / `registry` aliases)
  - `tests/test_tasks.py` (Deterministic event-barrier tests verifying FIFO ordering, saturation bounds, and RAII permit release)
- **Prohibitions (What NOT to do)**:
  - Do NOT expose `pause_concurrency` or `resume_concurrency` on the public interface of `TopicQueue`.
  - Do NOT allow concurrency limbo: `_active_tasks[thread_id]` must register the turn task *before* awaiting the concurrency semaphore permit.
  - Do NOT use arbitrary `asyncio.sleep` calls in new tests; use `asyncio.Event` synchronization barriers and `await topic_queue.join(thread_id)`.
  - Do NOT break backwards compatibility for existing callers importing `TaskRegistry` or `registry`.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 2: Deep Reasoning` (`pro` class)
- **Recommended Model**: `Gemini 3.8 Pro`
- **Model Rationale & Fallback**: Complex async concurrency coordination, strict RAII semaphore invariant enforcement, and zero-sleep deterministic test harness design. If Pro quota is limited, execute with Gemini Flash under micro-sliced TDD batches.

## What to build
Implement the deep `TopicQueue` core engine encapsulating concurrency bounds and per-topic sequential execution:
1. Initialize `TopicQueue` with `max_concurrent: int = MAX_CONCURRENT_AGENTS`, `turn_runner: Optional[Any] = None`, `notifier: Optional[QueueNotifier] = None`, and `sink_factory: Optional[Callable[[IngestedPrompt, TurnSession, Optional[int]], ProgressSink]] = None`.
2. Encapsulate cross-topic concurrency strictly via `async with self._concurrency_semaphore:` wrapping `TurnRunner.run_turn()`.
3. Implement `dispatch(prompt: IngestedPrompt) -> int`:
   - Enqueue prompt into topic's queue buffer.
   - If position > 0, announce queue position via `notifier.notify_queued(thread_id, prompt, position)`.
   - Ensure a Topic Queue consumer task is active for the topic; if existing consumer task is done or terminating, instantiate a fresh consumer task.
   - Return 0-based queue position.
4. Implement per-topic consumer loop `_consumer(thread_id: int)`:
   - Dequeue `QueuedTurn`.
   - Create wrapped execution task that acquires `self._concurrency_semaphore`, resolves session from `db.get_topic()`, instantiates `ProgressSink` via `sink_factory` (defaulting to production `TelegramProgressSink`), and runs `TurnRunner().run_turn(...)`.
   - Register the wrapped execution task in `_active_tasks[thread_id]` **immediately** before awaiting semaphore acquisition to prevent limbo races during `/stop`.
   - Wrap execution in `try ... except asyncio.CancelledError: ... except Exception: ... finally:` guaranteeing `self._active_tasks.pop(thread_id, None)` and `q.task_done()`.
   - Upon turn completion, iterate remaining items in queue to recalculate 1-based position and await `notifier.notify_position_changed(thread_id, item.prompt, new_pos, item.status_msg_id)`.
5. Implement `join(thread_id: int) -> None` awaiting completion of all queued items.
6. Export `TaskRegistry = TopicQueue` and `registry = topic_queue` aliases in `src/tasks.py`.
7. Write deterministic tests in `tests/test_tasks.py` with `TestQueueNotifier` and `asyncio.Event` barriers verifying FIFO ordering, max 2 concurrent turns, and immediate permit release.

**Blocked by:** 01: Core Queue Protocols, Notifier Adapter & Status Models

**Status:** resolved

## Acceptance Criteria
- [x] `TopicQueue` encapsulates `asyncio.Semaphore(max_concurrent)` via internal `async with` context manager.
- [x] `pause_concurrency` and `resume_concurrency` are completely removed from `TopicQueue` public interface.
- [x] `dispatch(prompt: IngestedPrompt)` accepts immutable prompts, resolves topic session, and returns queue position.
- [x] Injected `sink_factory` allows 100% headless testing without real Telegram imports.
- [x] Active turn task is registered in `_active_tasks[thread_id]` before semaphore acquisition.
- [x] Position decrement notifications fire upon preceding turn completion, updating `new_position == 0` appropriately.
- [x] `join(thread_id)` cleanly awaits topic queue completion.
- [x] Aliases `TaskRegistry = TopicQueue` and `registry = topic_queue` preserve backwards compatibility for existing imports.
- [x] Deterministic tests in `tests/test_tasks.py` verify FIFO order, 2-turn concurrency saturation, and permit release without arbitrary sleeps.
- [x] All tests pass and linters succeed.
