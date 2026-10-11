# 04: Graceful Shutdown Lifecycle and Teardown Flushing

## Primary Sources & Contract References
- **Master Specification**: [.scratch/collapse-intake-module/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/collapse-intake-module/spec.md)
- **Governing ADRs**:
  - [ADR-0006: Collapse Multi-Part Media & Voice Ingestion into an Intake Module](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0006-collapse-multipart-media-and-voice-into-intake-module.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md)

## Target Layout & Architectural Constraints
- **Target Files / Directory**: `src/intake.py`, `tests/test_intake.py`
- **Prohibitions (What NOT to do)**:
  - DO NOT block shutdown indefinitely without a bounded grace timeout.
  - DO NOT leave partial or corrupt downloaded files on disk when a task is cancelled during shutdown.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 2: Deep Reasoning` (`pro` class)
- **Recommended Model**: `Gemini 3.8 Pro`
- **Model Rationale & Fallback**: Complex async cancellation semantics, structured teardown timeouts, exception shielding, and filesystem cleanup guarantees.

## What to build
Implement `MessageIntake.shutdown(timeout: float = 2.0)` to safely flush or cancel active ingestion during Gateway termination:
1. Graceful Flush Cycle:
   - Inspect active media group buffers in `AlbumDebouncer`.
   - Wrap in-flight debouncing and download completion in an `asyncio.wait_for(..., timeout=timeout)` block.
   - For complete buffers where downloads finish within the grace period, synthesize prompt and dispatch `IngestedPrompt` to `on_ingested`.
2. Hard Timeout & Task Cancellation:
   - If the timeout expires before downloads finish, cancel all active debounce timer tasks and download tasks immediately.
   - Gather cancelled tasks with `return_exceptions=True` to prevent unhandled `CancelledError` logs.
3. Partial File Scratch Cleanup:
   - Iterate over in-flight buffers that failed to flush and unlink any partially downloaded files from `uploads_dir`.
   - Clear internal buffer and task dictionaries.
4. Deterministic Unit Tests in `tests/test_intake.py`:
   - Test shutdown flushes complete debounced albums within the grace period.
   - Test shutdown cancels tasks and unlinks partial files when downloads exceed grace period.
   - Verify `shutdown()` returns cleanly without hanging.

**Blocked by:** `03: Multi-Part Media Group (Album) Debouncer and Download Synchronization`

**Status:** closed

## Acceptance Criteria
- [x] `intake.shutdown(timeout=2.0)` awaits in-flight downloads and flushes complete debounced albums to `on_ingested`.
- [x] Active background tasks are cancelled cleanly if the grace timeout expires.
- [x] Partial or in-flight files from cancelled buffers are unlinked from `uploads_dir`.
- [x] Buffer and task tracking structures are empty after shutdown completes.
- [x] Shutdown test cases in `tests/test_intake.py` execute deterministically without flakes.
