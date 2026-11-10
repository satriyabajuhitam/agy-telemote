# ADR-0017: Strict Dual-Context Architecture (Flat 1-on-1 DM and Supergroup Forum Topics)

## Context
ADR-0009 introduced Adaptive Threaded Mode under the assumption that Telegram Bot API 9.3+ would reliably support forum topic tabs inside 1-on-1 Direct Messages (DMs) when `has_topics_enabled` was active in `@BotFather`. Subsequent architectural additions (ADR-0015 and ADR-0016) introduced the Topic Ingestion Barrier, Active Guidance Barrier, and Default Desktop Topic Remediation to manage topic lifecycles across both DMs and Supergroups.

Empirical investigation and runtime probing on production gateway instances revealed severe upstream limitations and defects in Telegram's server-side implementation of DM topics (`tdlib/telegram-bot-api#944`):
1. **Upstream API Rejection on Topic Creation**: Calling `context.bot.create_forum_topic(chat_id=<user_id>, ...)` in private DMs fails with `HTTP 400 Bad Request: BOT_TOPIC_WRONG_HOME`, preventing programmatic topic creation via `/new`.
2. **Server-Side Rejection of Outbound Messages**: Attempting to deliver messages with `message_thread_id` to private DM topics (both newly created and legacy threads) consistently fails with `HTTP 400 Bad Request: message thread not found`.
3. **Silent Drop of Agent Responses**: In `src/presentation.py:deliver_text`, when `send_message` with `message_thread_id` failed with `BadRequest: Message thread not found`, the fallback logic retried with the exact same thread ID, causing a repeated failure and silently dropping the completed agent response.
4. **Premature Completion Reactions**: `TelegramProgressSink.on_complete` set the `👍` reaction on user messages before verifying outbound message delivery, creating a false-green indication for users while leaving them without any response text.
5. **Dead-End UX in Root DM Barrier**: When `has_topics_enabled` was set on the bot, the Active Guidance Barrier intercepted all messages sent to `thread_id = 0` in DMs, directing users toward broken DM topic tabs with a dead-end `[🚀 Buat Topik Baru]` button lacking a callback handler.

In contrast, Telegram Forum Supergroups (`chat.is_forum = True`, Bot API 6.3+, established in 2022) are rock-solid, fully supported, and unaffected by the DM topic bugs.

## 3-Gate Evaluation
1. **Hard to Reverse**: Redefining the topology between 1-on-1 DMs and Supergroups alters routing across `message_router`, command semantics for `/new`, capability detection, and test suites across the entire gateway.
2. **Surprising Without Context**: Developers might expect a bot with `has_topics_enabled = True` in BotFather to attempt DM topic routing; explicitly ignoring that flag in 1-on-1 DMs in favor of strict flat mode requires clear architectural intent.
3. **Real Trade-Off**: Users can no longer maintain multiple concurrent topic tabs within a single private DM window; multi-topic parallel workflows now require creating a private Forum Supergroup. In exchange, 1-on-1 DMs achieve 100% bulletproof stability, zero dropped responses, and immediate friction-free prompt execution.

## Decision
1. **Adopt Strict Dual-Context Separation**:
   - **1-on-1 Direct Message (`chat.type == "private"`)**: Dedicated exclusively to single-stream **Flat Mode** (`thread_id = 0`). The Active Guidance Barrier is completely disabled in DMs. All user prompts (text, voice, photo, document) execute immediately in the primary chat without interception.
   - **Telegram Supergroup (`chat.is_forum == True`)**: Dedicated exclusively to **Forum Mode** (`thread_id > 0`). Multi-topic isolation, desktop rename remediation, and forum lifecycle management operate strictly within supergroups. The Active Guidance Barrier applies solely to the supergroup overview stream ("General" / thread 0).
2. **Simplify `is_threaded_mode` & Add Defense-in-Depth Guard**:
   - Refactor `is_threaded_mode(bot, chat)` to evaluate strictly by chat forum capability: `bool(chat and getattr(chat, "is_forum", False) is True)`.
   - Disregard `bot.has_topics_enabled` for private chats.
   - Introduce configuration parameter `ALLOW_DM_TOPICS: bool = False` (default `False`) in `src/config.py` to prevent unintentional reactivation of DM topic routing.
3. **Establish Flat Session Refresh Semantics for `/new`**:
   - When `/new [title]` is executed in a Flat DM:
     - Clear the active `conversation_id` on record `(chat_id, 0)` in `state.db`.
     - Update `topic_name` at `(chat_id, 0)` with the sanitized custom title to establish prompt context.
     - Deliver an in-place confirmation message (`🟢 Sesi baru dimulai: [judul]`) directly to the chat without invoking `create_forum_topic`.
   - When `/new [title]` is executed in a Forum Supergroup:
     - Preserve existing behavior: invoke `context.bot.create_forum_topic`, register the new `thread_id`, and post the welcome banner into the newly spawned topic tab.
4. **Enforce the Zero-Response-Loss Invariant (Emergency Root Fallback)**:
   - In `src/presentation.py:deliver_text` and `TelegramProgressSink`, catch `BadRequest` containing `message thread not found` or `thread not found`.
   - When caught, strip `message_thread_id` and immediately re-dispatch the payload directly to `chat_id` (Root Chat) with an explanatory warning banner: `⚠️ [Pesan dialihkan ke obrolan utama karena topik tidak ditemukan di server Telegram]`.
   - In `TelegramProgressSink.on_complete`, set the `👍` reaction only after text delivery succeeds. If delivery fails or falls back to root, clear the reaction or set `⚠️`.

## Consequences
- **Positive:** 1-on-1 DMs become completely immune to upstream Telegram DM topic bugs, eliminating message drops and `BOT_TOPIC_WRONG_HOME` errors.
- **Positive:** Zero prompt interception barrier in DMs: users type a prompt and the agent executes immediately.
- **Positive:** Power users and teams retain full multi-topic, multi-workspace isolation by using Telegram Forum Supergroups.
- **Positive:** Guarantees that agent turn responses are never silently lost even if a topic is deleted by an admin during turn execution.
- **Negative:** Users desiring multiple simultaneous topic tabs must create a private Telegram Supergroup rather than managing topics inside their personal bot DM.
