# 05: Wire MessageIntake into Message Router and Gateway Lifecycle

## Primary Sources & Contract References
- **Master Specification**: [.scratch/collapse-intake-module/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/collapse-intake-module/spec.md)
- **Governing ADRs**:
  - [ADR-0003: Lock Gateway to Single-Project Mode](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0003-lock-gateway-to-single-project-mode.md)
  - [ADR-0004: Multi-Agent Isolation Architecture (Colocated State)](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0004-multi-agent-colocated-state-and-passive-soul-awareness.md)
  - [ADR-0006: Collapse Multi-Part Media & Voice Ingestion into an Intake Module](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0006-collapse-multipart-media-and-voice-into-intake-module.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md)

## Target Layout & Architectural Constraints
- **Target Files / Directory**: `src/handlers/messages.py`, `src/bot.py`, `tests/test_messages.py`
- **Prohibitions (What NOT to do)**:
  - DO NOT keep `_media_group_buffers` or `_media_group_tasks` in `src/handlers/messages.py`. Delete them completely.
  - DO NOT break Telegram forum topic auto-registration, user authentication, or ⚡ reaction triggers in the router.
  - DO NOT leak Subprocess Runner execution or database logic into `src/intake.py`.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 2: Deep Reasoning` (`pro` class)
- **Recommended Model**: `Gemini 3.8 Pro`
- **Model Rationale & Fallback**: Large-scale router refactoring (cutting 250+ lines), wiring dispatch callbacks, updating lifecycle hooks, and ensuring zero regressions across all integration tests.

## What to build
Wire the completed `MessageIntake` module into the message router and daemon shutdown lifecycle:
1. Refactor `src/handlers/messages.py`:
   - Delete legacy global dictionaries (`_media_group_buffers`, `_media_group_tasks`), `cancel_media_groups()`, and `_flush_media_group()`.
   - Remove inline document/photo download and path traversal checks.
   - Remove inline voice downloading, transcription, and unlinking code.
   - Initialize `MessageIntake` (or provide a module-level getter/singleton).
   - In `message_router`:
     - Keep user authentication (`check_auth`), forum topic event filtering, ⚡ instant reaction trigger, and topic auto-registration in DB.
     - Delegate message ingestion to `await intake.handle_message(update.message, context.bot)`.
     - Wire `on_ingested(prompt: IngestedPrompt)` callback:
       - Checks queue position and sends initial status bubble if not already present.
       - Builds `QueueItem(prompt=prompt.prompt, execute_fn=...)`.
       - Enqueues into `task_registry.enqueue(thread_id, item)`.
2. Update `src/bot.py`:
   - In `on_shutdown()`, replace `messages.cancel_media_groups()` with `await intake.shutdown(timeout=2.0)`.
3. Streamline `tests/test_messages.py`:
   - Update tests to reflect the slimmed router architecture.
   - Verify that all router integration tests (text messages, photo/doc uploads, media groups, voice notes, reactions) pass without regressions.
4. Run full test suite and linter:
   - Ensure `.venv/bin/pytest` passes 100% of tests.
   - Ensure `.venv/bin/ruff check .` passes with zero errors.

**Blocked by:** `02: Voice Note Ingestion and Voice Transcriber Coordination`, `04: Graceful Shutdown Lifecycle and Teardown Flushing`

**Status:** resolved

## Acceptance Criteria
- [x] `src/handlers/messages.py` is under 150 lines with zero global media group dictionaries or sleep loops.
- [x] Incoming messages route through `intake.handle_message` and dispatch to `task_registry` via `on_ingested`.
- [x] Bot shutdown (`src/bot.py`) calls `await intake.shutdown(timeout=2.0)`.
- [x] All integration tests in `tests/test_messages.py` pass cleanly.
- [x] All unit tests in `tests/test_intake.py` pass cleanly.
- [x] `.venv/bin/pytest` and `.venv/bin/ruff check .` pass with zero errors across the entire codebase.
