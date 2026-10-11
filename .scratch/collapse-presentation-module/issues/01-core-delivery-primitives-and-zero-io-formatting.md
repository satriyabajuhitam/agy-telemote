# 01: Core Resilient Delivery Primitives & Zero-I/O Formatting

## Primary Sources & Contract References
- **Master Specification**: [.scratch/collapse-presentation-module/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/collapse-presentation-module/spec.md)
- **ADRs**: 
  - [ADR-0007: Consolidate Outbound Delivery & Live Status into a Presentation Module](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0007-consolidate-outbound-delivery-and-live-status-into-presentation-module.md)
  - [ADR-0005: Collapse Subprocess Runner and Progress Stream Orchestration](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0005-collapse-subprocess-runner-and-progress-stream-orchestration.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (Gateway, Presentation, Turn Result, Topic, Session)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `src/presentation.py` (implement `deliver_text`, `safe_reply`, `safe_edit_message_text`, `set_reaction`, `get_retry_delay`, `MAX_RETRIES`)
  - `src/formatting.py` (strip `deliver_markdown_message` and all `telegram` imports)
  - `tests/test_presentation.py` (add deterministic unit tests for delivery, backoff, and fallbacks)
  - `tests/test_formatting.py` (update tests for pure string transformation and AST zero-telegram-imports verification)
- **Prohibitions (What NOT to do)**:
  - Do NOT allow any `telegram` package imports inside `src/formatting.py` or `src/turn_runner.py`.
  - Do NOT perform asynchronous network calls in `src/formatting.py`.
  - Do NOT use unbounded while loops on `RetryAfter`; strictly cap retries at `MAX_RETRIES = 3`.
  - Do NOT sleep synchronously with `time.sleep`; always await `asyncio.sleep`.
  - Do NOT drop `reply_markup` when `safe_reply` or `safe_edit_message_text` falls back to plain text.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 2: Deep Reasoning` (`pro` class)
- **Recommended Model**: `Gemini 3.8 Pro`
- **Model Rationale & Fallback**: Involves subtle asynchronous backoff handling, HTML tag boundary splitting, entity parse error recovery, and AST verification. If Pro quota is limited, execute with Gemini Flash under rigorous test-driven red-green cycles.

## What to build
Migrate outbound message delivery from `src/formatting.py` into `src/presentation.py` under the name `deliver_text`. Centralize resilient Telegram delivery primitives (`safe_reply`, `safe_edit_message_text`, `set_reaction`, and `get_retry_delay`) in `src/presentation.py`.

The `deliver_text` function splits long markdown into balanced HTML chunks, respects thread ID normalization (`thread_id <= 0` mapped to `None`), catches Telegram `RetryAfter` to back off asynchronously up to 3 times, and automatically falls back to unformatted plain text on `BadRequest`. `safe_reply` provides a unified replacement for `message.reply_text`, attempting Markdown parsing first and falling back to clean text on `BadRequest` while preserving keyboards.

`src/formatting.py` is stripped of all Telegram Bot API imports, leaving it as a 100% pure text transformation module verified via an AST import audit.

**Blocked by:** None (can start immediately — Frontier)

**Status:** completed

## Acceptance Criteria
- [x] `src/presentation.py` exports `deliver_text`, `safe_reply`, `safe_edit_message_text`, `set_reaction`, `get_retry_delay`, and `MAX_RETRIES = 3`.
- [x] `deliver_text` chunks markdown > 4000 chars, repairs HTML tags, normalizes `thread_id <= 0` to `None`, backs off up to 3 times on `RetryAfter`, and falls back to plain text on `BadRequest`.
- [x] `safe_reply` sends message with `ParseMode.MARKDOWN`, recovers to plain text without asterisks/backticks on `BadRequest`, preserves `reply_markup`, and backs off on `RetryAfter`.
- [x] `safe_edit_message_text` edits messages safely, suppresses `Message is not modified` `BadRequest` exceptions, falls back to plain text on formatting errors, and returns a boolean success status.
- [x] `set_reaction` safely sets or clears emoji reactions on a message, supporting both direct Bot and Application wrapper contexts without raising exceptions.
- [x] `src/formatting.py` contains zero imports from `telegram` package and no network I/O callables.
- [x] AST test in `tests/test_presentation.py` verifies zero `telegram` imports in `src/formatting.py` and `src/turn_runner.py`.
- [x] Backoff tests verify retry delays using mocked `asyncio.sleep` with zero wall-clock test latency.
- [x] `ruff check .` and `pytest tests/test_presentation.py tests/test_formatting.py` pass cleanly.
