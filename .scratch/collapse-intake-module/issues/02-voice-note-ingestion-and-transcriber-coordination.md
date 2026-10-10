# 02: Voice Note Ingestion and Voice Transcriber Coordination

## Primary Sources & Contract References
- **Master Specification**: [.scratch/collapse-intake-module/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/collapse-intake-module/spec.md)
- **Governing ADRs**:
  - [ADR-0006: Collapse Multi-Part Media & Voice Ingestion into an Intake Module](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0006-collapse-multipart-media-and-voice-into-intake-module.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md)

## Target Layout & Architectural Constraints
- **Target Files / Directory**: `src/intake.py`, `tests/test_intake.py`
- **Prohibitions (What NOT to do)**:
  - DO NOT import `faster_whisper` directly in `src/intake.py`. Use the pluggable `transcriber` seam (defaulting to `stt.transcribe_audio`).
  - DO NOT leave temporary `.oga` files on disk; ensure cleanup in a `try...finally` block under all exit paths.
  - DO NOT delete the permanent voice transcription preview message during Turn progress updates.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 1: Fast / Standard` (`flash` class)
- **Recommended Model**: `Gemini 3.8 Flash (High)`
- **Model Rationale & Fallback**: Focused async audio lifecycle, pluggable transcriber injection, and deterministic file cleanup verification.

## What to build
Implement voice note processing within `MessageIntake.handle_message`:
1. Verify `config.ENABLE_VOICE`:
   - If disabled (`False`), reply to the user with `"⚠️ Fitur Voice Note dinonaktifkan untuk agent ini (ENABLE_VOICE=false). Silakan kirim pesan teks."` and exit cleanly without downloading audio.
2. Voice Audio Lifecycle:
   - Send initial listening status bubble: `"🎧 _Mendengarkan rekaman suaramu sebentar..._"`.
   - Download `.oga` audio file to `uploads/voice_<file_id>.oga`.
   - Transcribe audio asynchronously via the pluggable `transcriber` callable.
   - Update the status bubble to a permanent quotation: `🗣️ "{transcribed_text}"`.
   - Safe presentation decoupling: wrap Telegram status editing in best-effort helper calls so headless tests without mock reply trees execute cleanly.
   - Guarantees immediate deletion of the temporary `.oga` audio file in a `try...finally` block.
3. Prompt Dispatch:
   - Yield an `IngestedPrompt` with `prompt=transcribed_text` and `files=()` dispatched to `on_ingested`.
4. Headless Tests:
   - Test voice note intake with a mock transcriber returning synthesized text.
   - Test guaranteed unlinking of `.oga` files on transcription success.
   - Test guaranteed unlinking of `.oga` files on transcription failure.
   - Test `ENABLE_VOICE=false` returns warning without invoking the transcriber.

**Blocked by:** `01: Core UploadStorage and Single-Item Message Intake`

**Status:** resolved

## Acceptance Criteria
- [x] Disabled voice notes (`ENABLE_VOICE=false`) return an informational notice without downloading audio.
- [x] Voice notes download to `uploads/voice_<file_id>.oga` and transcribe via the injected `transcriber` seam.
- [x] Temporary `.oga` audio file is deleted from disk in `finally`, whether transcription succeeds or raises an exception.
- [x] Status message updates to permanent transcription quote (`🗣️ "..."`) without throwing if message editing methods are absent or unmocked.
- [x] Ingested prompt is dispatched to `on_ingested` with the transcribed text.
- [x] All voice intake test cases pass in `tests/test_intake.py`.
