# 0007: Consolidate Outbound Delivery & Live Status into a Presentation Module

Historically, outbound Telegram message delivery, HTML tag repair, character chunking, flood control backoff (`RetryAfter`), status bubble debouncing, reactions, and markdown fallback handling were scattered across four modules (`src/formatting.py`, `src/turn_runner.py`, `src/handlers/commands.py`, and `src/handlers/messages.py`). Over 10 command functions in `commands.py` manually wrapped replies in redundant `try ... except BadRequest` blocks, `messages.py` maintained duplicate retry sleep and edit logic, and `formatting.py` mixed pure HTML transformation logic with network I/O (`deliver_markdown_message`).

We consolidate all outbound Telegram network interactions, rate-limiting resilience, and live status lifecycles into a deep Presentation module (`src/presentation.py`). The formatting module (`src/formatting.py`) becomes a purely functional transformer with zero network dependencies. Handlers and the Turn Runner interact with Telegram strictly through Presentation's public interface: functional primitives (`deliver_text`, `safe_reply`, `set_reaction`, `safe_edit_message_text`) and the production `TelegramProgressSink` adapter.

## Consequences

- **Positive (Depth & Seam Locality):** Telegram Bot API network calls, flood control (`RetryAfter` with 3-attempt bounded backoff), and `BadRequest` formatting fallbacks concentrate in a single module.
- **Positive (Headless Decoupling):** `TurnRunner` in `src/turn_runner.py` remains 100% headless, relying solely on the abstract `ProgressSink` Protocol with zero Telegram imports.
- **Positive (Interface Shrinkage):** Eliminates duplicate `try ... except BadRequest` blocks and manual markdown stripping across all command handlers in `src/handlers/commands.py`.
- **Positive (Coordinated Status & Milestone Lifecycle):** `TelegramProgressSink` coordinates typing heartbeats (4s throttle), status debouncing (0.8s interval), and cleanly clears the ephemeral status bubble upon intermediate milestone delivery without emitting redundant completion messages.
- **Positive (Deterministic Testability):** Outbound delivery, HTML chunking, backoff delays, and debouncing can be verified deterministically in `tests/test_presentation.py` using mocked `asyncio.sleep` and `AsyncMock` bot instances without live Telegram connectivity.
- **Negative:** Callers must pass the Telegram `bot` or `message` instance into Presentation functions rather than relying on global state.
