# ADR-0018: Post-Delivery Typing Suppression and Resilient Status ParseMode

## Context
During runtime testing of 1-on-1 private DM sessions, empirical log inspection identified two related presentation and heartbeat lifecycle defects:

1. **Post-Delivery Ghost Typing (`sendChatAction` Spam)**:
   In `src/turn_runner.py`, `TurnRunner.run_turn` launches an asynchronous `_heartbeat_worker` that periodically invokes `sink.on_heartbeat()` (which in `TelegramProgressSink` emits `send_chat_action(ChatAction.TYPING)` every 4 seconds) until the Subprocess Runner (`agy` CLI) fully exits.
   When the model completes response generation, `TurnRunner` detects `agent_response` with `state == "DONE"` and immediately delivers the final response to Telegram via `on_milestone` / `presentation.deliver_text`. However, the underlying `agy` CLI process routinely requires an additional 20–25 seconds for telemetry flush, memory syncing, and process teardown.
   During this trailing window, `_heartbeat_worker` continued firing typing indicators to Telegram, causing the bot to appear as actively "typing..." for ~22 seconds after the user had already received the complete answer.

2. **Entity Parsing Failure on Ephemeral Status Bubbles (`HTTP 400 Bad Request`)**:
   In `src/presentation.py`, `TelegramProgressSink._edit_status_text` invoked `safe_edit_message_text` with legacy `ParseMode.MARKDOWN`. Dynamic status text extracted from reasoning tags (`<thinking>`) or tool arguments frequently contains unescaped special characters (such as underscores `_`, asterisks `*`, brackets `[]`, and backticks `` ` ``).
   Telegram's legacy Markdown v1 parser strictly rejects unescaped syntax with `HTTP 400 Bad Request: can't parse entities`. While `safe_edit_message_text` recovered by re-attempting delivery in plain text, this caused duplicate network requests, unnecessary Telegram API churn, and error log pollution.

## 3-Gate Evaluation
1. **Hard to Reverse**: Modifying the lifecycle contracts between `TurnRunner`, `ProgressSink.on_heartbeat`, and outbound Telegram presentation alters the timing of typing indicators and status bubble rendering across all gateway modes (Flat DM and Forum Supergroups).
2. **Surprising Without Context**: Developers might expect `on_heartbeat` to run unconditionally as long as the subprocess process handle is alive, or expect status bubbles to support full markdown formatting; explicitly suppressing typing post-delivery and enforcing plain text status bubbles requires documented rationale.
3. **Real Trade-Off**: Ephemeral status bubbles forfeit markdown styling (such as code font on tool names) in exchange for 100% immunity against entity parsing failures and elimination of redundant retry requests. Suppressing typing upon milestone delivery silences the indicator during process flush, requiring explicit reactivation if subsequent multi-step tools execute.

## Decision
1. **Enforce Delivery Typing Suppression in `TelegramProgressSink`**:
   - Introduce an internal state flag `_typing_suppressed: bool = False` in `TelegramProgressSink`.
   - When `on_milestone` or `on_complete` successfully dispatches a content message to Telegram, set `_typing_suppressed = True`.
   - In `TelegramProgressSink.on_heartbeat()`, evaluate `_typing_suppressed`. If `True`, immediately bypass `send_chat_action`.
   - When a new execution step or tool becomes active (e.g. `on_status` with an active action), reset `_typing_suppressed = False` to resume typing feedback if further work is occurring.
   - In `TelegramProgressSink._safe_delete_status()` or `cancel()`, ensure typing suppression state is cleanly reset.

2. **Standardize Ephemeral Status Bubbles to Resilient Plain Text (`parse_mode=None`)**:
   - In `TelegramProgressSink.on_status` and `_edit_status_text`, strictly pass `parse_mode=None` when dispatching or editing ephemeral progress bubbles.
   - Deprecate the use of `ParseMode.MARKDOWN` for dynamic status updates.
   - Retain full Markdown/HTML parsing strictly for milestone and final content delivery via `presentation.deliver_text` / `markdown_to_telegram_html`.

## Consequences
- **Positive:** Eliminates ghost "typing..." indicators in Telegram; typing immediately ceases once the user receives the agent's response, even while the subprocess runner executes background cleanup.
- **Positive:** Completely prevents `HTTP 400 Bad Request: can't parse entities` during status edits, saving Telegram API rate limits and removing noisy error log entries.
- **Positive:** Zero added latency; users continue receiving milestone responses immediately as they stream.
- **Negative:** Ephemeral status bubbles (`⚙️ Running: tool...`) render as plain text without markdown monospace formatting, which is an acceptable trade-off for a transient 1-line progress indicator.
