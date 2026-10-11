# 01: Core Queue Protocols, Notifier Adapter & Status Models

## Primary Sources & Contract References
- **Master Specification**: [.scratch/encapsulate-topic-queue/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/encapsulate-topic-queue/spec.md)
- **ADRs**:
  - [ADR-0008: Encapsulate Concurrency Control and Dispatch Lifecycle into Topic Queue](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0008-encapsulate-concurrency-control-in-topic-queue.md)
  - [ADR-0007: Consolidate Outbound Delivery & Live Status into a Presentation Module](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0007-consolidate-outbound-delivery-and-live-status-into-presentation-module.md)
  - [ADR-0006: Collapse Multi-Part Media & Voice Ingestion into an Intake Module](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0006-collapse-multipart-media-and-voice-into-intake-module.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (Topic Queue, Queue Notifier, Ingested Prompt, Turn, Progress Sink, Presentation)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `src/tasks.py` (Protocol definitions, dataclasses, and `TelegramQueueNotifier` adapter)
  - `tests/test_tasks.py` (Unit tests for `QueueNotifier` contracts and `TestQueueNotifier` test fixture)
- **Prohibitions (What NOT to do)**:
  - Do NOT import raw `telegram.Update`, `telegram.Bot`, or `telegram.constants.ParseMode` inside the core queue classes in `src/tasks.py`. Telegram interactions must flow through `presentation` primitives (`safe_edit_message_text`, `deliver_text`, `set_reaction`).
  - Do NOT drop `status_msg_id` when propagating position changes or drain notifications.
  - Do NOT break existing tests in `tests/test_tasks.py`.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 1: Fast / Standard` (`flash` class)
- **Recommended Model**: `Gemini 3.8 Flash (High)`
- **Model Rationale & Fallback**: Bounded protocol definition, data modeling, and adapter implementation with high test locality.

## What to build
Build the core notification interfaces and status data models required to decouple `TopicQueue` from Telegram presentation details:
1. Define the `QueueNotifier` protocol with methods:
   - `notify_queued(thread_id: int, prompt: IngestedPrompt, position: int) -> Optional[int]`
   - `notify_position_changed(thread_id: int, prompt: IngestedPrompt, new_position: int, status_msg_id: Optional[int]) -> None`
   - `notify_drained(thread_id: int, prompt: IngestedPrompt, status_msg_id: Optional[int]) -> None`
2. Implement `TelegramQueueNotifier` using `src/presentation.py`:
   - `notify_queued`: sends initial status message if `prompt.status_msg_id` is None (`"📥 Queued at position #N..."` if `pos > 0`; `"⚙️ Connecting to agent..."` or `"🤔 Thinking..."` if `pos == 0`). Returns message ID.
   - `notify_position_changed`: edits status bubble via `safe_edit_message_text` to `"⚙️ Connecting to agent..."` / `"🤔 Thinking..."` when `new_position == 0`, or updates queue position number when `new_position > 0`.
   - `notify_drained`: safely deletes status bubble and clears prompt reaction with defensive error suppression (`contextlib.suppress(Exception)`).
3. Define immutable `TopicQueueStatus` value object and private `QueuedTurn` dataclass holding `(prompt, enqueued_at, status_msg_id)`.
4. Provide a `TestQueueNotifier` fixture in `tests/test_tasks.py` recording position transitions and event signals for deterministic testing.

**Blocked by:** None (can start immediately — Frontier)

**Status:** resolved

## Acceptance Criteria
- [x] `QueueNotifier` protocol is defined in `src/tasks.py` and decorated with `@runtime_checkable`.
- [x] `TelegramQueueNotifier` correctly implements `QueueNotifier` using `presentation.safe_edit_message_text`, `presentation.deliver_text`, and `presentation.set_reaction`.
- [x] `notify_drained` catches and suppresses exceptions so network errors never bubble up to callers.
- [x] `TopicQueueStatus` dataclass is defined with `thread_id: int`, `is_active: bool`, `queued_count: int`, and `active_prompt: Optional[str] = None`.
- [x] `QueuedTurn` internal record accurately retains `prompt: IngestedPrompt`, `enqueued_at: float`, and `status_msg_id: Optional[int]`.
- [x] `TestQueueNotifier` test mock is available in `tests/test_tasks.py` and verified with unit tests.
- [x] All tests in `tests/test_tasks.py` pass and `.venv/bin/ruff check .` succeeds.
