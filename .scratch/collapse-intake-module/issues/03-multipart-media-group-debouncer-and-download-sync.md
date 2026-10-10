# 03: Multi-Part Media Group (Album) Debouncer and Download Synchronization

## Primary Sources & Contract References
- **Master Specification**: [.scratch/collapse-intake-module/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/collapse-intake-module/spec.md)
- **Governing ADRs**:
  - [ADR-0006: Collapse Multi-Part Media & Voice Ingestion into an Intake Module](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0006-collapse-multipart-media-and-voice-into-intake-module.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md)

## Target Layout & Architectural Constraints
- **Target Files / Directory**: `src/intake.py`, `tests/test_intake.py`
- **Prohibitions (What NOT to do)**:
  - DO NOT use fixed-window polling loops with `await asyncio.sleep(0.6)`. Use a trailing-edge debounce timer reset combined with task completion tracking.
  - DO NOT yield control (via `await`) prior to registering new album buffers in the tracking dictionary (prevents tick race splitting).
  - DO NOT exceed the maximum album size boundary (cap at 10 items per `media_group_id`).

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 2: Deep Reasoning` (`pro` class)
- **Recommended Model**: `Gemini 3.8 Pro`
- **Model Rationale & Fallback**: Complex async concurrency coordination, trailing-edge debounce scheduling, active task tracking, and strict race prevention.

## What to build
Implement the encapsulated `AlbumDebouncer` inside `src/intake.py`:
1. Synchronous Buffer Registration:
   - When the first item of a `media_group_id` arrives, initialize `_MediaGroupBuffer` and store it in `self._buffers[key]` synchronously before any `await` expressions.
2. Trailing-Edge Debouncing:
   - Cancel any existing timer task for the album and schedule a new debounce timer task (`debounce_window: float = 0.6s`).
   - Allow parameterizing `sleep_fn` and `clock_fn` for fast deterministic testing.
3. Concurrent Download Task Tracking:
   - Kick off file download coroutines asynchronously and register their `asyncio.Task` handles in `buf.download_tasks`.
   - Debounce flusher waits for the timer AND awaits all registered `download_tasks` using `asyncio.gather(..., return_exceptions=True)`.
4. Robustness & Bounded Timeouts:
   - Enforce a bounded timeout (30s) on file downloads.
   - Partial album resilience: if an individual file download fails with a network error or timeout, proceed with the successful downloads and append `\n\n[Catatan: Gagal mengunduh {failed_count} lampiran]` to the prompt.
5. Captions & Extreme Boundaries:
   - Deduplicate repeated captions and combine unique captions into a unified instruction block.
   - Enforce a 10-item cap per media group.
6. Unified Prompt Synthesis:
   - Format: `Pengguna mengunggah {len(files)} file ke workspace:\n{file_list_str}\n\nPesan/Instruksi Pengguna: {combined_caption}`.
   - Dispatch synthesized `IngestedPrompt` to `on_ingested`.
7. Headless Unit Tests in `tests/test_intake.py`:
   - Verify debouncing multiple photos/documents with identical `media_group_id` into a single `IngestedPrompt`.
   - Verify all concurrent downloads finish before prompt synthesis even if download speeds vary.
   - Verify partial album resilience when one download fails.
   - Verify 10-item boundary cap.

**Blocked by:** `01: Core UploadStorage and Single-Item Message Intake`

**Status:** resolved

## Acceptance Criteria
- [x] Buffer registration is synchronous upon the first item arrival, preventing race conditions across concurrent updates in the same tick.
- [x] Multiple items in a media group debounce into exactly one `IngestedPrompt`.
- [x] Flusher waits until all in-flight download tasks for the album complete before synthesizing the prompt.
- [x] Network failure or timeout on a single download does not drop the entire album; successfully downloaded files are forwarded with an error annotation.
- [x] Duplicate captions are pruned and unique captions merged cleanly.
- [x] Albums exceeding 10 items enforce the maximum cap safely.
- [x] All album debouncer unit tests pass cleanly in `tests/test_intake.py`.
