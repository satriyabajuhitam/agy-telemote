# 03: Deterministic Voice Transcriber Watchdog & Audio Toggle

## Primary Sources & Contract References
- **Master Specification**: [.scratch/multi-agent-gateway/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/multi-agent-gateway/spec.md)
- **Governing ADRs**:
  - [ADR-0004: Multi-Agent Isolation Architecture](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0004-multi-agent-colocated-state-and-passive-soul-awareness.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `src/stt.py` (Voice Transcriber service, watchdog, deterministic time injection hook)
  - `src/handlers/messages.py` (voice message route guard when voice disabled)
  - `tests/test_stt.py`
- **Prohibitions (What NOT to do)**:
  - Do NOT use arbitrary `asyncio.sleep()` delays in automated tests to wait for watchdog timeouts.
  - Do NOT load faster-whisper model weights into memory if `config.ENABLE_VOICE` is False.
  - Do NOT use forbidden terms ("STT model", "audio parser"); adhere to **Voice Transcriber**.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 2: Deep Reasoning` (`pro` class)
- **Recommended Model**: `Gemini Pro` (active generation: e.g. `Gemini 3.8 Pro`)
- **Model Rationale & Fallback**: Requires careful asynchronous concurrency coordination, model lifecycle locking, and clock injection for deterministic testing without flaky sleep intervals.

## What to build
Implement audio efficiency controls and deterministic watchdog expiration:
1. Support `config.ENABLE_VOICE`:
   - If False, prevent faster-whisper from ever loading.
   - In `messages.py`, when a voice note is received and `ENABLE_VOICE` is False, reply immediately with a friendly notice:
     `⚠️ Fitur Voice Note dinonaktifkan untuk agent ini (ENABLE_VOICE=false). Silakan kirim pesan teks.`
2. Lower default idle timeout:
   - Default `STT_IDLE_TTL` lowered to 300 seconds (5 minutes) so RAM is freed rapidly.
3. Expose deterministic testing seam on `_idle_watchdog`:
   - Allow injecting a mock time function or clock ticker so unit tests can immediately trigger idle model unloading deterministically.
4. Update `tests/test_stt.py` to test watchdog expiration deterministically and verify rejection when disabled.

**Blocked by:** 01 (Colocated .gateway/ State Encapsulation, Secure Uploads & Silent Migration)

**Status:** resolved

## Acceptance Criteria
- [x] Setting `ENABLE_VOICE=false` prevents faster-whisper loading and returns polite rejection notice on audio updates.
- [x] Voice Transcriber idle watchdog default timeout is 300 seconds.
- [x] Testing seam allows triggering idle model unloading without sleeping 300 seconds in CI.
- [x] Model weights are completely freed from memory (`gc.collect()`) upon idle timeout.
- [x] All tests in `tests/test_stt.py` execute deterministically in < 1 second.
