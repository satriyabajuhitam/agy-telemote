Status: ready-for-agent

# Specification: Consolidate Outbound Delivery & Live Status into a Presentation Module

## Primary Sources & Context References

- **Architecture Review**: `.scratch/architecture-review-20261009-192500.html` (Candidate 3: Consolidate Outbound Delivery & Live Status into a Presentation Module)
- **Governing ADRs**:
  - [ADR-0007: Consolidate Outbound Delivery & Live Status into a Presentation Module](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0007-consolidate-outbound-delivery-and-live-status-into-presentation-module.md)
  - [ADR-0005: Collapse Subprocess Runner and Progress Stream Orchestration](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0005-collapse-subprocess-runner-and-progress-stream-orchestration.md)
  - [ADR-0006: Collapse Multi-Part Media & Voice Ingestion into an Intake Module](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0006-collapse-multipart-media-and-voice-into-intake-module.md)
  - [ADR-0001: Standalone CLI Streaming Decoupling](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0001-standalone-cli-streaming-decoupling.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (Gateway, Topic, Session, Turn, Progress Stream, Progress Sink, Artifact, Presentation, Intake)

## Problem Statement

Currently, outbound Telegram formatting, message delivery, ephemeral status tracking, flood control, and error recovery are fragmented across four different modules in `src/`:

1. `src/formatting.py` conflates pure string transformations (markdown parsing, HTML tag balancing, chunk splitting) with asynchronous network I/O by hosting `deliver_markdown_message`, which directly invokes Telegram Bot API network methods.
2. `src/handlers/commands.py` contains over 10 command handler functions that manually wrap calls to `update.message.reply_text` in repetitive `try ... except BadRequest` blocks to strip markdown syntax when entity parsing fails.
3. `src/handlers/messages.py` duplicates rate-limiting retry delays (`get_retry_delay`), message editing (`_safe_bot_edit_message_text`), and reaction logic (`_set_reaction`) with ad-hoc error handling gymnastics.
4. `src/presentation.py` contains the production `TelegramProgressSink` adapter, but it remains coupled to `formatting.deliver_markdown_message` for outbound delivery and lacks reusable public primitives (`safe_reply`, `deliver_text`, `set_reaction`, `safe_edit_message_text`) to serve command and message handlers.

This fragmentation creates duplicate failure modes, scatters Telegram rate-limiting (`RetryAfter`) handling across callers, and violates the separation of pure formatting from network presentation.

## Solution

Consolidate all outbound Telegram delivery, resilient rate-limiting backoff, markdown error fallbacks, status bubble debouncing, reactions, and `TelegramProgressSink` into a single, cohesive Presentation module (`src/presentation.py`) with a clean, functional public interface:

1. **Pure Formatting Engine (`src/formatting.py`)**: Strip all Telegram Bot API network imports and I/O logic (`deliver_markdown_message`). The module becomes 100% pure functional text transformation and HTML tag repair.
2. **Deep Presentation Module (`src/presentation.py`)**: Encapsulate all Telegram Bot API network calls, 3-attempt bounded backoff on `RetryAfter`, automatic plain-text fallbacks on `BadRequest`, and status bubble lifecycles behind functional primitives (`deliver_text`, `safe_reply`, `set_reaction`, `safe_edit_message_text`) and the `TelegramProgressSink` adapter.
3. **Streamlined Command & Message Handlers**: Replace all boilerplate `try ... except BadRequest` reply blocks across `src/handlers/commands.py` with `presentation.safe_reply`, and delete duplicated retry and reaction helpers in `src/handlers/messages.py`.
4. **Deterministic Testing Surface**: Provide a centralized, headless test suite (`tests/test_presentation.py`) that verifies HTML chunking, retry backoff (via patched `asyncio.sleep`), debouncing, and milestone lifecycles deterministically without live Telegram connectivity.

## User Stories

1. As a topic participant, I want long agent responses exceeding 4096 characters to be automatically chunked at paragraph or code-fence boundaries and delivered sequentially, so that I can read complete responses without truncated text.
2. As a topic participant, I want markdown responses containing unclosed HTML or formatting tags to be repaired before delivery, so that messages do not fail to render in Telegram.
3. As a topic participant, I want delivery to fall back to clean plain text if Telegram rejects the formatted HTML payload with a `BadRequest`, so that I never lose agent output due to parsing errors.
4. As a gateway operator, I want outbound message delivery and status edits hitting Telegram `RetryAfter` flood limits to sleep asynchronously and retry up to 3 times, so that temporary rate spikes do not drop messages.
5. As a command user, I want bot command replies (e.g. `/start`, `/help`, `/new`, `/status`, `/model`, `/clear`, `/stop`, `/delete`) to use Markdown styling when valid, and automatically fall back to plain text on `BadRequest` without crashing the command handler.
6. As a command user, I want command replies with inline keyboards (e.g. `/model` picker) to preserve their `reply_markup` even when falling back from Markdown to plain text.
7. As a topic participant, I want typing heartbeats (`ChatAction.TYPING`) to be sent during turn execution but throttled to at least 4.0-second intervals, so that Telegram's chat bar indicates active thinking without spamming the API.
8. As a topic participant, I want rapid streaming status events from the Subprocess Runner to be debounced to 0.8-second intervals, so that the status bubble updates smoothly without exceeding Telegram's 1 edit/second per-chat rate limit.
9. As a topic participant, I want identical consecutive status updates to be suppressed, so that redundant `BadRequest: Message is not modified` exceptions are never generated.
10. As a topic participant, I want intermediate milestones emitted during turn execution to cancel pending debounces, immediately delete the ephemeral status bubble, and deliver the milestone as an independent message, so that partial deliverables are clearly visible in the topic.
11. As a topic participant, I want milestone delivery to flag `_has_delivered_milestone` so that `on_complete` suppresses redundant completion messages when no final text or artifacts remain.
12. As a topic participant, I want turn errors (`on_error`) to delete the ephemeral status bubble, clear the prompt reaction, and deliver a clean `⚠️ <error>` notification, so that failure states are immediately apparent.
13. As a topic participant, I want turn cancellations to cleanly delete the ephemeral status bubble and remove the thinking reaction from the prompt message.
14. As a topic participant, I want successfully completed turns to delete the ephemeral status bubble, set a `✅` reaction on the user prompt message, and deliver any captured artifact documents, so that deliverables are immediately accessible.
15. As a developer, I want `src/turn_runner.py` to remain 100% headless with zero imports from the `telegram` package, depending solely on the `ProgressSink` Protocol, so that agent execution can be run or tested outside of Telegram.
16. As a developer, I want `src/formatting.py` to contain zero asynchronous network calls or Telegram client dependencies, so that text parsing and HTML repair are pure functions with instant unit test execution.
17. As a developer, I want all command handlers in `src/handlers/commands.py` to use `presentation.safe_reply` without manual try/except blocks, so that the command module remains concise and focused purely on command routing logic.
18. As a developer, I want `src/handlers/messages.py` to delegate message editing and reactions to `src/presentation.py`, eliminating duplicate implementations of `get_retry_delay`, `_safe_bot_edit_message_text`, and `_set_reaction`.
19. As a test engineer, I want backoff retry delays and status debouncing to be verified deterministically in `tests/test_presentation.py` using `AsyncMock` and patched `asyncio.sleep`, so that the full test suite runs in under 3 seconds without wall-clock sleeps.
20. As a gateway operator, I want general topic interactions (`thread_id=0` or `thread_id=None`) to automatically normalize `message_thread_id` to `None`, so that messages route correctly to Telegram general chat.

## Implementation Decisions

### 1. Target Directory & Module Layout

```
src/
├── presentation.py         # Deep Presentation module: functional delivery primitives, resilience, and TelegramProgressSink
├── formatting.py           # Pure text transformation: markdown parsing, HTML tag repair, table boxes, chunk splitting
├── turn_runner.py          # Headless TurnRunner: depends strictly on ProgressSink Protocol (ZERO telegram imports)
└── handlers/
    ├── commands.py         # Command handlers: uses presentation.safe_reply for all user-facing replies
    └── messages.py         # Ingested prompt router: uses presentation.set_reaction, deliver_text, and TelegramProgressSink
```

### 2. Interfaces & Public Contracts

#### A. Pure Formatting (`src/formatting.py`)
Remove `deliver_markdown_message` and all imports from `telegram`.
Public exports remain:
- `markdown_to_telegram_html(text: str) -> str`
- `repair_telegram_html(html_text: str) -> str`
- `split_markdown_chunks(text: str, chunk_size: int = 2800) -> list[str]`
- `render_markdown_table_box(table_text: str) -> str`
- `clean_agent_response(text: str) -> str`
- `extract_transient_status(text: str) -> tuple[Optional[str], str]`

#### B. Deep Presentation Module (`src/presentation.py`)

Exports:
```python
__all__ = [
    "MAX_RETRIES",
    "TelegramProgressSink",
    "deliver_text",
    "get_retry_delay",
    "safe_edit_message_text",
    "safe_reply",
    "set_reaction",
]
```

Contract signatures:

```python
async def deliver_text(
    bot_or_context: Any,
    chat_id: int,
    thread_id: Optional[int],
    text: str,
    chunk_size: int = 2800,
) -> list[Any]:
    """Splits markdown text into clean Telegram HTML chunks, repairs tags,
    and delivers them sequentially with 3-attempt RetryAfter backoff and
    plain-text BadRequest fallback.
    """

async def safe_reply(
    message: Any,
    text: str,
    parse_mode: Optional[str] = ParseMode.MARKDOWN,
    reply_markup: Any = None,
) -> Optional[Any]:
    """Resilient reply helper for Telegram Message objects.
    Attempts delivery with the requested parse_mode (default: MARKDOWN);
    upon BadRequest, automatically strips formatting characters and retries
    with parse_mode=None while preserving reply_markup.
    Handles RetryAfter with bounded asynchronous backoff.
    """

async def safe_edit_message_text(
    bot: Any,
    chat_id: int,
    message_id: int,
    text: str,
    reply_markup: Any = None,
    parse_mode: Optional[str] = ParseMode.MARKDOWN,
) -> bool:
    """Safely edits an existing message. Suppresses 'message is not modified'
    BadRequest errors. Falls back to plain text on entity parsing errors.
    Handles RetryAfter backoff. Returns True if edited successfully, False otherwise.
    """

async def set_reaction(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    emoji: Optional[str] = "✅",
) -> bool:
    """Safely sets or clears emoji reactions on a message.
    Inspects bot capabilities, handles both direct bot and wrapped Application contexts,
    and suppresses missing permissions or unsupported emoji exceptions.
    """

def get_retry_delay(exc: RetryAfter) -> float:
    """Extracts seconds from a Telegram RetryAfter exception, supporting both
    numeric values and datetime.timedelta objects.
    """
```

#### C. `TelegramProgressSink` Lifecycle Specification

Class definition:
```python
class TelegramProgressSink(ProgressSink):
    def __init__(
        self,
        bot: Any,
        chat_id: int,
        thread_id: Optional[int] = None,
        status_msg_id: Optional[int] = None,
        user_message_id: Optional[int] = None,
        debounce_interval: float = 0.8,
        delivery_fn: Optional[Callable[..., Awaitable[list[Any]]]] = None,
    ) -> None: ...
```

Lifecycle behavior:
- `on_heartbeat()`: Sends `ChatAction.TYPING` if `now - last_typing >= 4.0s`. Suppresses errors.
- `on_status(text: str)`:
  - If no `status_msg_id`: sends initial status message via `bot.send_message(..., parse_mode=MARKDOWN)` with plain text fallback, records `status_msg_id`.
  - If `text == last_status_text`: no-op.
  - If `now - last_edit >= debounce_interval`: cancels pending debounce task, edits status immediately via `_edit_status_text(text)`.
  - Else: stores `_pending_status_text = text` and schedules trailing-edge `_debounce_task` for `debounce_interval - elapsed`.
- `on_milestone(text: str) -> bool`:
  - Cancels pending debounce task.
  - Deletes ephemeral status message (`_safe_delete_status()`).
  - Calls `delivery_fn(bot, chat_id, thread_id, text)`.
  - Sets `_has_delivered_milestone = True`.
- `on_artifact(path: Path, mime_type: str) -> None`:
  - Uploads file via `bot.send_document` with Markdown caption `📄 Artefak: <name>`.
- `on_complete(text: str, artifacts: list[str]) -> None`:
  - Deletes ephemeral status message (`_safe_delete_status()`).
  - Sets `✅` reaction via `_safe_set_reaction("✅")`.
  - If `text`: delivers via `delivery_fn`.
  - If no `text` and no `artifacts` and not `_has_delivered_milestone`: sends default completion notification `"✅ Beres! Semua instruksi sudah selesai dikerjakan."`.
- `on_error(error: str) -> None`:
  - Deletes ephemeral status message (`_safe_delete_status()`).
  - Clears reactions via `_safe_set_reaction(None)`.
  - Delivers `"⚠️ <error>"` via `delivery_fn` with fallback to plain `bot.send_message`.

### 3. Architectural Invariants & Prohibitions (What NOT to do)

- **NO Telegram Imports in `turn_runner.py`**: Must strictly pass `ast.parse` audit asserting 0 occurrences of `telegram` import statements.
- **NO Network I/O in `formatting.py`**: Must strictly be a pure transformation module. All network delivery lives in `presentation.py`.
- **NO Unbounded Retries**: `RetryAfter` retry loops must never exceed `MAX_RETRIES = 3`. If rate limits persist after 3 attempts, log an error and fall back to plain text or abort without freezing the asyncio event loop.
- **NO Zombie Debounce Tasks**: Debounce tasks must always be canceled and awaited with `contextlib.suppress(asyncio.CancelledError)` before deleting the status message or completing a turn.
- **NO Duplicate Boilerplate in Handlers**: Command handlers in `src/handlers/commands.py` MUST NOT use manual `try ... except BadRequest: reply_text(...)`. They must invoke `await safe_reply(update.message, ...)`.
- **NO Wall-Clock Sleeps in Tests**: Tests must mock or patch `asyncio.sleep` to assert exact backoff duration arguments without pausing execution.

### 4. Data Models & Storage Schemas

No changes to the State Database (`.gateway/state.db`) or table schemas. Presentation is an ephemeral delivery adapter translating in-memory domain objects (`TurnResult`, `TurnSession`, `IngestedPrompt`) into Telegram network interactions.

### 5. Security & Validation Rules

- **HTML Injection Prevention**: `markdown_to_telegram_html` and `repair_telegram_html` strictly escape raw `<` and `>` entities using `html.escape` before building Telegram-supported tags (`<b>`, `<i>`, `<code>`, `<pre>`, `<blockquote>`).
- **Thread ID Sanitization**: All presentation functions normalize `thread_id`: `send_thread_id = thread_id if thread_id and thread_id > 0 else None`.
- **Reaction Permission Safety**: Calling `set_message_reaction` catches and suppresses exceptions (e.g. bots lacking admin permissions or user topics in restricted forums) without failing the parent turn.

## Testing Decisions

### 1. The Seam

All tests target the public interface of `src/presentation.py`:
- `deliver_text`
- `safe_reply`
- `safe_edit_message_text`
- `set_reaction`
- `get_retry_delay`
- `TelegramProgressSink`

Additionally, AST audits verify zero leakage:
- `test_turn_runner_has_zero_telegram_imports`
- `test_formatting_has_zero_telegram_imports`

### 2. Modules Under Test

- `src/presentation.py`
- `src/formatting.py`
- `src/handlers/commands.py`
- `src/handlers/messages.py`

### 3. Behavioral Invariants to Verify

1. **Tag Repair & Chunking in `deliver_text`**: Unclosed tags across chunk boundaries are balanced; messages > 4096 chars are split and delivered sequentially.
2. **`BadRequest` Fallback in `deliver_text` & `safe_reply`**: Entity errors immediately trigger unformatted plain-text fallback delivery.
3. **`RetryAfter` Backoff in `deliver_text` & `safe_reply`**: Simulates `RetryAfter(2.5)`, asserts `asyncio.sleep` was awaited with `2.5`, and verifies message is successfully retried.
4. **Retry Exhaustion**: After 3 consecutive `RetryAfter` exceptions, delivery terminates cleanly with an error log rather than recursing infinitely.
5. **Heartbeat Throttling in `TelegramProgressSink`**: Rapid calls within 4.0 seconds trigger only a single `send_chat_action`.
6. **Debouncing in `TelegramProgressSink`**: Updates within 0.8s are debounced; trailing-edge edit delivers the latest status text.
7. **Milestone Coordination**: Milestone delivery deletes ephemeral status message, delivers text permanently, and suppresses redundant completion text.
8. **Command Handler Migration**: Verify command functions (`start_handler`, `help_handler`, `create_handler`, `new_handler`, `status_handler`, `model_handler`, `clear_handler`, `stop_handler`, `delete_handler`) successfully call `safe_reply`.

### 4. Prior Art

- `tests/test_presentation.py` (existing suite to be expanded)
- `tests/test_formatting.py` (updated to verify pure transformation without network calls)
- `tests/test_commands.py` and `tests/test_messages.py`

## Out of Scope

- Outbound Telegram Media Albums (sending albums of generated images/media from agent to user; agent delivers single document artifacts).
- Changing the concurrency and FIFO queue architecture of `TopicQueue` or `TaskRegistry` (addressed in Candidate 4).
- Custom Telegram Mini App / Web App integration.
- Voice Note generation / Text-to-Speech (outbound voice notes).

## Further Notes

- Backwards Compatibility: `src/formatting.py` may retain an aliased deprecation wrapper or import redirect `from src.presentation import deliver_text as deliver_markdown_message` if third-party plugins require it, but internal gateway modules must import directly from `src.presentation`.
- Lint & Type Discipline: Every change must pass `.venv/bin/ruff check .` and `.venv/bin/pytest` cleanly.
