# Spec: Threaded Root Ingestion Barrier and Topic Greeting Filter

Domain: threaded-root-ingestion-barrier
Status: ready-for-agent

## Context & Motivation
With the rollout of Telegram Threaded Mode for 1-on-1 Bot DMs (ADR-0009) and Forum Supergroups, users interact with `agy-telemote` across isolated Topic tabs. However, the Telegram client maintains an "All" or overview tab representing the topic-less root container (`thread_id = 0` / `message_thread_id = None`).

Empirical investigation into recent user sessions revealed critical operational defects in this interaction model:
1. **Unintended Prompt Ingestion in Root**: When a user typed a prompt from the "All" view, Telegram's client automatically spawned a new forum topic (`forum_topic_created`) while simultaneously transmitting the message with `message_thread_id = None`. In `src/handlers/messages.py`, the fallback `thread_id = msg.message_thread_id or 0` registered `thread_id = 0` as a `"General"` topic, set a `⚡` reaction, delivered a `🤔 Thinking...` status bubble, and spawned a full Subprocess Runner turn in the root overview stream.
2. **Topic Proliferation via Command Messages**: When attempting to cancel or control the runaway root turn, users typed `/stop` into the "All" view. The Telegram client treated this text as a request to create a new topic named `'/stop'`. The `topic_created_handler` in `src/handlers/topics.py` indiscriminately greeted every new topic with the `🤖 Antigravity Telemote ... Status: 🟢 Ready` template, resulting in confusing phantom command topics.
3. **Session Disconnection**: The legitimate newly created topic remained stranded with only a welcome greeting, while the actual user prompt was consumed in the root thread 0.

To permanently resolve these defects, this specification formalizes the architecture defined in **ADR-0015**:
- Establishing the **Topic Ingestion Barrier** in `src/handlers/messages.py`: Intercepting non-command messages when Threaded Mode is active and rejecting execution if the message originates from the **Threaded Root**, while preserving flat 1-on-1 DM fallback when Threaded Mode is disabled.
- Preserving **Root Command Availability**: Ensuring administrative inspection and session creation commands (`/start`, `/help`, `/new`, `/status`, `/quota`, `/switch`) remain fully functional from Threaded Root.
- Implementing the **Topic Greeting Filter** in `src/handlers/topics.py`: Sanitizing forum topic names and suppressing automated template greetings for topics created with names matching Telegram slash commands.

---

## Requirements
### Requirement: Topic Ingestion Barrier in Threaded Root
The `message_router` handler in `src/handlers/messages.py` MUST intercept non-command incoming messages ONLY when Threaded Mode is active in a Forum Supergroup (`is_threaded_mode(bot, chat) == True` where `chat.is_forum == True`) and the message originates from the Threaded Root (`message_thread_id is None` or `thread_id == 0`). In 1-on-1 Direct Messages (`chat.type == "private"` or `not chat.is_forum`), the Topic Ingestion Barrier and Active Guidance Barrier MUST be completely deactivated (`is_threaded_mode` evaluates to `False`). All incoming messages in 1-on-1 DMs without `message_thread_id` (or with `thread_id == 0`) MUST be processed immediately in Flat Mode without interception, without active guidance orientation notices, without dead-end inline buttons, and without status bubble suppression.

#### Scenario: [BARRIER-01] Non-command message in Forum Supergroup Threaded Root triggers active guidance notice and inline button without turn execution
- GIVEN a gateway instance connected to a Telegram Forum Supergroup (`chat.is_forum = True`, `is_threaded_mode(bot, chat) == True`)
- AND an incoming non-command text message `"Refactor the database migrations"` from an authorized user in the Supergroup Threaded Root overview stream (`message_thread_id = None` or `thread_id == 0`)
- AND no orientation notice has been delivered to `(chat_id, user_id)` within the last 30 seconds
- WHEN `message_router(update, context)` executes
- THEN an orientation notice explaining the Threaded Root container and guiding the user to topics or `/new` MUST be delivered to the supergroup overview stream
- AND the delivered message MUST include an inline keyboard button `[🚀 Buat Topik Baru]` for topic navigation
- AND the debounce tracker MUST record the timestamp for `(chat_id, user_id)`
- AND `set_reaction` MUST NOT be called with `"⚡"` for this message
- AND status bubbles (`"🤔 Thinking..."`) MUST NOT be delivered
- AND `db.save_topic` MUST NOT be invoked for `thread_id = 0`
- AND `MessageIntake.handle_message` MUST NOT be invoked (no agent turn executed).

#### Scenario: [BARRIER-02] Flat 1-on-1 DM mode directly routes non-command message to thread 0 without barrier or guidance interception
- GIVEN a gateway instance interacting in a 1-on-1 Direct Message (`chat.type == "private"`, `is_forum = False`)
- AND the bot instance has `has_topics_enabled = True` configured in Telegram BotFather metadata
- AND an incoming non-command prompt `"Run full test suite"` from an authorized user with `message_thread_id = None`
- WHEN `message_router(update, context)` executes
- THEN `is_threaded_mode(bot, update.effective_chat)` MUST evaluate to `False`
- AND the Active Guidance Barrier MUST NOT intercept the message or deliver orientation notices
- AND `set_reaction` MUST be called with emoji `"⚡"` on `msg.message_id`
- AND `db.get_topic` / `db.save_topic` MUST be invoked with `thread_id = 0` (name `"General"`) if not yet registered
- AND `MessageIntake.handle_message` MUST be invoked immediately to process and dispatch the turn to `topic_queue`.

#### Scenario: [BARRIER-03] Dedicated topic dispatch: Non-command message with message_thread_id > 0 is routed to its topic queue
- GIVEN a gateway instance with Threaded Mode active (`has_topics_enabled = True`)
- AND an incoming text message `"Add schema migration"` from an authorized user
- AND the message has `message_thread_id = 42` (a dedicated forum topic)
- WHEN `message_router(update, context)` executes
- THEN `set_reaction` MUST be called with emoji `"⚡"` on `msg.message_id`
- AND `db.get_topic` / `db.save_topic` MUST be invoked with `thread_id = 42`
- AND `MessageIntake.handle_message` MUST be invoked with the message and bot instance.

#### Scenario: [ERR-BARRIER-01] Exception isolation: Bot introspection failure fails open or safe
- GIVEN an incoming update where `context.bot` raises an unexpected exception or lacks standard attributes during capability inspection
- AND `update.effective_chat` is present but has no `is_forum` attribute
- WHEN `message_router(update, context)` evaluates whether Threaded Mode is active
- THEN the guard MUST resolve safely using defensive defaults (`getattr(context.bot, "has_topics_enabled", False)` returning `False`)
- AND the router MUST NOT crash with an uncaught `AttributeError` or unhandled exception.

#### Scenario: [EDGE-BARRIER-01] Media group / album debouncer in Threaded Root is ignored and does not leak tasks
- GIVEN a gateway instance with Threaded Mode active (`has_topics_enabled = True`)
- AND an authorized user sends 3 photo messages sharing a `media_group_id = "album_root_999"` to the Threaded Root (`message_thread_id = None`)
- WHEN each photo update passes through `message_router(update, context)`
- THEN all 3 updates MUST be dropped silently by the Topic Ingestion Barrier
- AND `MessageIntake.handle_message` MUST NOT be invoked
- AND `MessageIntake.album_debouncer` MUST NOT create any buffer or spawn asynchronous flush tasks for `"album_root_999"`.

#### Scenario: [EDGE-BARRIER-02] Concurrency & out-of-order delivery: Dedicated topic message arriving before forum_topic_created status update
- GIVEN a gateway instance with Threaded Mode active (`has_topics_enabled = True` on `context.bot`)
- AND an incoming text message `"Refactor telemetry pipeline"` with `message_thread_id = 105`
- AND the `FORUM_TOPIC_CREATED` status update for `thread_id = 105` has NOT yet been delivered by Telegram
- WHEN `message_router(update, context)` executes
- THEN the Topic Ingestion Barrier MUST NOT drop the message (since `message_thread_id = 105 > 0`)
- AND `set_reaction` MUST be called with emoji `"⚡"` on `msg.message_id`
- AND `db.save_topic` MUST auto-register the topic with fallback title `"Topic-105"`
- AND `MessageIntake.handle_message` MUST be invoked to process and dispatch the turn to `topic_queue`.

#### Scenario: [ERR-BARRIER-02] Schema validation: Message with explicit integer zero message_thread_id in Threaded Mode is dropped cleanly
- GIVEN a gateway instance with Threaded Mode active (`has_topics_enabled = True` or `effective_chat.is_forum = True`)
- AND an incoming update where `update.message.message_thread_id = 0` (explicit integer zero rather than None)
- AND the message contains non-command text `"Query account quota"`
- WHEN `message_router(update, context)` evaluates the message
- THEN the Topic Ingestion Barrier MUST treat `thread_id == 0` as originating from Threaded Root
- AND the message MUST be dropped cleanly without calling `set_reaction` or creating turns.

#### Scenario: [ERR-BARRIER-03] Delivery failure of active guidance notice logs warning without crashing message_router
- GIVEN a gateway instance with Threaded Mode active (`is_threaded_mode(bot, chat) == True`)
- AND an incoming non-command text message in Threaded Root outside the 30-second debounce window
- AND delivering the orientation notice raises a `telegram.error.NetworkError("Connection reset")` or `TimedOut`
- WHEN `message_router(update, context)` executes
- THEN the network exception MUST be caught cleanly within the handler
- AND a warning log MUST be recorded with failure details
- AND the handler MUST terminate cleanly without raising unhandled exceptions or triggering agent turns.

#### Scenario: [EDGE-BARRIER-03] Rapid consecutive messages in Threaded Root within 30s debounce window are silently dropped
- GIVEN a gateway instance with Threaded Mode active (`is_threaded_mode(bot, chat) == True`)
- AND an authorized user in Threaded Root who received an active guidance orientation notice within the last 30 seconds
- AND an incoming second non-command text message `"Another quick instruction"` from the same user in Threaded Root (`message_thread_id = None`)
- WHEN `message_router(update, context)` executes
- THEN the message MUST be dropped silently without delivering a second guidance notice
- AND `set_reaction` MUST NOT be called
- AND no status bubble or Turn execution MUST be initiated.

#### Scenario: [EDGE-BARRIER-04] Debounce window expiration after 30s re-enables active guidance notice
- GIVEN an authorized user in Threaded Root who received an active guidance notice 31 seconds ago (outside the 30-second window)
- AND the user sends a new non-command text message in Threaded Root (`message_thread_id = None`)
- WHEN `message_router(update, context)` executes
- THEN the gateway MUST deliver a fresh active guidance notice with inline button
- AND the debounce tracker MUST update the timestamp for `(chat_id, user_id)`
- AND agent turn execution MUST remain strictly barred.

#### Scenario: [EDGE-BARRIER-05] 1-on-1 DM incoming voice note, photo, or document bypasses barrier and executes immediately
- GIVEN a 1-on-1 private Direct Message chat (`chat.type == "private"`, `is_forum = False`)
- AND an authorized user sends an audio voice note or document attachment without `message_thread_id`
- WHEN `message_router(update, context)` processes the update
- THEN the update MUST NOT be intercepted by the Topic Ingestion Barrier
- AND `set_reaction` MUST be called with emoji `"⚡"`
- AND the media attachment MUST be forwarded to `MessageIntake.handle_message` for transcription and turn dispatch.

#### Scenario: [ERR-BARRIER-04] Corrupted chat object in message router defaults safely to Flat Mode processing
- GIVEN an update where `update.effective_chat` raises an unexpected exception or lacks standard attributes during chat type inspection
- AND the message contains valid user prompt text
- WHEN `message_router(update, context)` executes
- THEN the barrier guard MUST fail safe to non-threaded mode (`is_threaded_mode == False`)
- AND the router MUST NOT raise an uncaught exception
- AND the message MUST be processed under `thread_id = 0` without dropping.

### Requirement: Root Command Availability
The gateway MUST preserve full administrative command execution when commands are invoked from the Threaded Root (`thread_id == 0` or `message_thread_id = None`).
1. Administrative inspection and session navigation commands (`/start`, `/help`, `/new`, `/status`, `/quota`, `/switch`) MUST remain registered and accessible from the Threaded Root.
2. The Topic Ingestion Barrier in `message_router` strictly filters fallback non-command updates (`filters.TEXT`, `filters.VOICE`, `filters.PHOTO`, `filters.Document.ALL`) and MUST NOT impede or intercept updates matched by `CommandHandler` or `DirectiveCommandHandler`.
3. Standard authentication checks (`src.auth: check_auth`) MUST be enforced on all root commands before execution.

#### Scenario: [CMD-01] Administrative command (/status) executed in Threaded Root executes and replies to user
- GIVEN a gateway instance with Threaded Mode active (`has_topics_enabled = True`)
- AND an authorized user sends `/status` in the Threaded Root (`message_thread_id = None`)
- WHEN the Telegram application processes the update via `CommandHandler("status", commands.status_handler)`
- THEN `status_handler` MUST execute successfully
- AND `update.message.reply_text` (or `presentation.deliver_text`) MUST be invoked with system status, active session info, and Target Project details
- AND the Topic Ingestion Barrier MUST NOT intercept or drop the command update.

#### Scenario: [CMD-02] Session creation command (/new) executed in Threaded Root creates new forum topic
- GIVEN a gateway instance with Threaded Mode active (`has_topics_enabled = True`)
- AND an authorized user sends `/new Feature Branch Refactor` in the Threaded Root (`message_thread_id = None`)
- WHEN `commands.new_handler` processes the update
- THEN `context.bot.create_forum_topic` MUST be invoked with `name="Feature Branch Refactor"`
- AND a new topic record MUST be registered in `db.save_topic` with the newly assigned `message_thread_id`
- AND the bot MUST send confirmation to the user without dropping the command.

#### Scenario: [ERR-CMD-01] Unauthorized user command in Threaded Root rejected by check_auth
- GIVEN a gateway instance with `config.TELEGRAM_ALLOWED_USERS = {12345}`
- AND an unauthorized user with `user_id = 99999` sends `/status` in the Threaded Root
- WHEN `commands.status_handler(update, context)` is invoked
- THEN `check_auth(update)` MUST return `False`
- AND the handler MUST return immediately without replying or disclosing system information.

#### Scenario: [EDGE-CMD-01] Command with bot mention suffix and whitespace in Threaded Root executed cleanly without dropping
- GIVEN a gateway instance with Threaded Mode active (`has_topics_enabled = True`) and bot username `"AntigravityBot"`
- AND an authorized user sends `"  /status@AntigravityBot  "` in the Threaded Root (`message_thread_id = None`)
- WHEN the Telegram application processes the update via `CommandHandler("status", commands.status_handler)`
- THEN `commands.status_handler` MUST be invoked
- AND the Topic Ingestion Barrier MUST NOT intercept or drop the command
- AND `safe_reply` MUST deliver the system status reply to the user in the Threaded Root.

#### Scenario: [EDGE-CMD-02] Turn cancellation (/stop) in Threaded Root executes safely without active turns
- GIVEN a gateway instance with Threaded Mode active (`has_topics_enabled = True`)
- AND an authorized user sends `/stop` in the Threaded Root (`message_thread_id = None`) where no turns can run
- WHEN `commands.stop_handler(update, context)` executes
- THEN `topic_queue.is_active(0, chat_id=chat_id)` MUST evaluate to `False`
- AND `safe_reply` MUST reply with `"ℹ️ No active Turn is currently running."`
- AND the handler MUST terminate cleanly without errors.

#### Scenario: [ERR-CMD-02] Telegram API failure during topic creation in Threaded Root handled gracefully
- GIVEN a gateway instance with Threaded Mode active (`has_topics_enabled = True`)
- AND an authorized user invokes `/new Invalid Topic Name` in the Threaded Root (`message_thread_id = None`)
- AND `context.bot.create_forum_topic` raises a `telegram.error.BadRequest("TOPIC_NAME_INVALID")`
- WHEN `commands.new_handler(update, context)` executes
- THEN the exception MUST be caught cleanly within `new_handler`
- AND `safe_reply` MUST notify the user with an actionable error message
- AND no invalid topic record MUST be registered in `db.save_topic`.

### Requirement: Topic Greeting Command Filter
The `topic_created_handler` in `src/handlers/topics.py` MUST inspect the sanitized name of newly created forum topics (`forum_topic_created`) and filter automated greetings for slash commands.
1. When a `FORUM_TOPIC_CREATED` event occurs, the handler MUST extract and sanitize `raw_name` from `update.message.forum_topic_created.name` (stripping leading and trailing whitespace).
2. The handler MUST evaluate whether `raw_name` starts with `/` or matches any known bot command alias (e.g. `/stop`, `stop`, `/new`, `new`, `/clear`, `clear`, `/start`, `start`, `/help`, `help`, `/status`, `status`, `/effort`, `effort`, `/quota`, `quota`, `/switch`, `switch`, `/model`, `model`, `/delete`, `delete`, `/title`, `title`, `/plan`, `plan`, `/boost`, `boost`, `/goal`, `goal`, `/grill_me`, `grill_me`, `/grill-me`, `grill-me`, `/teamwork`, `teamwork`, `/learn`, `learn`).
3. If `raw_name` matches a command:
   - The topic MUST be registered in the SQLite database via `db.save_topic` to maintain consistency for subsequent messages.
   - The automated template greeting (`🤖 *Antigravity Telemote* ... Status: 🟢 Ready`) MUST be suppressed (i.e. `deliver_text` MUST NOT be called).
4. If `raw_name` is a regular non-command topic title:
   - The topic MUST be registered in the SQLite database via `db.save_topic`.
   - The automated template greeting MUST be delivered to the newly created topic via `deliver_text(context.bot, chat_id, thread_id, msg)`.
5. Delivery Resilience:
   - Any network error or Telegram API failure during greeting delivery MUST be caught and logged as a warning without crashing the handler.

#### Scenario: [GREET-01] Regular topic title triggers standard template greeting
- GIVEN an authorized user creates a native forum topic named `"Refactor Auth Service"`
- AND the update contains `update.message.forum_topic_created.name = "Refactor Auth Service"`
- WHEN `topic_created_handler(update, context)` executes
- THEN `db.save_topic` MUST be invoked with `topic_name = "Refactor Auth Service"`
- AND `deliver_text` (or `context.bot.send_message`) MUST be called in the new thread
- AND the sent message MUST contain the template greeting with Target Project, Path, Model, and `Status: 🟢 Ready`.

#### Scenario: [GREET-02] Topic title starting with slash command suppresses template greeting
- GIVEN an authorized user inadvertently types `/stop` in the Telegram "All" view, creating a forum topic with `forum_topic_created.name = "/stop"`
- WHEN `topic_created_handler(update, context)` executes
- THEN `db.save_topic` MUST be invoked to record thread metadata
- AND `deliver_text` MUST NOT be called
- AND no greeting message MUST be sent to the new topic.

#### Scenario: [EDGE-GREET-01] Topic title with leading whitespace before slash command is sanitized and suppressed
- GIVEN an update where `update.message.forum_topic_created.name = "   /help   "`
- WHEN `topic_created_handler(update, context)` sanitizes the topic title
- THEN the sanitized title `"/help"` MUST be identified as a slash command
- AND `deliver_text` MUST NOT be called
- AND no greeting message MUST be sent to the thread.

#### Scenario: [ERR-GREET-01] Delivery failure of greeting logs warning without crashing handler
- GIVEN an authorized user creates a valid forum topic named `"Data Migration"`
- AND `deliver_text(context.bot, chat_id, thread_id, ...)` raises a `telegram.error.NetworkError("Connection timed out")`
- WHEN `topic_created_handler(update, context)` attempts greeting delivery
- THEN the exception MUST be caught within the handler's try/except block
- AND a warning MUST be logged with `logger.warning(...)`
- AND the handler MUST terminate cleanly without propagating the exception to the global error handler.

#### Scenario: [EDGE-GREET-02] Empty or whitespace-only topic name defaults to Target Project session title
- GIVEN an update where `update.message.forum_topic_created.name = "   "` (or empty string)
- WHEN `topic_created_handler(update, context)` executes
- THEN `raw_name` MUST be sanitized to empty string `""`
- AND `topic_name` MUST fall back to `f"{config.PROJECT_DIR.name} (New Session)"`
- AND `db.save_topic` MUST register the topic with this default title
- AND `deliver_text` MUST be called to welcome the user using the fallback title.

#### Scenario: [EDGE-GREET-03] Idempotency & duplicate event handling: Duplicate forum_topic_created event suppresses duplicate greeting
- GIVEN a topic with `thread_id = 77` already registered in `db.save_topic` (e.g. by `/new` command or previous event)
- AND a duplicate `FORUM_TOPIC_CREATED` update arrives for `thread_id = 77` with `name = "Auth Service"`
- WHEN `topic_created_handler(update, context)` executes
- THEN `db.get_topic(chat_id, 77)` MUST detect the existing topic
- AND the handler MUST return immediately without calling `deliver_text`
- AND no duplicate welcome message MUST be sent to the thread.

#### Scenario: [ERR-GREET-02] Unauthorized user creating forum topic is ignored
- GIVEN a gateway configured with `config.TELEGRAM_ALLOWED_USERS = {12345}`
- AND an unauthorized user (`user_id = 99999`) creates a forum topic in a supergroup
- WHEN `topic_created_handler(update, context)` executes
- THEN `check_auth(update)` MUST return `False`
- AND the handler MUST return immediately without registering the topic in `db.save_topic`
- AND `deliver_text` MUST NOT be called.

### Requirement: Default Desktop Topic Remediation and Visual Tab Synchronization
The `topic_created_handler` in `src/handlers/topics.py` and `MessageIntake.handle_message` in `src/intake.py` MUST remediate default placeholder topic names generated by Telegram Desktop clients (e.g. `"New Topic"`, `"Topik Baru"`, or empty/whitespace titles) and synchronize the visual forum tab:
1. When `topic_created_handler` receives a `FORUM_TOPIC_CREATED` event where `raw_name.lower() in ["new topic", "topik baru", ""]` (or whitespace-only):
   - The handler MUST assign the canonical initial topic title: `default_name = truncate_topic_title(f"{config.PROJECT_DIR.name} (New Session)")`.
   - The handler MUST persist `default_name` to SQLite `.gateway/state.db` via `db.save_topic`.
   - The handler MUST proactively invoke the Telegram Bot API `context.bot.edit_forum_topic(chat_id=chat_id, message_thread_id=thread_id, name=default_name)` (or via `sync_topic_title`) to immediately rename the visual forum tab in Telegram Desktop.
   - The handler MUST register `PENDING_TITLE_RENAME` in `PendingActionTracker` for `(chat_id, thread_id)` with a 5-minute TTL.
   - The handler MUST deliver a welcome greeting containing an interactive `ForceReply(selective=True)` prompt asking the user for a custom title: `"🏷️ Topik baru terdeteksi dengan judul default. Balas pesan ini untuk memberikan judul khusus untuk sesi topik ini."`.
2. When the user replies to the `ForceReply` prompt:
   - `MessageIntake.handle_message` MUST intercept the response before prompt assembly.
   - If the user-provided reply is empty or whitespace-only after sanitization, the intake handler MUST prompt the user for a valid non-empty title without consuming `PENDING_TITLE_RENAME` or updating database/Telegram tabs, and without executing an agent turn.
   - If the user-provided reply is non-empty, the intake handler MUST consume `PENDING_TITLE_RENAME` via `action_tracker.consume_pending(chat_id, thread_id)`.
   - The intake handler MUST sanitize and truncate the user-provided title.
   - The intake handler MUST invoke `sync_topic_title(chat_id, thread_id, sanitized_title, bot)` to update both the SQLite database and the Telegram visual forum tab.
   - The intake handler MUST deliver a confirmation reply to the user without invoking the Subprocess Runner or consuming LLM token quota.
3. If `PENDING_TITLE_RENAME` has expired (5-minute TTL elapsed), incoming messages in that thread MUST fall through to standard prompt processing and turn execution.
4. If `sync_topic_title` encounters a Telegram API rate limit (`RetryAfter`) during ForceReply title synchronization, the SQLite topic record MUST still be updated, and a notice informing the user of the temporary delay MUST be delivered without crashing.

#### Scenario: [DESKTOP-01] Native topic created with "New Topic" name is proactively renamed in Telegram and triggers ForceReply
- GIVEN an authorized user creates a native forum topic in Telegram Desktop with default title `"New Topic"`
- AND the update contains `forum_topic_created` with `name = "New Topic"` and `message_thread_id = 55`
- WHEN `topic_created_handler(update, context)` executes
- THEN `db.save_topic` MUST be invoked with `topic_name = f"{config.PROJECT_DIR.name} (New Session)"`
- AND `context.bot.edit_forum_topic` MUST be called to proactively update the Telegram visual forum tab to `f"{config.PROJECT_DIR.name} (New Session)"`
- AND `PendingActionTracker.set_pending` MUST register `PENDING_TITLE_RENAME` for `(chat_id, 55)`
- AND `deliver_text` MUST deliver a welcome greeting with a `ForceReply(selective=True)` prompt requesting a custom session title.

#### Scenario: [DESKTOP-02] User reply to ForceReply updates both SQLite and Telegram visual topic tab via sync_topic_title
- GIVEN an active topic with `thread_id = 55` having `PENDING_TITLE_RENAME` registered in `action_tracker`
- AND an incoming user text message `"API Refactoring Sprint"` replying in thread 55
- WHEN `MessageIntake.handle_message(msg, bot)` executes
- THEN `action_tracker.consume_pending(chat_id, 55)` MUST consume the pending rename state
- AND `sync_topic_title` MUST be called with `chat_id`, `thread_id = 55`, `title = "API Refactoring Sprint"`, and the bot instance
- AND the topic name in SQLite MUST be updated to `"API Refactoring Sprint"`
- AND `context.bot.edit_forum_topic` MUST update the Telegram visual forum tab
- AND a confirmation message MUST be sent to the user
- AND no Subprocess Runner Turn or LLM inference MUST be triggered.

#### Scenario: [ERR-DESKTOP-01] Telegram API error during proactive edit_forum_topic is handled gracefully with retry or error log without crashing
- GIVEN an authorized user creates a native forum topic with default name `"New Topic"`
- AND `context.bot.edit_forum_topic` raises a `TelegramError`, `TimedOut`, or `NetworkError` during proactive renaming
- WHEN `topic_created_handler(update, context)` executes
- THEN the exception MUST be caught cleanly within the handler
- AND a warning or error log MUST be recorded with failure details
- AND `db.save_topic` MUST still persist the topic record in SQLite
- AND the welcome greeting with `ForceReply` prompt MUST still be delivered to the thread without crashing.

#### Scenario: [ERR-DESKTOP-02] Telegram rate-limit (RetryAfter) during ForceReply sync updates SQLite and notifies user of tab sync delay
- GIVEN an active topic with `thread_id = 55` having `PENDING_TITLE_RENAME` registered in `action_tracker`
- AND the user replies to the ForceReply prompt with `"Performance Profiling Sprint"`
- AND Telegram API raises `telegram.error.RetryAfter(retry_after=12)` during `edit_forum_topic`
- WHEN `MessageIntake.handle_message(msg, bot)` processes the reply via `sync_topic_title`
- THEN the topic name in SQLite MUST still be successfully updated to `"Performance Profiling Sprint"`
- AND a notice advising the user of the temporary 12s Telegram rate limit MUST be delivered
- AND no agent turn or LLM inference MUST be executed.

#### Scenario: [EDGE-DESKTOP-01] Topic created with empty or whitespace title triggers remediation
- GIVEN an update where `update.message.forum_topic_created.name` contains only whitespace `"   "` or localized variant `"Topik Baru"`
- WHEN `topic_created_handler(update, context)` executes
- THEN the raw name MUST be sanitized and identified as a default placeholder title
- AND `topic_name` MUST be assigned `f"{config.PROJECT_DIR.name} (New Session)"`
- AND `context.bot.edit_forum_topic` MUST be called to synchronize the Telegram visual tab
- AND `PendingActionTracker.set_pending` MUST register `PENDING_TITLE_RENAME` for the thread
- AND `deliver_text` MUST send the welcome greeting with `ForceReply` prompt.

#### Scenario: [EDGE-DESKTOP-02] User reply to ForceReply with empty or whitespace title re-prompts without consuming pending rename
- GIVEN an active topic with `thread_id = 55` having `PENDING_TITLE_RENAME` registered in `action_tracker`
- AND the user replies to the `ForceReply` prompt with whitespace-only text `"   "`
- WHEN `MessageIntake.handle_message(msg, bot)` executes
- THEN `action_tracker.consume_pending` MUST NOT consume the pending rename state
- AND a prompt asking for a valid non-empty title MUST be delivered to the thread
- AND `sync_topic_title` MUST NOT update the database or Telegram tab with an empty name
- AND no LLM turn MUST be executed.

#### Scenario: [EDGE-DESKTOP-03] Expired PENDING_TITLE_RENAME action falls through to standard message intake
- GIVEN a topic where `PENDING_TITLE_RENAME` was registered over 5 minutes ago (TTL expired)
- AND the user sends a text message `"Can we run the benchmarks now?"`
- WHEN `MessageIntake.handle_message(msg, bot)` executes
- THEN `action_tracker.get_pending(chat_id, thread_id)` MUST evaluate to `None` (action expired)
- AND the message MUST be processed as a standard user prompt and dispatched to `topic_queue`
- AND the topic title MUST NOT be altered.

### Requirement: Opportunistic Placeholder Reconciliation
The `topic_created_handler` in `src/handlers/topics.py` MUST reconcile auto-registered placeholder topic records (`Topic-<id>` or `"General"`) created during out-of-order message delivery races when the legitimate `FORUM_TOPIC_CREATED` event subsequently arrives:
1. If an existing database record is found in `db.get_topic(chat_id, thread_id)`:
   - The handler MUST inspect whether `existing.get("topic_name") in [f"Topic-{thread_id}", "General"]`.
   - If the existing record matches a placeholder and `raw_name` contains an authentic user-specified title (`not is_bot_command_name(raw_name)` and `raw_name.lower() not in ["new topic", "topik baru", ""]`):
     - The handler MUST update `topic_name` in SQLite with `raw_name` via `db.update_topic_name(chat_id, thread_id, raw_name)` or `db.save_topic`.
     - The handler MUST suppress sending a duplicate welcome template greeting to prevent interrupting the active discussion.
   - If `raw_name` matches a bot command alias (e.g. `/stop`, `stop`) or default desktop placeholder (`"New Topic"`, `"Topik Baru"`), the handler MUST NOT overwrite the auto-registered placeholder with the command or placeholder name, and greetings MUST remain suppressed.
   - If the existing record already has an authentic title (does not match a placeholder), the handler MUST skip processing cleanly without modifying the title or sending duplicate greetings.
2. If `thread_id` is missing or invalid (`thread_id <= 0`), the handler MUST return immediately without modifying database records.
3. Any database exception encountered during placeholder reconciliation MUST be caught and logged as an error without crashing the handler.

#### Scenario: [RECON-01] Late-arriving forum_topic_created updates placeholder Topic-<id> to authentic title
- GIVEN a topic where an initial prompt message arrived out-of-order and auto-registered `thread_id = 88` in SQLite with placeholder name `"Topic-88"`
- AND the subsequent `FORUM_TOPIC_CREATED` update arrives with authentic user title `"Database Migration Engine"`
- WHEN `topic_created_handler(update, context)` executes
- THEN `db.get_topic(chat_id, 88)` MUST detect the placeholder name `"Topic-88"`
- AND `db.update_topic_name` (or `db.save_topic`) MUST update the database record to `topic_name = "Database Migration Engine"`
- AND `deliver_text` MUST NOT send a duplicate welcome greeting to the thread.

#### Scenario: [RECON-02] Duplicate forum_topic_created for already-named topic is skipped without altering title
- GIVEN a topic with `thread_id = 88` already registered in SQLite with authentic title `"Authentication Service"`
- AND a duplicate `FORUM_TOPIC_CREATED` update arrives for `thread_id = 88` with name `"Authentication Service"`
- WHEN `topic_created_handler(update, context)` executes
- THEN `db.get_topic(chat_id, 88)` MUST detect the existing authentic title
- AND the handler MUST return immediately without updating the database
- AND no duplicate greeting message MUST be sent.

#### Scenario: [ERR-RECON-01] Database error during placeholder reconciliation logs error without crashing handler
- GIVEN a topic with `thread_id = 88` registered with placeholder name `"Topic-88"`
- AND an authentic `FORUM_TOPIC_CREATED` update arrives with name `"Search Indexing"`
- AND the database write operation raises an unexpected database or SQLite operational exception
- WHEN `topic_created_handler(update, context)` executes
- THEN the exception MUST be caught cleanly within the handler
- AND an error log MUST be recorded with failure details
- AND the handler MUST terminate cleanly without crashing or bubbling uncaught exceptions.

#### Scenario: [EDGE-RECON-01] Late-arriving forum_topic_created with slash command or default desktop title does not overwrite placeholder
- GIVEN a topic with `thread_id = 92` auto-registered in SQLite with placeholder name `"Topic-92"`
- AND a late-arriving `FORUM_TOPIC_CREATED` event arrives with `name = "/stop"` (or `"New Topic"`)
- WHEN `topic_created_handler(update, context)` executes
- THEN the handler MUST recognize that `name` is a bot command alias or default desktop placeholder
- AND `db.save_topic` / `db.update_topic_name` MUST NOT overwrite the topic name with the command string
- AND template welcome greetings MUST remain suppressed.

#### Scenario: [EDGE-RECON-02] Late-arriving forum_topic_created with thread_id <= 0 or missing thread identifier is dropped safely
- GIVEN an update where `update.message.message_thread_id = None` and `update.message.message_id = 0` (or invalid ID)
- AND `update.message.forum_topic_created` is present
- WHEN `topic_created_handler(update, context)` executes
- THEN the handler MUST detect the invalid thread identifier
- AND the handler MUST return immediately without performing database queries or sending messages.

### Requirement: Command Typo Normalization and Root Rename Rejection
The gateway MUST normalize common command typos for topic renaming and reject rename attempts initiated from Threaded Root:
1. `src/bot.py` MUST register `/tittle` as a first-class `CommandHandler` routing to `commands.title_handler`.
2. `src/handlers/topics.py` MUST include `"tittle"` in `BOT_COMMAND_ALIASES` to ensure topic names matching `/tittle` suppress automated template greetings.
3. In `src/handlers/commands.py:title_handler`, the handler MUST inspect `thread_id`:
   - If `thread_id == 0` and Threaded Mode is active (`is_threaded_mode(bot, chat) == True`):
     - The handler MUST reject the rename request immediately:
       `"⚠️ Tab 'All' (Root) tidak dapat diubah namanya. Silakan jalankan /title <nama> di dalam tab topik yang bersangkutan."`
     - The handler MUST NOT register `PENDING_TITLE_RENAME` in `PendingActionTracker` for `thread_id = 0`.
     - The handler MUST NOT call `sync_topic_title`.
     - The handler MUST return immediately.
   - If `thread_id > 0` (or `thread_id == 0` when Threaded Mode is NOT active, preserving flat mode single-session renaming):
     - If inline title arguments are provided:
       - The handler MUST sanitize the raw title (removing control characters).
       - The handler MUST truncate the title to 128 characters via `truncate_topic_title`.
       - If the resulting title is non-empty, the handler MUST invoke `sync_topic_title(chat_id, thread_id, sanitized_title, bot)`.
     - If invoked bare without arguments:
       - The handler MUST register `PENDING_TITLE_RENAME` in `PendingActionTracker` for `(chat_id, thread_id)` with a 5-minute TTL (idempotently refreshing if already present).
       - The handler MUST reply with `ForceReply(selective=True)` asking for the new title.
4. The handler MUST enforce authentication verification via `check_auth(update)` on `/tittle` identically to `/title`.
5. If `sync_topic_title` encounters a Telegram permission error (`Forbidden`), the local database update MUST be preserved, and the user informed that Telegram tab renaming failed due to insufficient bot permissions.

#### Scenario: [TYPO-01] Command /tittle with arguments renames topic via sync_topic_title identically to /title
- GIVEN an authorized user inside an active forum topic with `thread_id = 44`
- AND the user sends command `"/tittle Core Pipeline Refactor"`
- WHEN the Telegram application processes the update via `CommandHandler("tittle", commands.title_handler)`
- THEN `title_handler` MUST extract the argument `"Core Pipeline Refactor"`
- AND `sync_topic_title` MUST be called with `chat_id`, `thread_id = 44`, `title = "Core Pipeline Refactor"`, and bot
- AND the topic name in SQLite and Telegram visual forum tab MUST be updated
- AND a confirmation reply MUST be delivered to the user.

#### Scenario: [TYPO-02] Bare /tittle command registers PENDING_TITLE_RENAME and emits ForceReply
- GIVEN an authorized user inside an active forum topic with `thread_id = 44`
- AND the user sends bare command `"/tittle"` without arguments
- WHEN `title_handler(update, context)` executes
- THEN `PendingActionTracker.set_pending` MUST register `PENDING_TITLE_RENAME` for `(chat_id, 44)`
- AND `safe_reply` MUST send a prompt with `ForceReply(selective=True)` asking for the new title
- AND no database or Telegram API update MUST occur until the user replies.

#### Scenario: [ROOT-RENAME-01] Command /title or /tittle invoked in thread_id == 0 is rejected with explanatory message
- GIVEN a gateway instance with Threaded Mode active (`is_threaded_mode(bot, chat) == True`)
- AND an authorized user sends `"/title Infrastructure Upgrades"` (or `"/tittle"`) in Threaded Root (`thread_id == 0`)
- WHEN `title_handler(update, context)` executes
- THEN the handler MUST detect `thread_id == 0` under Threaded Mode
- AND `safe_reply` MUST deliver rejection notice `"⚠️ Tab 'All' (Root) tidak dapat diubah namanya. Silakan jalankan /title <nama> di dalam tab topik yang bersangkutan."`
- AND `PendingActionTracker.set_pending` MUST NOT register pending action for `thread_id = 0`
- AND `sync_topic_title` MUST NOT be invoked.

#### Scenario: [ERR-TYPO-01] Unauthorized user sending /tittle is rejected by check_auth
- GIVEN a gateway configured with `TELEGRAM_ALLOWED_USERS = {12345}`
- AND an unauthorized user with `user_id = 99999` sends `"/tittle Malicious Rename"`
- WHEN `title_handler(update, context)` executes
- THEN `check_auth(update)` MUST return `False`
- AND the handler MUST return immediately without replying or modifying any topic title.

#### Scenario: [ERR-TYPO-02] Command /tittle encountering Telegram Forbidden permission failure notifies user gracefully
- GIVEN an authorized user in an active forum topic with `thread_id = 44`
- AND the user sends `"/tittle Autonomous Agent Pipeline"`
- AND `sync_topic_title` encounters `telegram.error.Forbidden("Not enough rights to edit forum topic")`
- WHEN `title_handler(update, context)` processes the rename
- THEN the local SQLite database MUST still reflect the updated topic name
- AND `safe_reply` MUST notify the user that Telegram permissions were insufficient to rename the visual tab
- AND the handler MUST terminate cleanly without unhandled exceptions.

#### Scenario: [EDGE-TYPO-01] Command /tittle with excessive length and control characters sanitizes and truncates to 128 characters
- GIVEN an authorized user in an active forum topic with `thread_id = 44`
- AND the user sends `"/tittle " + "A" * 150 + "\x00\x07"`
- WHEN `title_handler(update, context)` executes
- THEN control characters MUST be stripped from the title
- AND the title MUST be truncated cleanly to 128 characters via `truncate_topic_title`
- AND `sync_topic_title` MUST be invoked with the sanitized, truncated title
- AND SQLite and Telegram visual forum tab MUST be updated with the sanitized title.

#### Scenario: [EDGE-TYPO-02] Duplicate bare /tittle command in same thread updates pending action idempotently
- GIVEN an authorized user in an active forum topic with `thread_id = 44`
- AND `PENDING_TITLE_RENAME` is already registered for `(chat_id, 44)`
- AND the user issues a second bare `"/tittle"` command
- WHEN `title_handler(update, context)` executes
- THEN `PendingActionTracker.set_pending` MUST idempotently refresh the pending rename state with a renewed 5-minute TTL
- AND `safe_reply` MUST re-send the `ForceReply` prompt without creating duplicate database records.

### Requirement: Resilient Runtime Capability Introspection
The `is_threaded_mode(bot, chat)` helper in `src/handlers/messages.py` MUST standardize capability detection across `src/handlers/messages.py`, `src/handlers/commands.py`, `src/handlers/topics.py`, and `src/bot.py`. The helper MUST inspect `getattr(chat, "is_forum", False)` on `chat` and return `True` ONLY if `chat` is present and `chat.is_forum is True`. If `chat.is_forum` is `False` or not present (including all 1-on-1 private chats where `chat.type == "private"`), the helper MUST strictly ignore `bot.has_topics_enabled` and `bot.bot.has_topics_enabled`, returning `False` (Flat Mode) unless `config.ALLOW_DM_TOPICS is True`. If `bot` or `chat` is `None`, the helper MUST return `False` safely without raising exceptions. Any exception encountered during attribute access MUST be caught defensively, logged with `logger.warning`, and `False` returned.

#### Scenario: [INTRO-01] Bot instance with has_topics_enabled = True in private DM chat evaluates to Flat Mode
- GIVEN a gateway context where `context.bot` or `context.bot.bot` has `has_topics_enabled = True`
- AND `effective_chat` is a 1-on-1 private chat (`chat.type == "private"`, `is_forum = False`)
- AND `config.ALLOW_DM_TOPICS` is `False` (default)
- WHEN `is_threaded_mode(context.bot, effective_chat)` is evaluated
- THEN the helper MUST return `False`
- AND the gateway MUST treat the session as Flat Mode.

#### Scenario: [INTRO-02] Bot instance where neither bot nor bot.bot has has_topics_enabled and chat is not forum detects Flat Mode
- GIVEN a gateway context where `context.bot` and `context.bot.bot` both lack `has_topics_enabled = True`
- AND `effective_chat.is_forum = False`
- WHEN `is_threaded_mode(context.bot, effective_chat)` is evaluated
- THEN the function MUST return `False`
- AND Flat Mode fallback logic MUST be preserved for 1-on-1 chats.

#### Scenario: [ERR-INTRO-01] Malformed or throwing chat object safely falls back to Flat Mode
- GIVEN a gateway context where accessing attributes on `chat` or `bot` raises an unexpected `AttributeError`, `TypeError`, or `RuntimeError`
- WHEN `is_threaded_mode(bot, chat)` executes
- THEN the helper MUST catch all exceptions defensively
- AND a warning log MUST be recorded with failure details
- AND the helper MUST return `False` without bubbling unhandled exceptions.

#### Scenario: [EDGE-INTRO-01] None bot or None chat parameter in is_threaded_mode resolves safely to False
- GIVEN a call to `is_threaded_mode(bot=None, chat=None)` (or where `effective_chat` is `None`)
- WHEN `is_threaded_mode` evaluates the parameters
- THEN the helper MUST NOT raise an `AttributeError` or `TypeError`
- AND the helper MUST return `False` (safe Flat Mode fallback).

#### Scenario: [EDGE-INTRO-02] Effective chat with is_forum = True detects Threaded Mode even when bot user lacks has_topics_enabled
- GIVEN a gateway operating inside a Telegram Forum Supergroup where `effective_chat.is_forum = True`
- AND `context.bot` and `context.bot.bot` do not report `has_topics_enabled = True`
- WHEN `is_threaded_mode(context.bot, effective_chat)` is evaluated
- THEN the helper MUST return `True`
- AND forum supergroup topic lifecycle logic MUST be active.

#### Scenario: [INTRO-03] Bot instance with has_topics_enabled in private DM when ALLOW_DM_TOPICS is True evaluates to Threaded Mode
- GIVEN a gateway context where `context.bot` has `has_topics_enabled = True`
- AND `effective_chat` is a 1-on-1 private chat (`chat.type == "private"`, `is_forum = False`)
- AND `config.ALLOW_DM_TOPICS` is explicitly configured to `True`
- WHEN `is_threaded_mode(context.bot, effective_chat)` is evaluated
- THEN the helper MUST return `True`.

#### Scenario: [EDGE-INTRO-03] Non-forum group or supergroup chat with is_forum = False evaluates to Flat Mode
- GIVEN a non-forum group or supergroup chat (`chat.type == "supergroup"`, `is_forum = False`)
- AND `bot.has_topics_enabled = True`
- WHEN `is_threaded_mode(bot, chat)` evaluates
- THEN it MUST return `False` (Threaded Mode requires `chat.is_forum == True` or private DM with `ALLOW_DM_TOPICS=True`).

### Requirement: Safe Configuration for DM Topics Guard
The configuration module `src/config.py` MUST expose a boolean configuration parameter `ALLOW_DM_TOPICS: bool = False` (defaulting to `False`). The parameter MUST be parsed from the environment variable `ALLOW_DM_TOPICS`, accepting truthy values (`"1"`, `"true"`, `"yes"`, `"on"`, case-insensitive). All other values, unset environment variable, or empty strings MUST evaluate to `False`. When `ALLOW_DM_TOPICS is False`, the gateway strictly refuses to activate Threaded Mode for private 1-on-1 DMs (`chat.type == "private"`), even if `bot.has_topics_enabled` is reported as `True` by Telegram BotFather. When `ALLOW_DM_TOPICS is True`, the gateway permits DM threaded mode introspection if `bot.has_topics_enabled` is `True`.

#### Scenario: [CONF-01] Default ALLOW_DM_TOPICS is False and disregards bot has_topics_enabled in DM
- GIVEN the gateway configuration initialized without `ALLOW_DM_TOPICS` in the environment
- WHEN `config.ALLOW_DM_TOPICS` is inspected
- THEN `config.ALLOW_DM_TOPICS` MUST evaluate to `False`
- AND `is_threaded_mode(bot, private_chat)` MUST return `False` even when `bot.has_topics_enabled = True`.

#### Scenario: [CONF-02] Explicit ALLOW_DM_TOPICS=true activates opt-in DM topic capability
- GIVEN an environment with `ALLOW_DM_TOPICS="true"` (or `"1"`)
- WHEN `config.ALLOW_DM_TOPICS` is inspected
- THEN `config.ALLOW_DM_TOPICS` MUST evaluate to `True`
- AND `is_threaded_mode(bot, private_chat)` MUST return `True` when `bot.has_topics_enabled = True`.

#### Scenario: [EDGE-CONF-01] Malformed or untruthy ALLOW_DM_TOPICS values default safely to False
- GIVEN an environment variable `ALLOW_DM_TOPICS="disabled"` or `ALLOW_DM_TOPICS="0"` or `ALLOW_DM_TOPICS="  "`
- WHEN configuration is loaded
- THEN `config.ALLOW_DM_TOPICS` MUST evaluate to `False`
- AND no exception MUST be raised during configuration loading.

#### Scenario: [ERR-CONF-01] Corrupted or non-string environment value logs warning and safely defaults ALLOW_DM_TOPICS to False
- GIVEN an environment configuration where `ALLOW_DM_TOPICS` contains a non-string object or invalid encoding
- WHEN `_parse_bool_env` parses the value for `ALLOW_DM_TOPICS`
- THEN a warning MUST be logged with `logger.warning`
- AND `config.ALLOW_DM_TOPICS` MUST default safely to `False`.

### Requirement: Adaptive New Command Semantics
The `new_handler` command in `src/handlers/commands.py` MUST dynamically adapt its execution lifecycle based on the chat context. In a 1-on-1 Flat DM (`is_threaded_mode(bot, chat) == False` or `chat.type == "private"` when `ALLOW_DM_TOPICS == False`), the command MUST execute Flat Session Refresh: draining active/queued turns on `origin_thread` (`thread_id = 0`) via `topic_queue.drain(0, chat_id=chat_id)`, deleting any existing conversation state via `agentapi.delete_conversation(old_conv_id)`, resetting `conversation_id = None`, updating `topic_name` at `(chat_id, 0)` in `state.db` via `db.save_topic`, and delivering an in-place confirmation message (`🟢 Sesi baru dimulai: {topic_name}`) directly to the chat without calling `context.bot.create_forum_topic`. In a Forum Supergroup (`is_threaded_mode(bot, chat) == True` where `chat.is_forum == True`), the command MUST invoke `context.bot.create_forum_topic(chat_id=chat_id, name=topic_name)`, save the new topic record in `state.db`, deliver the welcome message into the new topic tab via `deliver_text`, and reply to the origin thread confirming topic creation in the adjacent tab.

#### Scenario: [CMD-NEW-01] Command /new in Flat 1-on-1 DM executes Flat Session Refresh without calling create_forum_topic
- GIVEN an authorized user in a 1-on-1 Flat DM (`chat.type == "private"`, `is_forum = False`)
- AND an existing topic record exists at `(chat_id, 0)` with active `conversation_id = "conv-old-123"`
- AND the user sends `/new Fast Prototyping Slice`
- WHEN `commands.new_handler(update, context)` executes
- THEN `context.bot.create_forum_topic` MUST NOT be called
- AND `agentapi.delete_conversation("conv-old-123")` MUST be invoked to clean up previous session state
- AND `db.save_topic` MUST be invoked with `chat_id=chat_id`, `thread_id=0`, `topic_name="Fast Prototyping Slice"`, and `conversation_id=None`
- AND `safe_reply` MUST deliver confirmation indicating that a new session has started in this thread without advising the user to open adjacent tabs.

#### Scenario: [CMD-NEW-02] Command /new in Forum Supergroup creates forum topic tab and delivers welcome banner
- GIVEN an authorized user in a Telegram Forum Supergroup (`chat.is_forum = True`, `is_threaded_mode == True`)
- AND the user sends `/new Backend Microservice`
- WHEN `commands.new_handler(update, context)` executes
- THEN `context.bot.create_forum_topic` MUST be invoked with `name="Backend Microservice"`
- AND a new topic record with the returned `message_thread_id` MUST be saved in `db.save_topic`
- AND `deliver_text` MUST deliver the welcome message into the new forum topic thread
- AND a confirmation reply MUST be sent to the user in the origin thread.

#### Scenario: [ERR-CMD-NEW-01] Upstream deletion failure during Flat Session Refresh does not block session reset
- GIVEN an authorized user in a 1-on-1 Flat DM invoking `/new Fresh Start`
- AND `agentapi.delete_conversation` raises a `RuntimeError` or network exception
- WHEN `commands.new_handler(update, context)` executes
- THEN the deletion failure MUST be caught and logged as a warning
- AND `db.save_topic` MUST proceed to reset `(chat_id, 0)` with `conversation_id=None`
- AND the confirmation reply MUST be delivered successfully to the user.

#### Scenario: [EDGE-CMD-NEW-01] Bare /new command in Flat DM assigns default session name and refreshes state
- GIVEN an authorized user in a 1-on-1 Flat DM sending bare `/new` without title arguments
- WHEN `commands.new_handler(update, context)` executes
- THEN `topic_name` MUST default to `f"{config.PROJECT_DIR.name} (New Session)"`
- AND `db.save_topic` MUST update `(chat_id, 0)` with the default title and `conversation_id=None`
- AND the session refresh confirmation MUST be delivered to the chat.

#### Scenario: [ERR-CMD-NEW-02] Supergroup topic creation failure delivers actionable error reply without updating state
- GIVEN an authorized user in a Telegram Forum Supergroup (`chat.is_forum = True`, `is_threaded_mode == True`)
- AND `context.bot.create_forum_topic` raises `telegram.error.Forbidden("Not enough rights to create forum topic")`
- WHEN `commands.new_handler(update, context)` executes
- THEN the exception MUST be caught cleanly within `new_handler`
- AND a warning log MUST be recorded
- AND `safe_reply` MUST inform the user that the bot lacks permissions to create forum topics
- AND `db.save_topic` MUST NOT register an invalid topic record.

#### Scenario: [EDGE-CMD-NEW-02] Title with control characters or excessive length in Flat DM is sanitized and truncated
- GIVEN an authorized user in a 1-on-1 Flat DM invoking `/new ` with title containing newlines, control characters `\x00\x1f`, and exceeding 128 characters
- WHEN `commands.new_handler(update, context)` executes
- THEN the title MUST be sanitized to strip control characters and normalize whitespace
- AND the title MUST be truncated via `truncate_topic_title`
- AND `db.save_topic` MUST update `(chat_id, 0)` with the clean, truncated title
- AND `safe_reply` MUST deliver the session refresh confirmation with the sanitized title.

#### Scenario: [EDGE-CMD-NEW-03] Concurrent running turn in Flat DM is drained before resetting conversation state
- GIVEN an authorized user in a 1-on-1 Flat DM with an active Turn currently executing in `topic_queue`
- AND the user issues `/new Fresh Task`
- WHEN `commands.new_handler(update, context)` executes
- THEN `topic_queue.drain(0, chat_id=chat_id)` MUST be awaited to cancel active execution and drain queued turns
- AND prior conversation state MUST be cleaned up via `agentapi.delete_conversation`
- AND `db.save_topic` MUST update `(chat_id, 0)` with `conversation_id=None` and `topic_name="Fresh Task"`
- AND the new session confirmation MUST be delivered to the chat.

### Requirement: Zero-Response-Loss Emergency Root Fallback
The Presentation pipeline (`src/presentation.py:deliver_text` and `TelegramProgressSink`) MUST enforce the Zero-Response-Loss Invariant: agent responses, milestone contents, and deliverables MUST never be dropped silently when topic threads become invalid or deleted upstream. In `deliver_text`, if `bot.send_message` raises `telegram.error.BadRequest` containing `"message thread not found"` or `"thread not found"`, the function MUST catch the exception, strip `message_thread_id` (setting `send_thread_id = None`), prepend the emergency warning prefix `"⚠️ [Pesan dialihkan ke obrolan utama karena topik tidak ditemukan di server Telegram]\n\n"`, and re-dispatch the payload directly to the root chat stream (`chat_id=chat_id`, `message_thread_id=None`). In `TelegramProgressSink.on_complete`, the sink MUST deliver the final response text and artifacts via `self.delivery_fn` BEFORE setting the `👍` reaction. The `👍` reaction MUST be set on the user's prompt message ONLY after text delivery succeeds. If delivery fails completely or raises an unrecoverable exception, the sink MUST NOT set `👍` and MUST set reaction `"⚠️"` (or clear reactions) to indicate unfulfilled turn delivery. In `TelegramProgressSink.on_milestone` and `on_artifact`, if delivery encounters `message thread not found`, it MUST fall back to sending directly to `chat_id` with `message_thread_id=None`.

#### Scenario: [FALLBACK-01] Outbound deliver_text encountering message thread not found delivers payload to root chat with warning banner
- GIVEN a call to `deliver_text(bot, chat_id=12345, thread_id=99, text="Here is your requested code refactor")`
- AND `bot.send_message` with `message_thread_id=99` raises `BadRequest("message thread not found")`
- WHEN `deliver_text` catches the `BadRequest`
- THEN `deliver_text` MUST identify the thread failure
- AND `deliver_text` MUST re-dispatch the text to `chat_id=12345` with `message_thread_id=None`
- AND the delivered text MUST include the prefix `"⚠️ [Pesan dialihkan ke obrolan utama karena topik tidak ditemukan di server Telegram]"`
- AND the returned `sent_messages` list MUST contain the successfully delivered root message.

#### Scenario: [FALLBACK-02] TelegramProgressSink on_complete sets thumbs up reaction only after confirmed successful delivery
- GIVEN a `TelegramProgressSink` instance with `user_message_id = 501`
- AND the turn completes with text `"Refactoring completed successfully"`
- WHEN `sink.on_complete(text, artifacts=[])` executes
- THEN `self.delivery_fn` MUST be invoked to deliver the text payload BEFORE setting the reaction
- AND upon confirmed delivery, `_safe_set_reaction` MUST be called with `"👍"` on `message_id = 501`.

#### Scenario: [ERR-FALLBACK-01] Unrecoverable delivery failure sets warning reaction instead of thumbs up
- GIVEN a `TelegramProgressSink` instance with `user_message_id = 501`
- AND `self.delivery_fn` raises a persistent `TelegramError` or fails to deliver any messages
- WHEN `sink.on_complete(text, artifacts=[])` executes
- THEN `_safe_set_reaction("👍")` MUST NOT be called
- AND `_safe_set_reaction("⚠️")` (or clearing reactions) MUST be called on `message_id = 501`
- AND the sink MUST NOT suppress the failure with a false green indication.

#### Scenario: [EDGE-FALLBACK-01] Delivery already in root chat encountering BadRequest does not loop infinitely
- GIVEN a call to `deliver_text(bot, chat_id=12345, thread_id=None, text="Status update")` (already at root)
- AND `bot.send_message` raises a generic `BadRequest("Can't parse entities")`
- WHEN `deliver_text` handles the error
- THEN it MUST fall back to plain-text delivery
- AND it MUST NOT trigger emergency root fallback recursively.

#### Scenario: [ERR-FALLBACK-02] Network failure during emergency root fallback logs error and returns partial sent messages
- GIVEN a call to `deliver_text(bot, chat_id=12345, thread_id=99, text="Critical diagnostic report")`
- AND outbound delivery with `message_thread_id=99` raises `BadRequest("message thread not found")`
- AND the subsequent emergency fallback attempt to root chat (`message_thread_id=None`) raises `telegram.error.NetworkError("Connection timed out")`
- WHEN `deliver_text` handles the fallback failure
- THEN the network failure MUST be caught and logged as an error
- AND `deliver_text` MUST NOT raise an uncaught exception
- AND it MUST return the list of messages successfully delivered prior to the failure.

#### Scenario: [EDGE-FALLBACK-02] TelegramProgressSink on_milestone and on_artifact fallback to root when thread not found
- GIVEN a `TelegramProgressSink` operating with `send_thread_id = 99`
- AND an artifact file upload via `sink.on_artifact(path, "application/pdf")`
- AND `bot.send_document` with `message_thread_id = 99` raises `BadRequest("message thread not found")`
- WHEN `sink.on_artifact` handles the exception
- THEN `sink.on_artifact` MUST re-try uploading the document to `chat_id` with `message_thread_id = None`
- AND the artifact upload MUST succeed at root
- AND similarly, `sink.on_milestone` encountering `message thread not found` MUST fall back to delivering milestone text at root.

#### Scenario: [EDGE-FALLBACK-03] Fallback warning prefix is prepended exactly once across multi-chunk responses
- GIVEN a multi-chunk agent response (> 4000 characters) delivered via `deliver_text` to an invalid thread `thread_id = 99`
- AND the initial chunk triggers `BadRequest("message thread not found")` and activates emergency root fallback
- WHEN subsequent chunks in the same `deliver_text` invocation are delivered to `chat_id`
- THEN all remaining chunks MUST be sent directly to `message_thread_id = None`
- AND the emergency warning prefix `"⚠️ [Pesan dialihkan ke obrolan utama karena topik tidak ditemukan di server Telegram]\n\n"` MUST be prepended ONLY to the first delivered chunk.

#### Scenario: [EDGE-FALLBACK-04] Reaction failure does not crash on_complete or affect verified text delivery
- GIVEN a `TelegramProgressSink` where `delivery_fn` successfully delivers the final turn text
- AND `set_reaction` raises a `telegram.error.TelegramError("Not enough rights to set reactions")` or returns `False`
- WHEN `sink.on_complete(text, artifacts=[])` executes
- THEN the reaction error MUST be caught and suppressed via `_safe_set_reaction`
- AND `on_complete` MUST terminate cleanly without raising exceptions.
