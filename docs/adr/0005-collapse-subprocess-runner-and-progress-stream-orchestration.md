# 0005: Collapse Subprocess Runner and Progress Stream Orchestration

Historically, Turn execution was split across two shallow modules: `src/agentapi.py` (which spawned the `agy` CLI subprocess and yielded 6 ad-hoc intermediate dictionary chunk types) and `src/turn_runner.py` (which unpacked dictionary chunks to forward to `ProgressSink`, and re-read `transcript.jsonl` from disk after every turn to record trajectory step index milestones). Furthermore, `src/turn_runner.py` coupled headless execution logic directly with Telegram Bot API types via `TelegramProgressSink`.

We collapse Subprocess Runner process containment and Progress Stream decoding into a deep Turn Execution module (`TurnRunner` in `src/turn_runner.py`). It feeds `ProgressSink` callbacks directly from stdout JSON events, tracks the maximum `step_index` in-flight, updates the State Database atomically, and returns an immutable `TurnResult` dataclass. The Telegram adapter (`TelegramProgressSink`) is extracted into `src/presentation.py`, leaving the core execution engine 100% headless.

## Consequences

- **Positive (Depth & Leverage):** Callers interact with a single, minimal interface `TurnRunner.run_turn(...) -> TurnResult` that manages the entire Turn lifecycle.
- **Positive (Locality & Performance):** Eliminates 6 intermediate dictionary chunk shapes and removes post-turn `transcript.jsonl` disk re-reading from the hot path.
- **Positive (Headless Decoupling):** Core execution engine is purely headless with zero `telegram` library imports; `TelegramProgressSink` resides in presentation layer.
- **Positive (Testability):** Pluggable process factory seam on `TurnRunner` enables deterministic testing via `InMemoryProgressSink` without spawning real binaries or disk fixtures.
- **Negative:** Callers must consume `TurnResult` instead of relying on in-place mutation of session objects.
