# 02: Deepen TurnRunner with Subprocess Containment, Direct Stream Decoding, & In-Flight Step Tracking

## Primary Sources & Contract References
- **Master Specification**: [.scratch/collapse-turn-runner-stream-orchestration/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/collapse-turn-runner-stream-orchestration/spec.md)
- **Governing ADRs**:
  - [ADR-0001: Standalone CLI Streaming Decoupling](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0001-standalone-cli-streaming-decoupling.md)
  - [ADR-0002: Modular Testing Suite and CI Packaging](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0002-modular-testing-suite-and-ci-packaging.md)
  - [ADR-0005: Collapse Subprocess Runner and Progress Stream Orchestration](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0005-collapse-subprocess-runner-and-progress-stream-orchestration.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `src/turn_runner.py` (deepen `TurnRunner`, define `TurnResult`, implement direct stdout parsing, in-flight step tracking, process group teardown)
  - `tests/test_turn_runner.py` (verify full lifecycle via `InMemoryProgressSink` and synthetic process stream injection)
- **Prohibitions (What NOT to do)**:
  - Do NOT yield intermediate dictionary chunk types (`init`, `action`, `status`, `milestone`, `artifact`, `final`).
  - Do NOT re-read `transcript.jsonl` from disk after turn completion.
  - Do NOT import `telegram` into `src/turn_runner.py`.
  - Do NOT leak child processes: preserve `PR_SET_PDEATHSIG`, `setpgrp`, and `_kill_process_group` SIGTERM/SIGKILL escalation in `finally`.
  - Do NOT leave stderr pipe undrained: maintain background `stderr_drain_task` to prevent deadlocks on buffers >64KB.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 2: Deep Reasoning` (`pro` class)
- **Recommended Model**: `Gemini Pro` (active runtime: `Gemini 3.8 Pro`)
- **Model Rationale & Fallback**: Requires careful asynchronous concurrency, subprocess lifecycle management, Linux process group isolation, defensive JSON stream decoding, and in-flight SQLite synchronization. If quota-constrained, use `Gemini 3.8 Flash (High)` with micro-sliced TDD batches.

## What to build
Consolidate Subprocess Runner execution and Progress Stream decoding into a deep Turn Execution module in `src/turn_runner.py`.

1. Define immutable `TurnResult` dataclass:
   ```python
   @dataclass(frozen=True)
   class TurnResult:
       conversation_id: Optional[str]
       final_text: str
       artifacts: list[str]
       last_synced_step_index: int
       is_error: bool
   ```
2. Refactor `TurnRunner.__init__`:
   - Accept optional `process_launcher: Optional[Callable[..., Awaitable[asyncio.subprocess.Process]]] = None` defaulting to `asyncio.create_subprocess_exec`.
   - Abstract process termination into an internal method `_kill_process_group(pid: int, sig: signal.Signals)` to allow safe mocking during unit tests without signaling real host processes.
3. Deepen `TurnRunner.run_turn(prompt, session, sink, cwd=None, model=None, timeout=600.0, max_total_timeout=1800.0) -> TurnResult`:
   - Spawn isolated `agy` CLI process under Linux process group containment (`PR_SET_PDEATHSIG` and `os.setpgrp`).
   - Concurrently drain `proc.stderr` in background to prevent OS buffer deadlocks.
   - Enforce dual timeouts: idle activity timeout (`timeout`) per `proc.stdout.readline()` operation, and wall-clock execution ceiling (`max_total_timeout`).
   - Decode stdout JSON lines directly in an async loop:
     - On `init`: capture `conversation_id`, persist via `db.update_conversation_id`.
     - On `step_update`: defensively parse `step_index` (`int(step_index) >= 0`), maintain `max_step_index = max(max_step_index, step_idx)`; detect `write_to_file` artifacts and call `sink.on_artifact`; format actions and call `sink.on_status`; format thinking and call `sink.on_status`; clean milestones and call `sink.on_milestone`.
     - On `result`: clean response and extract error messages.
   - Persist final `max_step_index` directly to State Database via `db.update_last_synced_step(sess.thread_id, max_step_index)`.
   - In `finally`: cancel and await `stderr_drain_task`, terminate running process group via `_kill_process_group` with SIGTERM-then-SIGKILL escalation, and close transports.
   - Dispatch `sink.on_complete` (or `sink.on_error`) and return `TurnResult`.

**Blocked by:** Ticket 01 (Decouple Telegram Progress Sink Adapter)

**Status:** resolved

## Acceptance Criteria
- [x] `TurnResult` frozen dataclass is declared and returned by `TurnRunner.run_turn`.
- [x] `TurnRunner` accepts an injectable `process_launcher` factory parameter.
- [x] Process containment strictly uses `PR_SET_PDEATHSIG`, `os.setpgrp`, and `_kill_process_group` with SIGTERM/SIGKILL escalation in `finally`.
- [x] Dual timeouts (idle per-line timeout and total turn ceiling) are enforced and verified.
- [x] All 6 intermediate dictionary chunk shapes are deleted from `turn_runner.py`'s execution path; `ProgressSink` callbacks are invoked directly from stream JSON events.
- [x] Malformed JSON lines and missing or negative `step_index` values are handled gracefully without aborting the turn.
- [x] Trajectory `step_index` is tracked in-flight and persisted to `state.db` without reading `transcript.jsonl`.
- [x] Unit tests in `tests/test_turn_runner.py` mock subprocess execution via `process_launcher` and assert against `InMemoryProgressSink` and `TurnResult`.
- [x] `.venv/bin/ruff check .` and `.venv/bin/pytest tests/test_turn_runner.py` pass with zero errors.
