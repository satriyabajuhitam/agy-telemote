Status: ready-for-agent

# Specification: Collapse Subprocess Runner & Progress Stream Orchestration

## Primary Sources & Context References

- **Architecture Review**: [`.scratch/architecture-review-20261009-192500.html`](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/architecture-review-20261009-192500.html#candidate-1)
- **Governing ADRs**:
  - [ADR-0001: Standalone CLI Streaming Decoupling](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0001-standalone-cli-streaming-decoupling.md)
  - [ADR-0002: Modular Testing Suite and CI Packaging](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0002-modular-testing-suite-and-ci-packaging.md)
  - [ADR-0003: Lock Gateway to Single-Project Mode](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0003-lock-gateway-to-single-project-mode.md)
  - [ADR-0004: Multi-Agent Isolation Architecture](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0004-multi-agent-colocated-state-and-passive-soul-awareness.md)
  - [ADR-0005: Collapse Subprocess Runner and Progress Stream Orchestration](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0005-collapse-subprocess-runner-and-progress-stream-orchestration.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md)

---

## Problem Statement

Turn execution in `agy-telemote` is split across two shallow modules: `src/agentapi.py` and `src/turn_runner.py`. This shallow split introduces technical friction, performance overhead, and architectural leakage:

1. **Leaked Intermediate Dictionaries**: `execute_and_stream_response` in `agentapi.py` parses `stream-json` stdout events and packs them into six untyped intermediate dictionary chunk shapes (`init`, `action`, `status`, `milestone`, `artifact`, `final`). `TurnRunner` in `turn_runner.py` immediately consumes and unpacks these dictionary objects just to forward them to `ProgressSink`.
2. **Redundant Disk Transcript Roundtrips**: Intermediate stream parsing drops `step_index` telemetry on non-milestone events. To record the latest trajectory step in the State Database (`state.db`), `turn_runner.py` re-reads and parses the entire `transcript.jsonl` from disk after every turn via `get_cascade_trajectory_steps`, causing disk I/O latency on the turn completion hot path.
3. **Coupled Transport Dependencies**: `src/turn_runner.py` defines `TelegramProgressSink` alongside headless execution logic, importing Telegram Bot API exceptions and types (`ChatAction`, `ReactionTypeEmoji`, `RetryAfter`) into what is supposed to be a pure headless execution engine.
4. **Complex Testing Seams**: Because orchestration and process streaming are decoupled through an ad-hoc generator, unit tests must mock both `agentapi.execute_and_stream_response` and disk transcript helpers rather than verifying the entire Turn lifecycle through a single cohesive interface with `InMemoryProgressSink`.

---

## Solution

Deepen `TurnRunner` in `src/turn_runner.py` to own both Subprocess Runner containment and Progress Stream decoding:

1. **Direct Progress Stream Dispatch**: Parse `agy` CLI stdout `stream-json` events directly in an internal async loop and invoke `ProgressSink` callbacks (`on_status`, `on_artifact`, `on_milestone`, `on_heartbeat`) without any intermediate dictionary chunk wrappers.
2. **In-Flight Step Tracking**: Extract `step_index` directly from incoming `step_update` events in real time. Maintain `max_step_index = max(max_step_index, step_idx)` in-memory and write it directly to the State Database (`state.db`), completely eliminating post-turn `transcript.jsonl` disk reads.
3. **Minimal Public Interface & Immutable Result**: Expose `TurnRunner.run_turn(...) -> TurnResult`, returning an immutable `TurnResult` dataclass (`conversation_id`, `final_text`, `artifacts`, `last_synced_step_index`, `is_error`) while handling State Database persistence internally.
4. **Adapter Decoupling**: Extract `TelegramProgressSink` out of `src/turn_runner.py` into `src/presentation.py`, leaving the Turn execution core 100% headless.
5. **Pluggable Testing Seam**: Equip `TurnRunner` with an optional `process_launcher` factory parameter (defaulting to `asyncio.create_subprocess_exec`) so tests can inject mock subprocess streams and verify the entire Turn lifecycle deterministically through `InMemoryProgressSink`.

---

## User Stories

1. As a remote developer submitting a prompt via Telegram, I want `TurnRunner` to launch the Subprocess Runner under Linux process group containment, so that child processes never orphan even if the gateway process crashes.
2. As a remote developer waiting for a long turn, I want periodic heartbeat signals sent to the `ProgressSink`, so that Telegram typing indicators remain active throughout long tool calls.
3. As a remote developer running code changes, I want tool executions (e.g. `write_to_file`, `run_command`) mapped to friendly status badges and streamed in real time, so that I can follow what the agent is doing.
4. As a remote developer generating artifacts, I want generated files detected in real time from `write_to_file` parameters and dispatched to `ProgressSink.on_artifact`, so that deliverables are available immediately without waiting for turn completion.
5. As a remote developer receiving agent responses, I want intermediate milestones delivered as clean message updates, so that I can review incremental progress before final turn completion.
6. As a remote developer completing a multi-step turn, I want the latest trajectory step index tracked in-flight and saved directly to `state.db` without disk latency, so that subsequent turns resume with accurate trajectory history.
7. As a remote developer encountering an execution error or timeout, I want `TurnRunner` to terminate the process group cleanly via SIGTERM/SIGKILL escalation and return an error `TurnResult`, so that I receive an explanatory error message.
8. As a Gateway developer, I want `TurnRunner.run_turn` to return an immutable `TurnResult` instead of mutating session objects, so that turn outcome handling is explicit and free of hidden side-effects.
9. As a Gateway developer, I want `src/turn_runner.py` to contain zero Telegram Bot API imports, so that the execution engine can be embedded in CLI scripts, background workers, or alternate transports without Telegram dependencies.
10. As a test engineer, I want to inject mock subprocess streams into `TurnRunner` via `process_launcher`, so that I can verify full turn lifecycles deterministically in milliseconds without spawning real `agy` binaries.
11. As a maintenance engineer, I want all 6 intermediate dictionary chunk types deleted, so that the codebase eliminates unnecessary dictionary allocations and type discrepancies.
12. As a maintenance engineer, I want `get_cascade_trajectory_steps` removed from the turn completion path, so that disk I/O bottlenecks and potential transcript file read collisions are eliminated.

---

## Implementation Decisions

### Target Directory & Module Layout

```
src/
├── turn_runner.py          # Deep Turn execution engine (TurnRunner, TurnSession, TurnResult, ProgressSink, InMemoryProgressSink)
├── presentation.py         # Outbound Telegram delivery & adapters (TelegramProgressSink, deliver_markdown_message)
├── agentapi.py             # CLI flags mapping, environment preparation, prompt cleanup (execute_and_stream_response deleted)
├── db.py                   # State Database persistence (update_conversation_id, update_last_synced_step)
└── handlers/
    └── messages.py         # Gateway message router (instantiates TurnRunner and TelegramProgressSink from presentation)
```

### Interfaces & Public Contracts

#### 1. Turn Result Dataclass (`src/turn_runner.py`)

```python
@dataclass(frozen=True)
class TurnResult:
    """Immutable outcome of a completed agent turn."""
    conversation_id: Optional[str]
    final_text: str
    artifacts: list[str]
    last_synced_step_index: int
    is_error: bool
```

#### 2. Progress Sink Protocol (`src/turn_runner.py`)

```python
@runtime_checkable
class ProgressSink(Protocol):
    """Transport-agnostic interface for receiving streaming turn execution progress."""

    async def on_heartbeat(self) -> None: ...
    async def on_status(self, text: str) -> None: ...
    async def on_artifact(self, path: Path, mime_type: str) -> None: ...
    async def on_milestone(self, text: str) -> bool: ...
    async def on_complete(self, text: str, artifacts: list[str]) -> None: ...
    async def on_error(self, error: str) -> None: ...
```

#### 3. Deep TurnRunner Class (`src/turn_runner.py`)

```python
class TurnRunner:
    """Deep execution engine managing Subprocess Runner lifecycle, stream decoding, and state sync."""

    def __init__(
        self,
        db_path: Optional[Path] = None,
        heartbeat_interval: float = 4.0,
        process_launcher: Optional[Callable[..., Awaitable[asyncio.subprocess.Process]]] = None,
    ) -> None:
        self.db_path = db_path
        self.heartbeat_interval = heartbeat_interval
        self._launcher = process_launcher or asyncio.create_subprocess_exec

    async def run_turn(
        self,
        prompt: str,
        session: TurnSession | dict[str, Any],
        sink: ProgressSink,
        cwd: Optional[str | Path] = None,
        model: Optional[str] = None,
        timeout: float = 600.0,
        max_total_timeout: float = 1800.0,
    ) -> TurnResult:
        ...
```

### Stream Decoding & In-Flight Tracking Flow

Within `run_turn`:
1. **Subprocess Spawning**: Spawns `agy -p <prompt> --model <model> --output-format stream-json --dangerously-skip-permissions --add-dir <cwd> --project <project_id>` with `_preexec_setup` (Linux `PR_SET_PDEATHSIG` and `os.setpgrp`).
2. **Background Stderr Drain**: Asynchronously drains `proc.stderr` in a background task to prevent OS 64KB pipe buffer deadlocks.
3. **Dual Timeout Boundaries**:
   - **Idle Timeout**: Every `proc.stdout.readline()` operation is bounded by an idle activity timeout (`timeout`, defaulting to 600.0s). If no line is received within this window, `TurnRunner` halts the loop, initiates process teardown, and returns `TurnResult(is_error=True)`.
   - **Total Timeout**: Total elapsed wall-clock execution time is bounded by `max_total_timeout` (defaulting to 1800.0s). If exceeded, `TurnRunner` halts execution, initiates process teardown, and returns `TurnResult(is_error=True)`.
4. **Direct Event Loop & Defensive Parsing**:
   - Asynchronously reads lines from `proc.stdout`.
   - Safely decodes UTF-8 and parses JSON; silently ignores empty or malformed non-JSON lines without crashing the turn.
   - For `event == "init"`: safely extracts `conversation_id`, updates State Database atomically via `db.update_conversation_id`.
   - For `event == "step_update"`:
     - Extracts `step_index` defensively: if present and coercible to a non-negative integer (`isinstance(idx, (int, str))` and `int(idx) >= 0`), updates `max_step_index = max(max_step_index, int(idx))`. Does not crash on missing, null, or invalid indices.
     - Detects `write_to_file`: safely inspects tool parameters, adds target files to `artifacts` set, and invokes `sink.on_artifact()`.
     - Detects tool activity (`step_type == "tool"` and `state == "ACTIVE"`): formats action name and invokes `sink.on_status()`.
     - Detects thinking/thought: extracts transient status and invokes `sink.on_status()`.
     - Detects milestone (`step_type == "agent_response"` and `state == "DONE"`): cleans text, invokes `sink.on_milestone()`, and tracks delivered milestones.
   - For `event == "result"`: extracts final response and error status, finishing the loop.
5. **In-Flight Step Persistence**: Immediately updates `state.db` via `db.update_last_synced_step(sess.thread_id, max_step_index)` without reading `transcript.jsonl`.
6. **Completion Dispatch**: Invokes `sink.on_complete(final_text, artifacts)` or `sink.on_error(error_msg)` and returns `TurnResult(...)`.

### Process Teardown & Cancellation Lifecycle
All execution paths exiting `run_turn` (normal completion, idle/total timeout, uncaught exception, or caller `asyncio.CancelledError`) are governed by an unskippable `finally` block ensuring zero orphaned processes and zero task leaks:
1. **Background Stderr Drain Cleanup**: Cancels and awaits `stderr_drain_task` with `asyncio.CancelledError` suppression.
2. **Signal Escalation Teardown**: If `proc.returncode is None`:
   - Issues `SIGTERM` to the process group via `self._kill_process_group(proc.pid, signal.SIGTERM)`.
   - Awaits `proc.wait()` with a 1.5–2.0s grace period.
   - If the process fails to exit within the grace period, escalates to `SIGKILL` via `self._kill_process_group(proc.pid, signal.SIGKILL)` and awaits termination.
3. **Transport Cleanup**: Explicitly closes any underlying asyncio subprocess transport.
4. **Error Dispatch**: If execution aborted abnormally without cancellation, dispatches `sink.on_error` before returning. On `asyncio.CancelledError`, re-raises cleanly after teardown completes.

### Architectural Invariants & Prohibitions (What NOT to do)

- **NO Intermediate Dictionaries**: Do NOT create, yield, or pass intermediate generator dictionaries (`{"type": "action", ...}`). Stream decoding dispatches directly into `ProgressSink` methods.
- **NO Post-Turn Disk Reading**: Do NOT call `get_cascade_trajectory_steps` or inspect `transcript.jsonl` from disk after a turn. `step_index` MUST be tracked strictly in-flight.
- **NO Telegram Imports in Execution Core**: `src/turn_runner.py` MUST NOT import `telegram`, `telegram.constants`, or `telegram.error`. All Telegram adapters live in `src/presentation.py`.
- **NO Session In-Place Mutation Dependencies**: Callers MUST NOT rely on mutation of `TurnSession` fields. Callers consume the returned `TurnResult`.
- **PRESERVE Process Group Containment**: Linux `PR_SET_PDEATHSIG` and `os.setpgrp` in `_preexec_setup` must be strictly preserved per ADR-0001, along with SIGTERM-then-SIGKILL escalation.
- **PRESERVE Stderr Draining**: The background stderr drain task MUST be maintained to prevent deadlocks when subprocesses write high volumes of log text to stderr.

### Data Models & Storage Schemas

- **State Database Synchronization**:
  - `db.update_conversation_id(thread_id, conversation_id, db_path)`: invoked immediately when `init` event provides a new conversation ID.
  - `db.update_last_synced_step(thread_id, max_step_index, db_path)`: invoked immediately upon turn completion with the in-flight maximum step index.

### Security & Validation Rules

- **Workspace Path Sanitization**: Verify `cwd` is within or resolves to a valid directory; fall back safely to `config.PROJECT_DIR`.
- **Environment Scrubbing**: Environment dictionary generated via `get_antigravity_env` strictly omits `ANTIGRAVITY_CSRF_TOKEN` and remote control LS ports to avoid process crosstalk.

---

## Testing Decisions

### The Seam
- **Primary External Seam**: `TurnRunner.run_turn(prompt, session, sink, ...) -> TurnResult` using `InMemoryProgressSink`.
- **Subprocess Isolation Seam**: Injected `process_launcher` callable returning a mock `asyncio.subprocess.Process` with controlled `stdout` (`asyncio.StreamReader`) and `stderr` streams.
- **Signal Delivery Seam**: Process group termination is routed through an internal method `TurnRunner._kill_process_group(pid: int, sig: signal.Signals)`. During unit tests using synthetic PIDs, tests or fixtures can intercept or patch `_kill_process_group` to assert signal escalation without invoking `os.killpg` on real host processes.

### Modules Under Test
- `src/turn_runner.py` (via `tests/test_turn_runner.py`)
- `src/presentation.py` (via `tests/test_presentation.py` or updated `test_formatting.py`)

### Behavioral Invariants to Verify
1. **Direct Progress Stream Dispatch**: Verify that `stream-json` events produce the expected sequence of `on_status`, `on_artifact`, `on_milestone`, and `on_complete` calls on `InMemoryProgressSink`.
2. **Defensive Parsing & Fault Tolerance**: Verify that malformed JSON lines, non-JSON output, and missing or negative `step_index` values are ignored gracefully without terminating the turn.
3. **In-Flight Step Tracking**: Verify that multiple `step_update` events with increasing `step_index` result in `TurnResult.last_synced_step_index` reflecting the maximum value, and verify that `state.db` receives this value without reading `transcript.jsonl`.
4. **Error & Timeout Escalation**:
   - Verify idle timeout triggers cancellation and returns `TurnResult(is_error=True)`.
   - Verify total timeout triggers cancellation and SIGTERM/SIGKILL escalation via `_kill_process_group`.
   - Verify nonzero process exit code formats error details and calls `sink.on_error`.
5. **Cancellation & Teardown Cleanliness**: Verify that cancelling the `run_turn` asyncio task terminates the process group via `_kill_process_group`, cancels the background stderr drain task, and re-raises `asyncio.CancelledError`.
6. **Structured Return Value**: Verify `run_turn` returns an immutable `TurnResult` with correct fields under both success and failure conditions.
7. **Headless Cleanliness**: Verify that `src/turn_runner.py` can be imported and executed without `telegram` installed.

### Prior Art
- Existing test patterns in `tests/test_turn_runner.py` and `tests/test_agentapi.py` using `pytest-asyncio` fixtures and temporary SQLite databases (`tmp_db_path`).

---

## Out of Scope

- **Telegram Message Chunking & Outbound Splitting**: Deep restructuring of HTML splitting and flood-control retry queues remains deferred to Candidate 3 (Presentation Module).
- **Media Group Debouncing & Voice Ingestion**: Ingestion debouncing and STT handling remain deferred to Candidate 2 (Intake Module).
- **Multi-Project Workspace Routing**: Dynamic multi-project routing is strictly prohibited per ADR-0003.

---

## Further Notes

- Once this specification is approved, ticket breakdown will be performed via `/to-tickets`.
- Pruning `execute_and_stream_response` from `src/agentapi.py` will simplify `agentapi.py` into a focused helper for CLI flags, model mapping, and environment isolation.
