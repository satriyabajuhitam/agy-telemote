# 01: Core Turn Runner & In-Memory Test Harness

**What to build:** A headless execution engine that manages the full lifecycle of an agent turn. It coordinates pre-execution triage, streaming CLI subprocess chunks, periodic typing heartbeats, artifact detection, and SQLite database session synchronization, emitting all progress through a transport-agnostic Progress Sink protocol. A companion in-memory sink enables comprehensive, deterministic testing without mocking Telegram APIs.

**Blocked by:** None (can start immediately)

**Status:** ready-for-agent

- [x] A ProgressSink protocol is defined with `on_heartbeat`, `on_status`, `on_artifact`, `on_complete`, and `on_error` methods.
- [x] TurnRunner executes agent turns using `agentapi.execute_and_stream_response` and emits typed events to the provided sink.
- [x] Pre-execution workspace triage hook runs with timeout safeguard and forwards detected intent/specialist badges to the sink.
- [x] Typing heartbeat signals are emitted to the sink at regular intervals during stream execution.
- [x] Produced artifact files are detected and forwarded to `sink.on_artifact` with path and mime type.
- [x] Conversation ID and last synced step index are persisted to SQLite database upon initialization and completion.
- [x] Comprehensive unit tests verify TurnRunner behavior using an in-memory collecting sink without external service mocks.
