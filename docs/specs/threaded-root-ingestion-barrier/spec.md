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

## Authoritative Architecture & Glossary References

- **ADR-0015**: [Threaded Root Ingestion Barrier and Command Greeting Filter](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0015-threaded-root-ingestion-barrier-and-topic-greeting-filter.md)
- **ADR-0009**: Telegram Forum Topics & Threaded 1-on-1 Bot DMs
- **ADR-0008**: Concurrency Control and Dispatch Lifecycle in Topic Queue
- **GLOSSARY.md**:
  - `Threaded Root`: The topic-less container stream (`thread_id = 0` / `message_thread_id = None`) within a Forum Supergroup or Threaded 1-on-1 DM, strictly reserved for gateway status inspection and administrative navigation commands, and barred from Subprocess Runner Turn execution.
  - `Topic Ingestion Barrier`: The guard clause within `message_router` intercepting incoming non-command messages when Threaded Mode is active and rejecting execution if the message originates from the Threaded Root, preventing stray turns, status bubbles, and agent responses in the overview stream.
  - `Topic Greeting Filter`: The evaluation rule within the forum topic creation handler suppressing automated template greetings for topics created with names matching Telegram slash commands (e.g. `/stop`, `/new`, `/clear`).
  - `Gateway`, `Topic`, `Session`, `Subprocess Runner`, `Turn`, `Topic Queue`, `Intake`, `Presentation`, `State Database`.

---

## Testing Seams

The features specified herein interact across three distinct system seams and their corresponding automated test suites:

1. **Inbound Message Router Seam (`src/handlers/messages.py`)**:
   - Primary File: `src/handlers/messages.py`
   - Key Function: `message_router`
   - Guard: Topic Ingestion Barrier inspecting bot capabilities and message thread ID.
   - Associated test suite: `tests/test_messages.py`

2. **Root Command & Authentication Seam (`src/handlers/commands.py` & `src/bot.py`)**:
   - Primary Files: `src/handlers/commands.py`, `src/bot.py`
   - Handlers: `start_handler`, `help_handler`, `new_handler`, `status_handler`, `quota_handler`, `switch_handler`
   - Access Control: `src/auth.py`
   - Associated test suites: `tests/test_messages.py`, `tests/test_topics.py`

3. **Topic Creation & Greeting Seam (`src/handlers/topics.py`)**:
   - Primary File: `src/handlers/topics.py`
   - Key Function: `topic_created_handler`
   - Filter: Topic Greeting Filter evaluating forum topic names against slash commands.
   - Associated test suite: `tests/test_topics.py`

---

## Requirements

### Requirement: Topic Ingestion Barrier in Threaded Root

The `message_router` handler in `src/handlers/messages.py` MUST inspect incoming messages for Threaded Root origin whenever Threaded Mode is active on the gateway or chat.
1. Threaded Mode is considered active if:
   - `getattr(context.bot, "has_topics_enabled", False)` is True (1-on-1 Bot DM Threaded Mode enabled), OR
   - `getattr(update.effective_chat, "is_forum", False)` is True (Telegram Forum Supergroup).
2. If Threaded Mode is active and the incoming message originates from the Threaded Root (`msg.message_thread_id is None` or `thread_id == 0`):
   - The message MUST be silently dropped.
   - The gateway MUST NOT call `set_reaction(context.bot, chat_id, msg.message_id, "⚡")`.
   - The gateway MUST NOT deliver `"🤔 Thinking..."` or any queued status bubbles.
   - The gateway MUST NOT auto-register `thread_id = 0` in SQLite `db.save_topic`.
   - The gateway MUST NOT dispatch the message to `MessageIntake.handle_message` or `topic_queue`.
3. Backward Compatibility (Flat 1-on-1 DM Mode):
   - If Threaded Mode is NOT active (`has_topics_enabled` is False and `is_forum` is False), incoming messages without `message_thread_id` MUST continue to be routed to `thread_id = 0` as a continuous single session.
4. Dedicated Topic Dispatch:
   - Incoming messages with `message_thread_id > 0` MUST ALWAYS be processed normally, setting the `⚡` reaction, registering the topic in `db.save_topic` if not yet existing, and forwarding to `MessageIntake.handle_message`.

#### Scenario: [BARRIER-01] Happy path: Non-command message in Threaded Root is dropped silently
- GIVEN a gateway instance connected to Telegram with `has_topics_enabled = True` on `context.bot` (or `is_forum = True` on `effective_chat`)
- AND an incoming text message `"Refactor the database migrations"` from an authorized user
- AND the message has `message_thread_id = None` (originating from the Threaded Root "All" overview)
- WHEN `message_router(update, context)` executes
- THEN the function MUST return immediately without raising exceptions
- AND `set_reaction` MUST NOT be called for this message
- AND `deliver_text` or `send_message` MUST NOT be called (no status bubbles or responses)
- AND `db.save_topic` MUST NOT be invoked for `thread_id = 0`
- AND `MessageIntake.handle_message` MUST NOT be invoked.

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
- AND the message MUST be dropped silently without calling `set_reaction` or creating turns.

---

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

---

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
