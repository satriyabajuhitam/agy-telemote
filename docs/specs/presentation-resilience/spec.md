# Spec: Presentation Resilience & Heartbeat Lifecycle

Domain: presentation-resilience
Status: ready-for-agent

## Context & Motivation
The `TelegramProgressSink` adapter in `src/presentation.py` translates turn execution events, status updates, and command replies from the `TurnRunner` (`src/turn_runner.py`) into resilient Telegram messages, typing indicators, reactions, and document uploads.

During runtime testing of 1-on-1 private Direct Message (DM) and Supergroup Forum sessions, empirical inspection identified two critical presentation and heartbeat lifecycle defects formalized in **ADR-0018**:

1. **Post-Delivery Ghost Typing (`sendChatAction` Spam)**:
   In `src/turn_runner.py`, `TurnRunner.run_turn` initiates an asynchronous `_heartbeat_worker` that periodically invokes `sink.on_heartbeat()`. In `TelegramProgressSink`, this emits a `send_chat_action(ChatAction.TYPING)` indicator to Telegram every 4 seconds. When the underlying model completes generation, `TurnRunner` detects `agent_response` with `state == "DONE"` and immediately delivers the final response or intermediate milestone to Telegram via `on_milestone` / `presentation.deliver_text`. However, the underlying `agy` Subprocess Runner process routinely requires an additional 20–25 seconds for telemetry flushing, memory database synchronization, and process teardown. During this trailing teardown window, `_heartbeat_worker` continued firing typing indicators to Telegram, causing the bot to appear actively "typing..." for ~22 seconds after the user had already received the complete answer.

2. **Entity Parsing Failure on Ephemeral Status Bubbles (`HTTP 400 Bad Request`)**:
   In `src/presentation.py`, `TelegramProgressSink._edit_status_text` and `on_status` dispatched status bubbles using legacy `ParseMode.MARKDOWN`. Dynamic status text extracted from reasoning tags (`<thinking>`) or tool call arguments frequently contains unescaped special characters (such as underscores `_`, asterisks `*`, unclosed brackets `[]`, and backticks `` ` ``). Telegram's legacy Markdown v1 parser strictly rejects unescaped syntax with `HTTP 400 Bad Request: can't parse entities`. Although `safe_edit_message_text` recovered by re-attempting delivery in plain text, this caused duplicate network requests, unnecessary Telegram API churn, latency, and error log pollution.

To permanently resolve these defects, this specification establishes:
- **Delivery Typing Suppression**: Introducing an internal `_typing_suppressed: bool` state in `TelegramProgressSink` to mute outbound Telegram typing signals immediately upon milestone or final completion delivery, decoupling user-visible typing from trailing Subprocess Runner process teardown.
- **Resilient Ephemeral Status Bubbles (Safe Status ParseMode)**: Standardizing status bubble creation and edits on unparsed plain text (`parse_mode=None`), eliminating entity parsing rejections while preserving full Markdown/HTML parsing strictly for content delivery via `deliver_text`.
- **Content Delivery Formatting Integrity**: Ensuring rich Markdown/HTML formatting is reserved for content delivery (`deliver_text`), with complete resilience against topic deletion, flood control limits, chunk subdivisions, and tag repair.

### Verified Physical Seams
- **Source Seam**: `src/presentation.py` (`TelegramProgressSink`, `safe_edit_message_text`, `deliver_text`)
- **Runner Seam**: `src/turn_runner.py` (`TurnRunner.run_turn`, `ProgressSink`)
- **Test Seam**: `tests/test_presentation.py`

---

## Requirements
### Requirement: Delivery Typing Suppression
The `TelegramProgressSink` MUST maintain an internal typing suppression state (`_typing_suppressed: bool = False`) to decouple outbound Telegram typing indicators (`ChatAction.TYPING`) from background subprocess flushing. When intermediate milestone content (`on_milestone`) or final turn completion (`on_complete`) is successfully dispatched to Telegram, `TelegramProgressSink` MUST set `_typing_suppressed = True`. While typing is suppressed, `on_heartbeat()` MUST silently bypass calling `send_chat_action(ChatAction.TYPING)`. When subsequent active execution steps occur (such as `on_status` reporting active tool execution) or when the status lifecycle resets (`_safe_delete_status` or `cancel`), `TelegramProgressSink` MUST reset `_typing_suppressed = False` to resume active typing indicators if background work is continuing. In addition, when terminal turn error occurs (`on_error`), `TelegramProgressSink` MUST set `_typing_suppressed = True` to prevent trailing ghost typing following error notifications.

#### Scenario: [TYP-SUPPR-01] Typing indicator suppressed after milestone delivery
- GIVEN a `TelegramProgressSink` instance with `_typing_suppressed = False`
- AND an intermediate milestone text message delivered during turn execution
- WHEN `on_milestone(text)` is invoked and outbound message delivery succeeds
- THEN `TelegramProgressSink._typing_suppressed` MUST be set to `True`
- AND subsequent invocations of `on_heartbeat()` MUST NOT invoke `bot.send_chat_action` with `ChatAction.TYPING`.

#### Scenario: [TYP-SUPPR-02] Typing indicator suppressed after complete delivery
- GIVEN a `TelegramProgressSink` instance with `_typing_suppressed = False`
- AND a completed turn with final response text or artifacts
- WHEN `on_complete(text, artifacts)` is invoked and outbound delivery succeeds
- THEN `TelegramProgressSink._typing_suppressed` MUST be set to `True`
- AND subsequent invocations of `on_heartbeat()` during trailing Subprocess Runner process flushing MUST NOT invoke `bot.send_chat_action` with `ChatAction.TYPING`.

#### Scenario: [TYP-RESUME-01] Typing indicator resumed upon subsequent active execution step
- GIVEN a `TelegramProgressSink` instance where `_typing_suppressed = True` following a prior milestone delivery
- AND the Subprocess Runner initiates a subsequent execution step (e.g. tool execution or reasoning progress)
- WHEN `on_status(text)` is invoked with active status text
- THEN `TelegramProgressSink._typing_suppressed` MUST be reset to `False`
- AND subsequent invocations of `on_heartbeat()` after the 4-second throttle window MUST resume invoking `bot.send_chat_action` with `ChatAction.TYPING`.

#### Scenario: [EDGE-HEARTBEAT-NOOP] Heartbeat is a silent no-op when typing is suppressed
- GIVEN a `TelegramProgressSink` instance with `_typing_suppressed = True`
- AND at least 4.0 seconds have elapsed since the last typing action was dispatched
- WHEN `on_heartbeat()` is invoked by the background heartbeat worker
- THEN `on_heartbeat()` MUST return immediately without awaiting or calling `bot.send_chat_action`
- AND no network or API calls MUST be dispatched to Telegram.

#### Scenario: [EDGE-CANCEL-RESET] Cancellation resets typing suppression state cleanly
- GIVEN a `TelegramProgressSink` instance with `_typing_suppressed = True`
- AND an active turn is cancelled by user directive or timeout
- WHEN `cancel()` or `_safe_delete_status()` is invoked
- THEN ephemeral status messages MUST be deleted and debounce tasks cancelled
- AND `TelegramProgressSink._typing_suppressed` MUST be reset to `False`.

#### Scenario: [EDGE-COMPLETE-DEFAULT-MSG] Typing indicator suppressed after default completion message delivery
- GIVEN a `TelegramProgressSink` instance with empty final response text, empty artifacts, and no prior milestone delivery
- WHEN `on_complete("", [])` executes and successfully delivers the default `"✅ Done! All instructions completed successfully."` message
- THEN `TelegramProgressSink._typing_suppressed` MUST be set to `True`
- AND subsequent invocations of `on_heartbeat()` MUST NOT dispatch `send_chat_action`.

#### Scenario: [EDGE-EMPTY-MILESTONE-NOOP] Empty milestone does not suppress typing or dispatch delivery
- GIVEN a `TelegramProgressSink` instance with `_typing_suppressed = False`
- WHEN `on_milestone("")` or `on_milestone("   ")` is invoked with empty or whitespace-only text
- THEN `on_milestone` MUST return `False` immediately without calling `delivery_fn`
- AND `TelegramProgressSink._typing_suppressed` MUST remain `False`.

#### Scenario: [EDGE-ERROR-TERMINAL-SUPPRESSION] Typing indicator suppressed after turn error notification
- GIVEN a `TelegramProgressSink` instance with `_typing_suppressed = False`
- WHEN `on_error(error)` is invoked upon turn failure and error notification completes
- THEN `TelegramProgressSink._typing_suppressed` MUST be set to `True`
- AND subsequent invocations of `on_heartbeat()` during process termination MUST NOT invoke `bot.send_chat_action`.

#### Scenario: [EDGE-CONCURRENT-HEARTBEAT-RACE] Concurrent heartbeat during milestone delivery does not raise or corrupt suppression state
- GIVEN a `TelegramProgressSink` instance with `_typing_suppressed = False`
- AND an active `on_milestone` delivery currently in flight awaiting network I/O
- WHEN `on_heartbeat()` is concurrently invoked by the background heartbeat worker
- THEN `on_heartbeat()` MUST execute without race conditions or uncaught exceptions
- AND once `on_milestone` finishes delivery, `_typing_suppressed` MUST be `True` and subsequent heartbeats muted.

#### Scenario: [ERR-DELIVERY-FAIL] Failed delivery preserves active typing state without suppression
- GIVEN a `TelegramProgressSink` instance with `_typing_suppressed = False`
- AND outbound text delivery in `on_milestone` encounters an unhandled exception or returns a failure indication
- WHEN `on_milestone(text)` executes and delivery fails
- THEN `TelegramProgressSink._typing_suppressed` MUST NOT be set to `True`
- AND `on_heartbeat()` MUST remain active to signal ongoing background recovery.

#### Scenario: [ERR-HEARTBEAT-EXCEPTION] Heartbeat network exception is caught without breaking worker loop
- GIVEN a `TelegramProgressSink` instance with `_typing_suppressed = False`
- AND `bot.send_chat_action` raises a `telegram.error.NetworkError` or `TimedOut` exception
- WHEN `on_heartbeat()` executes
- THEN the exception MUST be caught and logged at debug level
- AND `on_heartbeat()` MUST NOT propagate the exception to the caller or abort the background worker.

### Requirement: Resilient Ephemeral Status Bubbles
The `TelegramProgressSink` MUST dispatch and edit all ephemeral status bubbles using unparsed plain text (`parse_mode=None`). Dynamic status messages reflecting model reasoning, tool invocations, or parameter payloads often contain raw, unescaped markdown syntax (such as underscores, asterisks, unclosed brackets, and code delimiters). By strictly setting `parse_mode=None` on initial status message creation (`on_status`) and subsequent status edits (`_edit_status_text`), `TelegramProgressSink` eliminates upstream Telegram entity parsing errors (`HTTP 400 Bad Request: can't parse entities`) at the source. Full Markdown and HTML parsing MUST be strictly reserved for intermediate milestones and final response delivery via `deliver_text`.

#### Scenario: [STATUS-PLAIN-01] Ephemeral status message creation uses plain text
- GIVEN a `TelegramProgressSink` instance with no existing status message (`status_msg_id = None`)
- AND an incoming status update string containing arbitrary characters
- WHEN `on_status(text)` is invoked
- THEN `effective_bot.send_message` MUST be invoked with `parse_mode=None`
- AND legacy `ParseMode.MARKDOWN` MUST NOT be used for status message dispatch
- AND `status_msg_id` MUST be recorded from the sent message.

#### Scenario: [STATUS-PLAIN-02] Ephemeral status edits use plain text
- GIVEN a `TelegramProgressSink` instance with an active status bubble (`status_msg_id = 123`)
- AND an updated status text string
- WHEN `_edit_status_text(text)` executes (directly or after debounce resolution)
- THEN `safe_edit_message_text` MUST be invoked with `parse_mode=None`
- AND legacy `ParseMode.MARKDOWN` MUST NOT be passed as the edit parse_mode.

#### Scenario: [EDGE-SPECIAL-CHARS] Complex reasoning with unescaped markdown characters renders cleanly without API rejection
- GIVEN a `TelegramProgressSink` instance
- AND a dynamic status text containing unescaped special characters such as `"[Tool] execute_bash(cmd='ls -la *.* | grep _foo')"` and unclosed markdown brackets
- WHEN `on_status(text)` is invoked to send or edit the status bubble
- THEN the message MUST be dispatched to Telegram with `parse_mode=None`
- AND Telegram API MUST NOT return `BadRequest("Can't parse entities")`
- AND no fallback retry requests MUST be triggered.

#### Scenario: [EDGE-STATUS-PAYLOAD-BOUNDS] Extremely long status update is safely bounded to prevent Telegram payload rejection
- GIVEN a `TelegramProgressSink` instance with an active status bubble
- AND an incoming status text exceeding 4000 characters from voluminous tool execution output
- WHEN `_edit_status_text(text)` is invoked
- THEN the dispatched status text MUST be bounded within Telegram single-message limits (at most 4000 characters)
- AND Telegram API MUST NOT reject the edit with `BadRequest("Message is too long")`.

#### Scenario: [EDGE-MILESTONE-PREEMPTS-DEBOUNCE] Milestone arrival cancels active status debounce task and deletes status bubble
- GIVEN a `TelegramProgressSink` instance with an active pending debounce task sleeping for `debounce_interval`
- WHEN `on_milestone(text)` is invoked upon intermediate agent response generation
- THEN the pending debounce task MUST be cancelled and awaited immediately without unhandled `CancelledError`
- AND the ephemeral status bubble MUST be deleted via `_safe_delete_status` before milestone delivery
- AND no delayed status edits MUST execute or resurrect the status bubble after milestone delivery.

#### Scenario: [EDGE-STATUS-MESSAGE-NOT-MODIFIED] Consecutive identical status edit is suppressed or ignored cleanly
- GIVEN a `TelegramProgressSink` instance with an existing status message
- AND an edit request with identical text reaches Telegram, causing `BadRequest("Message is not modified")`
- WHEN `_edit_status_text(text)` executes
- THEN `safe_edit_message_text` MUST suppress the error and return `True`
- AND no error warnings MUST be emitted to the log.

#### Scenario: [EDGE-DEBOUNCE-RAPID-UPDATES] Rapid status updates debounce cleanly without entity parse errors
- GIVEN a `TelegramProgressSink` instance with `debounce_interval = 0.8`
- AND three rapid status updates arrive within 0.2 seconds, each containing raw formatting characters (`_`, `*`, `` ` ``)
- WHEN `on_status(text)` is invoked for each update
- THEN intermediate updates MUST be debounced into a single edit task
- AND the final edit dispatched to Telegram MUST use `parse_mode=None`
- AND all raw formatting characters MUST render as literal plain text.

#### Scenario: [EDGE-EMPTY-STATUS-NOOP] Empty or whitespace-only status updates are silent no-ops
- GIVEN a `TelegramProgressSink` instance
- AND a status invocation with empty string `""` or `None`
- WHEN `on_status(text)` is called
- THEN `on_status` MUST return immediately without creating or editing messages
- AND no network requests MUST be dispatched to Telegram.

#### Scenario: [ERR-STATUS-NETWORK] Resilient error handling when status edit encounters upstream network error
- GIVEN a `TelegramProgressSink` instance with an active status message
- AND `safe_edit_message_text` encounters a `telegram.error.NetworkError` or `TimedOut` during a status edit
- WHEN `_edit_status_text(text)` executes
- THEN the network exception MUST be safely caught and logged
- AND `_edit_status_text` MUST NOT raise an uncaught exception
- AND subsequent status updates MUST continue to be accepted.

#### Scenario: [ERR-STATUS-BAD-REQUEST] Status edit handles Telegram BadRequest without raising
- GIVEN a `TelegramProgressSink` instance with `status_msg_id = 456`
- AND Telegram returns `BadRequest("Message to edit not found")` or `BadRequest("Chat not found")`
- WHEN `_edit_status_text(text)` executes
- THEN `safe_edit_message_text` MUST return `False`
- AND the error MUST be logged cleanly without crashing the progress sink or aborting turn execution.

#### Scenario: [ERR-STATUS-INIT-FAILURE] Network failure during initial status creation degrades gracefully without setting status_msg_id
- GIVEN a `TelegramProgressSink` instance with `status_msg_id = None`
- AND `effective_bot.send_message` raises a `NetworkError` or `TelegramError` on initial status dispatch
- WHEN `on_status(text)` executes
- THEN the exception MUST be caught and logged cleanly
- AND `sink.status_msg_id` MUST remain `None`
- AND subsequent status updates MUST continue to attempt message creation without unhandled crashes.

### Requirement: Content Delivery Formatting Integrity
The `deliver_text` pipeline MUST preserve rich Markdown and HTML formatting for intermediate milestones (`on_milestone`) and final agent responses (`on_complete`), maintaining tag repair, chunking boundaries, and plain text fallback on entity parsing failure.

#### Scenario: [FORMAT-DELIVERY-HTML-01] Milestone and completion content rendered via HTML parser
- GIVEN formatted agent response text containing markdown headers, code blocks, bold text, and lists
- WHEN `on_milestone(text)` or `on_complete(text, artifacts)` delegates to `delivery_fn` (`deliver_text`)
- THEN text chunks MUST be transformed via `markdown_to_telegram_html`
- AND `effective_bot.send_message` MUST be invoked with `parse_mode=ParseMode.HTML`.

#### Scenario: [EDGE-CHUNK-SUBDIVISION] Long formatted response exceeding 4000 chars is subdivided cleanly
- GIVEN formatted agent response text exceeding 4000 characters
- WHEN `deliver_text` processes the message
- THEN the content MUST be subdivided into chunks of at most 4000 characters
- AND HTML tags across subdivision boundaries MUST be repaired cleanly without syntax leaks.

#### Scenario: [EDGE-DELIVERY-EMPTY-PAYLOAD] Empty or whitespace-only delivery request returns empty list without Telegram API dispatch
- GIVEN a delivery call to `deliver_text` with empty string `""` or whitespace-only `"   "`
- WHEN `deliver_text(bot, chat_id, thread_id, text)` executes
- THEN `deliver_text` MUST return an empty list `[]` immediately
- AND zero Telegram `send_message` requests MUST be dispatched.

#### Scenario: [EDGE-UNCLOSED-TAGS-CHUNK-BOUNDARY] Tag repair maintains valid HTML across chunk boundaries without leaking unclosed elements
- GIVEN a long markdown response with an open code block or nested formatting that spans across a 4000-character chunk boundary
- WHEN `deliver_text` splits and transforms the text via `markdown_to_telegram_html`
- THEN any unclosed HTML formatting tags in earlier chunks MUST be closed before transmission
- AND matching opening tags MUST be prepended to the subsequent chunk so that every Telegram message has valid balanced tags.

#### Scenario: [ERR-HTML-BAD-REQUEST-FALLBACK] Content delivery falls back to stripped plain text on entity parsing failure
- GIVEN an outbound milestone or completion message where rendered HTML triggers `BadRequest("Can't parse entities")`
- WHEN `deliver_text` encounters the `BadRequest`
- THEN `deliver_text` MUST fall back to stripped plain text with `parse_mode=None`
- AND the message content MUST be delivered successfully to the user without data loss.

#### Scenario: [ERR-DELIVERY-RETRY-AFTER] Outbound content delivery respects Telegram flood control
- GIVEN an outbound milestone or completion message
- AND Telegram returns a `RetryAfter(retry_after=2.0)` exception
- WHEN `deliver_text` executes
- THEN `_execute_with_retry` MUST wait for the specified backoff delay
- AND the message MUST be re-attempted and delivered upon backoff completion.

#### Scenario: [ERR-THREAD-NOT-FOUND-EMERGENCY-FALLBACK] Content delivery to deleted forum topic executes emergency root fallback
- GIVEN an outbound milestone or completion message directed to a forum topic (`send_thread_id = 789`)
- AND Telegram returns `BadRequest("message thread not found")` indicating topic deletion
- WHEN `deliver_text` executes
- THEN `deliver_text` MUST invoke `_emergency_root_fallback`
- AND the message content MUST be prepended with `EMERGENCY_ROOT_FALLBACK_PREFIX` and delivered to the root chat (`message_thread_id=None`).

#### Scenario: [ERR-DELIVERY-PERSISTENT-NETWORK-ERROR] Content delivery handles persistent network errors without unhandled exceptions
- GIVEN an outbound milestone or completion message
- AND `bot.send_message` persistently raises `NetworkError` or `TimedOut` across all retry attempts
- WHEN `deliver_text` executes
- THEN the error MUST be logged at error level
- AND `deliver_text` MUST return the list of messages successfully sent prior to the failure without propagating an unhandled exception.
