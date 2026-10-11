# 05: Asynchronous Drain & Concurrency Cleanup across Commands and Gateway

## Primary Sources & Contract References
- **Master Specification**: [.scratch/encapsulate-topic-queue/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/encapsulate-topic-queue/spec.md)
- **ADRs**:
  - [ADR-0008: Encapsulate Concurrency Control and Dispatch Lifecycle into Topic Queue](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0008-encapsulate-concurrency-control-in-topic-queue.md)
  - [ADR-0007: Consolidate Outbound Delivery & Live Status into a Presentation Module](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0007-consolidate-outbound-delivery-and-live-status-into-presentation-module.md)
  - [ADR-0001: Standalone CLI Streaming Decoupling](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0001-standalone-cli-streaming-decoupling.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (Topic Queue, Gateway, Session, Topic)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `src/handlers/commands.py` (`stop_handler`, `clear_handler`, `status_handler`)
  - `src/bot.py` (`on_shutdown`)
  - `tests/test_commands.py` (Command verification with async drain)
  - `tests/test_bot.py` (Shutdown verification)
- **Prohibitions (What NOT to do)**:
  - Do NOT call `task_registry.pause_concurrency()` or `resume_concurrency()` anywhere in `src/handlers/commands.py`. Concurrency permits are governed strictly inside `TopicQueue`.
  - Do NOT call `task_registry.drain()` without `await`; it is an asynchronous coroutine (`await task_registry.drain(thread_id)`).
  - Do NOT leave unawaited coroutines or unhandled exceptions during gateway shutdown.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 1: Fast / Standard` (`flash` class)
- **Recommended Model**: `Gemini 3.8 Flash (High)`
- **Model Rationale & Fallback**: Mechanical migration of command call sites to `await topic_queue.drain(thread_id)` and end-to-end regression testing across the entire test suite.

## What to build
Migrate command handlers and the Gateway shutdown lifecycle to the asynchronous `TopicQueue` interface:
1. In `src/handlers/commands.py`:
   - In `stop_handler`:
     - Delete `task_registry.pause_concurrency(thread_id)`.
     - Query `was_active = task_registry.is_active(thread_id)`.
     - Await drain: `drained = await task_registry.drain(thread_id)`.
     - Preserve user-facing replies for: active + drained tasks, drained tasks only, active task only, or no active task.
   - In `clear_handler`:
     - Await drain: `await task_registry.drain(thread_id)`.
     - Delete `task_registry.pause_concurrency(thread_id)`.
   - In `status_handler`:
     - Accurately query `active_tasks = task_registry.count()` and `queued_tasks = task_registry.queued_count()`.
2. In `src/bot.py`:
   - In `on_shutdown()`: update task cleanup to `await task_registry.cancel_all()`.
3. In `tests/test_commands.py`:
   - Update mocks and assertions for `stop_handler`, `clear_handler`, and `status_handler` to expect `await task_registry.drain(...)`.
4. In `tests/test_bot.py`:
   - Update shutdown test assertions to expect `await task_registry.cancel_all()`.
5. Run the full pytest suite (`.venv/bin/pytest`) and linter (`.venv/bin/ruff check .`) to verify that all 307+ tests pass with zero warnings.

**Blocked by:** 03: Cooperative Draining, Ephemeral Bubble Cleanup & Teardown, 04: Wire Ingested Prompt Dispatch into Message Router

**Status:** resolved

## Acceptance Criteria
- [x] All calls to `pause_concurrency` are completely removed from `src/handlers/commands.py`.
- [x] `stop_handler` in `commands.py` uses `await task_registry.drain(thread_id)`.
- [x] `clear_handler` in `commands.py` uses `await task_registry.drain(thread_id)`.
- [x] `status_handler` in `commands.py` accurately displays `count()` and `queued_count()`.
- [x] `src/bot.py` invokes `await task_registry.cancel_all()` during `on_shutdown()`.
- [x] `tests/test_commands.py` and `tests/test_bot.py` pass cleanly.
- [x] Full test suite (`.venv/bin/pytest`) passes 100% green with zero regressions.
- [x] `.venv/bin/ruff check .` passes with zero lint issues.
