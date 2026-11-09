# ADR-0016: Telegram Topic Lifecycle, Desktop Synchronization Remediation, and Root Orientation

## Context

Following real-world testing and user feedback across Telegram Mobile (iOS/Android) and Telegram Desktop (`tdesktop`) clients, several critical functional, behavioral, and synchronization discrepancies were identified in the topic lifecycle of `agy-telemote`:

1. **Telegram Desktop Default Topic Naming Desynchronization**:
   When creating a topic from the overview ("All") view in Telegram Desktop, the client application immediately submits an MTProto `createForumTopic` request carrying the default placeholder title `"New Topic"` (or localized variants like `"Topik Baru"`). In `src/handlers/topics.py`, the gateway intercepted `raw_name.lower() in ["new topic"]` and substituted the internal database topic title with `<project_name> (New Session)`. However, the gateway **never invoked the Telegram Bot API (`bot.edit_forum_topic`) to update the visual forum tab in Telegram**. As a result, the tab on Telegram Desktop remained stuck with the generic title `"New Topic"`, failing to match the user's intent or the project context.
2. **Silent Drop and User Disorientation in the Threaded Root ("All" Tab)**:
   Under ADR-0015, the Topic Ingestion Barrier in `src/handlers/messages.py` silently dropped any non-command messages arriving with `message_thread_id = None` (`thread_id = 0`) when Threaded Mode was active. While this successfully prevented rogue turn executions and status bubbles in the overview stream, users typing instructions or questions in the prominent message input field at the bottom of the "All" tab in Telegram Desktop and Mobile received zero feedback, creating the impression that the bot was offline or defective.
3. **Out-of-Order Delivery and Permanent Placeholder Naming (`Topic-<id>`)**:
   When users rapidly create a native forum topic and transmit their initial prompt, network latency and polling order can cause the user's prompt to arrive at `message_router` before Telegram delivers the `FORUM_TOPIC_CREATED` service message. `message_router` auto-registers a temporary placeholder record with `topic_name = "Topic-<thread_id>"`. When `topic_created_handler` subsequently processes the `FORUM_TOPIC_CREATED` event carrying the authentic user-specified name, it detected an existing database record and returned immediately (to suppress duplicate greetings), causing the genuine user-provided title to be permanently discarded in favor of the raw placeholder.
4. **Command Alias Omission (`/tittle`) and Root Rename Trap**:
   Due to widespread keyboard typos and phonetic spelling variants, users frequently submit `/tittle` (double 't') instead of `/title`. Because `/tittle` was omitted from bot command handlers and aliases, it fell through to `message_router`, where it was wrapped into `<USER_REQUEST>` and dispatched to the LLM agent, consuming API quota and generating conversational hallucinations without altering the topic title. Furthermore, invoking bare `/title` in Thread 0 initiated a `ForceReply` sequence that became hopelessly trapped because subsequent replies in Thread 0 were dropped by the root barrier.
5. **Runtime Capability Introspection Discrepancy**:
   In `python-telegram-bot` v22.8, the `has_topics_enabled` attribute exists exclusively on the `telegram.User` instance returned by `get_me()` (accessible via `context.bot.bot`), and is not mirrored onto `context.bot` (`ExtBot`). Inspection code querying `getattr(context.bot, "has_topics_enabled", False)` consistently evaluated to `False` in production, causing 1-on-1 Threaded DMs to incorrectly fall back to flat DM error paths.

---

## 3-Gate Evaluation

1. **Hard to Reverse**:
   Transitioning the Threaded Root from a silent drop to an active guidance barrier alters interaction contracts for every root message and introduces stateful debouncing. Coupling forum topic creation with proactive visual tab synchronization binds local state directly to outbound Telegram Bot API rate limits.
2. **Surprising Without Context**:
   Developers might not anticipate that Telegram Desktop dispatches topic creation prior to user input confirmation, or that `topic_created_handler` must proactively call `edit_forum_topic` during creation to prevent tabs from displaying `"New Topic"`. Without context, proactive renaming during creation would appear redundant.
3. **Real Trade-Off**:
   Replacing silent root drops with active guidance notices consumes Telegram outbound messaging bandwidth and API limits, necessitating rate-limiting and debouncing. In exchange, it eliminates user confusion and provides clear navigation to active topics.

---

## Decision

### 1. Default Desktop Topic Remediation & Visual Tab Synchronization
- In `src/handlers/topics.py:topic_created_handler`, when a newly created topic carries a default client title (`raw_name.lower() in ["new topic", "topik baru", ""]`):
  1. Assign the canonical initial topic title: `default_name = f"{config.PROJECT_DIR.name} (New Session)"`.
  2. Persist `default_name` to SQLite `.gateway/state.db`.
  3. Immediately invoke Telegram Bot API:
     ```python
     await bot.edit_forum_topic(chat_id, thread_id, name=default_name)
     ```
     ensuring the visual forum tab in Telegram Desktop updates immediately away from `"New Topic"`.
  4. Register `PENDING_TITLE_RENAME` in `PendingActionTracker` for `(chat_id, thread_id)` with a 5-minute TTL.
  5. Deliver a welcome greeting containing an interactive `ForceReply(selective=True)` prompt:
     `"🏷️ Topik baru terdeteksi dengan judul default. Balas pesan ini untuk memberikan judul khusus untuk sesi topik ini."`
  6. When the user replies, `MessageIntake.handle_message` intercepts the response, updates the database, calls `sync_topic_title` to update Telegram, and confirms to the user without invoking the LLM.

### 2. Active Guidance Barrier in Threaded Root
- In `src/handlers/messages.py:message_router`, replace the silent drop for non-command messages in Threaded Root (`(has_topics_enabled or is_forum) and thread_id == 0`) with the **Active Guidance Barrier**:
  1. Check an in-memory debouncer keyed by `(chat_id, user_id)` with a 30-second sliding window.
  2. If the user has not received guidance within the window, deliver a friendly orientation notice:
     ```text
     💡 Anda berada di tab Overview / All (Root).
     Untuk mulai berinteraksi dengan asisten, silakan buka salah satu Topik yang ada atau buat topik baru dengan /new [judul].
     ```
  3. Include an inline keyboard button `[🚀 Buat Topik Baru]` triggering a callback or linking to `/new`.
  4. Strictly reject executing agent turns, reactions (`⚡`), or status bubbles in `thread_id == 0`.

### 3. Opportunistic Placeholder Reconciliation
- In `src/handlers/topics.py:topic_created_handler`:
  1. If an existing database record is found for `(chat_id, thread_id)`:
     - Check if `existing.get("topic_name") in [f"Topic-{thread_id}", "General"]` (placeholder assigned during out-of-order message delivery).
     - If it matches a placeholder and `raw_name` contains an authentic user title (`not is_bot_command_name(raw_name)` and `raw_name.lower() not in ["new topic", ""]`):
       - Update `topic_name` in SQLite with `raw_name`.
       - Suppress sending a duplicate welcome greeting if messages have already been sent in this topic.
     - If the existing record already has an authentic title, skip processing cleanly.

### 4. Command Alias Normalization & Root Rename Guard
- Register `/tittle` as a first-class alias for `commands.title_handler` in `src/bot.py` and append `"tittle"` to `BOT_COMMAND_ALIASES` in `src/handlers/topics.py`.
- In `src/handlers/commands.py:title_handler`:
  - Inspect `thread_id`. If `thread_id == 0` and Threaded Mode is active:
    - Reject the rename request immediately:
      `"⚠️ Tab 'All' (Root) tidak dapat diubah namanya. Silakan jalankan /title <nama> di dalam tab topik yang bersangkutan."`
    - Do not register `PENDING_TITLE_RENAME` for thread 0.

### 5. Resilient Runtime Capability Introspection
- Standardize bot capability checks across `bot.py`, `commands.py`, and `messages.py` using a resilient helper:
  ```python
  def is_threaded_mode(bot: Any, chat: Any) -> bool:
      has_topics = getattr(bot, "has_topics_enabled", False)
      if not has_topics and hasattr(bot, "bot"):
          has_topics = getattr(bot.bot, "has_topics_enabled", False)
      is_forum = getattr(chat, "is_forum", False) if chat else False
      return bool(has_topics or is_forum)
  ```

---

## Consequences

### Positive
- **Visual Desktop Parity**: Topics created from Telegram Desktop no longer remain stuck as `"New Topic"`, synchronizing immediately to the Target Project session name and offering seamless inline renaming.
- **Root Stream Clarity**: Users typing in the "All" tab receive instant orientation with actionable navigation rather than silence.
- **Race Condition Immunity**: Out-of-order delivery between initial prompts and forum creation updates preserves user-chosen titles instead of locking to `Topic-<id>`.
- **Zero Prompt Leakage**: Typo `/tittle` commands execute administrative topic synchronization rather than burning LLM tokens.
- **Production Threaded DM Integrity**: Bot capability checks accurately detect Threaded Mode on real Telegram instances.

### Negative
- **Outbound Telegram API Overhead**: Active guidance messages and proactive title synchronization introduce additional Telegram Bot API calls, managed through debouncing and rate-limit retry handlers.
