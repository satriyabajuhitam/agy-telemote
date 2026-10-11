# 0006: Collapse Multi-Part Media & Voice Ingestion into an Intake Module

Historically, the Telegram message router (`src/handlers/messages.py`) mixed message routing with over 250 lines of ingestion plumbing: global dictionary buffers and sleep loops for album debouncing, inline path traversal validation and filename collision deduplication, Voice Note audio downloading and Voice Transcriber execution (`stt.transcribe_audio`), temporary audio file cleanup, and ad-hoc status messaging. This bloated the router to over 520 lines and prevented testing ingestion logic without instantiating the full Telegram Application framework.

We collapse media group debouncing, file safety sanitization, and Voice Transcriber execution into a deep Intake module (`src/intake.py`). The router becomes a thin adapter that triggers message reactions and delegates directly to `intake.handle_message(message, bot)`. The Intake module encapsulates an internal `UploadStorage` collaborator (anchored strictly inside `PROJECT_DIR/.gateway/uploads/` per ADR-0003/0004), a trailing-edge album debouncer with concurrent download tracking, and a pluggable Voice Transcriber seam. Upon completion, the module yields an immutable `IngestedPrompt` dataclass to an asynchronous `on_ingested` callback that enqueues work into the Topic Queue.

## Consequences

- **Positive (Depth & Leverage):** The router delegates all ingestion complexity to a single method `await intake.handle_message(message, bot)`.
- **Positive (Locality & Safety):** Path traversal validation (`is_relative_to`), filename collision deduplication, and automated `.gitignore` maintenance concentrate entirely inside `UploadStorage`.
- **Positive (Robust Debouncing):** Trailing-edge timer with download task tracking eliminates fixed-window sleep loops and guarantees all media items in an album finish downloading before prompt synthesis.
- **Positive (Safe Teardown):** `intake.shutdown(timeout=2.0)` cleanly flushes completed albums during Gateway teardown, with automated task cancellation and temporary scratch file cleanup on timeout.
- **Positive (Deterministic Testability):** Headless unit test suite (`tests/test_intake.py`) verifies albums, debouncing, voice notes, and path traversal attempts directly using dependency injection without running a live Telegram bot.
- **Negative:** Telegram album messages must pass through the `on_ingested` asynchronous dispatch callback rather than receiving immediate inline returns from the router.
