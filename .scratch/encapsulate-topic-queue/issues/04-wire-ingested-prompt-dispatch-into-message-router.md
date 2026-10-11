# 04: Wire Ingested Prompt Dispatch into Message Router

## Primary Sources & Contract References
- **Master Specification**: [.scratch/encapsulate-topic-queue/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/encapsulate-topic-queue/spec.md)
- **ADRs**:
  - [ADR-0008: Encapsulate Concurrency Control and Dispatch Lifecycle into Topic Queue](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0008-encapsulate-concurrency-control-in-topic-queue.md)
  - [ADR-0007: Consolidate Outbound Delivery & Live Status into a Presentation Module](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0007-consolidate-outbound-delivery-and-live-status-into-presentation-module.md)
  - [ADR-0006: Collapse Multi-Part Media & Voice Ingestion into an Intake Module](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0006-collapse-multipart-media-and-voice-into-intake-module.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (Topic Queue, Ingested Prompt, Intake, Presentation, Gateway)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `src/handlers/messages.py` (`_on_ingested` callback simplification, removal of manual `_process_agent_prompt`, `TurnSession`, `TelegramProgressSink`, and execution closures)
  - `tests/test_messages.py` (Unit tests verifying router delegation to `topic_queue.dispatch`)
- **Prohibitions (What NOT to do)**:
  - Do NOT construct `TurnSession`, `TelegramProgressSink`, or `TurnRunner` inside `src/handlers/messages.py`. Turn orchestration belongs exclusively inside `TopicQueue`.
  - Do NOT manually inspect `task_registry.queue_size()` or send initial queue status messages in `_on_ingested`; `topic_queue.dispatch()` manages initial status bubbles via `QueueNotifier`.
  - Do NOT break `MessageIntake` integration: `intake = MessageIntake(uploads_dir=..., on_ingested=_on_ingested)` must receive the simplified `_on_ingested` callback.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 1: Fast / Standard` (`flash` class)
- **Recommended Model**: `Gemini 3.8 Flash (High)`
- **Model Rationale & Fallback**: Bounded router refactor removing boilerplate closures and updating existing unit test mocks.

## What to build
Streamline `src/handlers/messages.py` by delegating turn execution directly to `topic_queue.dispatch(prompt)`:
1. In `src/handlers/messages.py`, delete the redundant `_process_agent_prompt` function.
2. In `_on_ingested(prompt: IngestedPrompt)`:
   - Remove manual `db.get_topic` lookups, queue size checks, and status message sending.
   - Remove the nested `async def execute():` closure and `QueueItem` instantiation.
   - Replace with a clean, single-line delegation:
     ```python
     async def _on_ingested(prompt: IngestedPrompt) -> None:
         await topic_queue.dispatch(prompt)
     ```
3. Remove unused imports in `src/handlers/messages.py` (`QueueItem`, `TurnResult`, `TurnRunner`, `TurnSession`, `TelegramProgressSink`).
4. Update `tests/test_messages.py` to patch `topic_queue.dispatch` (or `task_registry.dispatch`) instead of `task_registry.enqueue`, ensuring all router tests pass with zero warnings.

**Blocked by:** 02: Deep TopicQueue Engine with RAII Concurrency & FIFO Consumer

**Status:** resolved

## Acceptance Criteria
- [x] `_on_ingested` in `src/handlers/messages.py` delegates directly to `await topic_queue.dispatch(prompt)`.
- [x] `_process_agent_prompt` and redundant closure wrappers are completely deleted from `src/handlers/messages.py`.
- [x] Unused imports (`TurnRunner`, `TurnSession`, `TelegramProgressSink`, `QueueItem`) are removed from `src/handlers/messages.py`.
- [x] `tests/test_messages.py` tests pass cleanly with updated dispatch assertions.
- [x] All tests and linters pass.
