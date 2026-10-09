# 07: Voice Transcriber Memory Reclamation & Canonical Glossary Alignment

## Primary Sources & Contract References
- **Master Specification**: [.scratch/multi-agent-gateway/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/multi-agent-gateway/spec.md)
- **Governing ADRs**:
  - [ADR-0004: Multi-Agent Isolation Architecture](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0004-multi-agent-colocated-state-and-passive-soul-awareness.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md)
- **Originating Code Review**: [Issue 03 Acceptance Review & Glossary Audit](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/multi-agent-gateway/issues/03-deterministic-voice-transcriber-watchdog.md)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `src/stt.py` (`_unload_model()`)
  - `tests/test_stt.py`
  - `environments/example.env`
  - `README.md`
- **Prohibitions (What NOT to do)**:
  - Do NOT use forbidden terms ("STT model", "audio parser"); strictly adhere to **Voice Transcriber** across code comments, docs, and environment templates.
  - Do NOT use arbitrary sleeps (`asyncio.sleep()`) in automated tests to verify model memory unloading.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 1: Fast / Standard` (`flash` class)
- **Recommended Model**: `Gemini Flash` (active generation: e.g. `Gemini 3.8 Flash (High)`)
- **Model Rationale & Fallback**: Localized additions to garbage collection triggers and string replacements across documentation/env templates.

## What to build
Ensure complete memory reclamation for the Voice Transcriber model and eliminate forbidden domain terminology:
1. In `src/stt.py:_unload_model()`:
   - Explicitly invoke `gc.collect()` following `del _model_instance` and setting `_model_instance = None` to guarantee prompt CTranslate2/faster-whisper memory freeing.
2. In `tests/test_stt.py`:
   - Add test assertion verifying `gc.collect()` is executed when the idle timeout triggers.
3. Clean up forbidden terminology:
   - In `environments/example.env`: replace `# Whisper STT model settings (only loaded when ENABLE_VOICE=true)` with `# Voice Transcriber Whisper settings (only loaded when ENABLE_VOICE=true)`.
   - In `README.md`: replace `| WHISPER_MODEL | base | STT model size... |` with `| WHISPER_MODEL | base | Voice Transcriber model size... |`.

**Blocked by:** None (can start immediately — Frontier)

**Status:** resolved

## Acceptance Criteria
- [x] `src/stt.py:_unload_model()` executes `gc.collect()` upon model unloading.
- [x] Unit tests in `tests/test_stt.py` verify that `gc.collect()` is called during watchdog unload.
- [x] `environments/example.env` and `README.md` contain zero occurrences of the forbidden term "STT model".
- [x] All automated tests in `tests/test_stt.py` pass cleanly.
