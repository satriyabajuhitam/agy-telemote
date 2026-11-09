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
The `message_router` handler in `src/handlers/messages.py` MUST intercept non-command incoming messages whenever Threaded Mode is active on the gateway or chat (`is_threaded_mode(bot, chat) == True`) and the message originates from the Threaded Root (`message_thread_id is None` or `thread_id == 0`). Instead of dropping every message silently, the router MUST transition to the **Active Guidance Barrier**:
1. The gateway MUST maintain an in-memory sliding debounce tracker keyed by `(chat_id, user_id)` with a 30-second duration window.
2. If a non-command message arrives from Threaded Root outside the debounce window:
   - The gateway MUST deliver a friendly orientation notice informing the user that they are in the Overview / All (Root) tab and instructing them to navigate to an existing topic or start a new topic with `/new [title]`.
   - The orientation notice MUST include an inline keyboard button `[🚀 Buat Topik Baru]` triggering a callback or navigation to topic creation.
   - The gateway MUST record the current timestamp for `(chat_id, user_id)` in the debounce tracker.
3. If subsequent non-command messages arrive from the same `(chat_id, user_id)` within the 30-second debounce window, they MUST be dropped silently without delivering duplicate notices.
4. After the 30-second debounce window has elapsed for `(chat_id, user_id)`, the next non-command message in Threaded Root MUST deliver a fresh guidance notice and refresh the debounce timestamp.
5. In all circumstances for Threaded Root non-command messages (`thread_id == 0`):
   - The gateway MUST NOT call `set_reaction(bot, chat_id, msg.message_id, "⚡")`.
   - The gateway MUST NOT deliver `"🤔 Thinking..."` or any queued status bubbles.
   - The gateway MUST NOT auto-register `thread_id = 0` in SQLite `db.save_topic`.
   - The gateway MUST NOT dispatch the message to `MessageIntake.handle_message` or `topic_queue` (Turn execution is strictly barred).
6. Backward Compatibility (Flat 1-on-1 DM Mode):
   - If Threaded Mode is NOT active (`is_threaded_mode(bot, chat) == False`), incoming messages without `message_thread_id` MUST continue to be routed to `thread_id = 0` as a continuous single session.
7. Dedicated Topic Dispatch:
   - Incoming messages with `message_thread_id > 0` MUST ALWAYS be processed normally, setting the `⚡` reaction, registering the topic in `db.save_topic` if not yet existing, and forwarding to `MessageIntake.handle_message`.
8. Delivery Resilience:
   - Any network error or Telegram API failure (`NetworkError`, `TimedOut`, `TelegramError`) encountered when delivering the active guidance notice MUST be caught and logged as a warning without crashing `message_router` or initiating agent turns.

#### Scenario: [BARRIER-01] Non-command message in Threaded Root outside debounce window triggers active guidance notice and inline button without turn execution
- GIVEN a gateway instance with Threaded Mode active (`is_threaded_mode(bot, chat) == True`)
- AND an incoming non-command text message `"Refactor the database migrations"` from an authorized user in Threaded Root (`message_thread_id = None`)
- AND no orientation notice has been delivered to `(chat_id, user_id)` within the last 30 seconds
- WHEN `message_router(update, context)` executes
- THEN an orientation notice explaining the Threaded Root container and guiding the user to topics or `/new` MUST be delivered to the user
- AND the delivered message MUST include an inline keyboard button `[🚀 Buat Topik Baru]` for topic creation
- AND the debounce tracker MUST record the timestamp for `(chat_id, user_id)`
- AND `set_reaction` MUST NOT be called with `"⚡"` for this message
- AND status bubbles (`"🤔 Thinking..."`) MUST NOT be delivered
- AND `db.save_topic` MUST NOT be invoked for `thread_id = 0`
- AND `MessageIntake.handle_message` MUST NOT be invoked (no agent turn executed).

#### Scenario: [BARRIER-02] Flat mode fallback: Non-command message in non-threaded chat is routed to thread 0
- GIVEN a gateway instance where Threaded Mode is disabled (`has_topics_enabled = False` on `context.bot` and `is_forum = False` on `effective_chat`)
- AND an incoming text message `"Run unit tests"` from an authorized user with `message_thread_id = None`
- WHEN `message_router(update, context)` executes
- THEN `set_reaction` MUST be called with emoji `"⚡"` on `msg.message_id`
- AND `db.get_topic` / `db.save_topic` MUST be invoked with `thread_id = 0` (name `"General"`) if not yet registered
- AND `MessageIntake.handle_message` MUST be invoked to process and dispatch the turn to `topic_queue`.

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
The gateway MUST standardize Threaded Mode capability introspection across `src/handlers/messages.py`, `src/handlers/commands.py`, `src/handlers/topics.py`, and `src/bot.py` using a resilient helper (`is_threaded_mode(bot, chat)`):
1. The helper MUST inspect `getattr(bot, "has_topics_enabled", False)`.
2. If `False` and `hasattr(bot, "bot")`, the helper MUST inspect `getattr(bot.bot, "has_topics_enabled", False)` on the underlying `telegram.User` instance returned by `get_me()`.
3. The helper MUST inspect `getattr(chat, "is_forum", False)` on the effective chat.
4. The helper MUST return `True` if any of these attributes evaluates to `True`, correctly identifying Threaded Mode even when `ExtBot` does not mirror `has_topics_enabled`.
5. If `bot` or `chat` is `None`, the helper MUST return `False` safely without raising exceptions.
6. Any exception (`AttributeError`, `RuntimeError`, etc.) encountered while accessing attributes on `bot`, `bot.bot`, or `chat` MUST be caught defensively, logged as a warning, and safe fallback to `False` (Flat Mode) returned.
7. The helper MUST fall back safely to `False` (Flat Mode) when neither attribute is present or `True`.

#### Scenario: [INTRO-01] Bot instance with has_topics_enabled present only on bot.bot correctly detects Threaded Mode
- GIVEN a gateway context where `context.bot` does not have `has_topics_enabled` (or has it set to `False`)
- AND `context.bot.bot` (the `telegram.User` instance) has `has_topics_enabled = True`
- AND `effective_chat.is_forum = False`
- WHEN `is_threaded_mode(context.bot, effective_chat)` is evaluated
- THEN the function MUST return `True`
- AND Threaded Mode logic MUST be activated across message routing and commands.

#### Scenario: [INTRO-02] Bot instance where neither bot nor bot.bot has has_topics_enabled and chat is not forum detects Flat Mode
- GIVEN a gateway context where `context.bot` and `context.bot.bot` both lack `has_topics_enabled = True`
- AND `effective_chat.is_forum = False`
- WHEN `is_threaded_mode(context.bot, effective_chat)` is evaluated
- THEN the function MUST return `False`
- AND Flat Mode fallback logic MUST be preserved for 1-on-1 chats.

#### Scenario: [ERR-INTRO-01] Exception or malformed attributes during bot capability inspection safely falls back to False
- GIVEN a gateway context where accessing `getattr(bot, "bot", None)` or `has_topics_enabled` raises an unexpected `AttributeError` or `RuntimeError`
- AND `chat` lacks `is_forum` attribute
- WHEN `is_threaded_mode(bot, chat)` executes
- THEN the helper MUST catch all exceptions defensively
- AND the helper MUST log a warning describing the inspection failure
- AND the helper MUST return `False` without bubbling any uncaught exception.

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
