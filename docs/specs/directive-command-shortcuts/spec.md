# Spec: Interactive Prompt Directives, Topic Title Synchronization, and Deletion Confirmation Gate

Domain: directive-command-shortcuts
Status: ready-for-agent

## Context & Motivation
Google Antigravity provides powerful directive slash commands (`/plan`, `/boost`, `/goal`, `/grill-me`, `/teamwork`, `/learn`) that guide agent reasoning modes, subagent swarm topologies, and execution workflows. In `agy-telemote`, integrating these directives via Telegram previously encountered four critical architectural and user-experience deficiencies:

1. **Telegram Menu Click Transmit Behavior**:
   When slash commands are registered in Telegram's `BotCommand` menu (`set_my_commands`), selecting a command transmits the command string immediately without arguments. For directives requiring an instruction payload (e.g., `/plan <instruction>`), transmitting a bare command either caused execution failure or wasted costly LLM turn budget asking basic clarification questions.
2. **CLI Leading-Token Invariant vs. Context Envelope Placement**:
   The Antigravity CLI detects slash-command directives only when the leading character of the prompt is `/` (`strings.HasPrefix(prompt, "/")`). Under ADR-0011 (`<context ... />`) and ADR-0012 (`<reply_context ...>`), prepending metadata envelopes placed XML tags at token index 0, blinding the CLI parser to directives and causing the agent to interpret them as standard chat messages rather than workflow-altering directives.
3. **Accidental Deletion Risk**:
   The `/delete` command previously executed immediate topic queue draining, conversation deletion in the Antigravity session store via `agentapi`, and topic record removal from SQLite without verification. An accidental tap from the Telegram popup menu could irreversibly purge active project sessions and conversation history.
4. **Session Renaming Lack of Visual Sync**:
   Topic titles stored in SQLite could not be dynamically renamed via Telegram, and changes did not synchronize with Telegram's forum topic tabs.

To resolve these deficiencies, ADR-0013 establishes:
- **Interactive Prompt Directives via `ForceReply` & Ephemeral Pending State**: Supported directives (`/plan`, `/boost`, `/goal`, `/grill_me`, `/teamwork`, `/learn`) respond immediately (<100ms, 0 tokens) with a tailored `ForceReply(selective=True)` prompt when invoked without arguments and without a message reply, tracking pending state per `(chat_id, thread_id)` with a 5-minute TTL.
- **Immediate Inline & Reply-Coupled Execution**: Directives invoked with inline arguments or as replies to existing messages bypass `ForceReply` and dispatch immediately.
- **Leading-Token Prompt Assembly Invariant**: Prompt assembly in `src/intake.py` anchors the normalized directive at token index 0 before `<context ... />` and `<reply_context ...>`, ensuring CLI slash-command compatibility.
- **Topic Title Synchronization (`/title`, `/rename`)**: Bidirectional renaming updating both SQLite database records and Telegram Forum Topic titles via `bot.edit_forum_topic`.
- **Two-Step Confirmation Gate for `/delete`**: Destruction of topics and active session trajectories is strictly gated behind an inline confirmation keyboard (`[ 🗑️ Ya, Hapus ]` / `[ ❌ Batal ]`), with hard protection barring deletion of General thread 0.

---

## Requirements
### Requirement: Interactive Prompt Directive Routing & ForceReply Dispatch
The Command Handler module (`src/handlers/commands.py`) MUST intercept prompt directive commands (`/plan`, `/boost`, `/goal`, `/grill_me`, `/teamwork`, `/learn`), determine the interaction mode (inline argument, reply-coupled, or bare interactive), and either dispatch immediately or return a zero-token `ForceReply` prompt while saving ephemeral pending state.

#### Scenario: [DIR-01] Bare Directive Triggers Instant ForceReply and Tailored Prompt
- GIVEN an authorized Telegram user in an active forum topic
- WHEN the user sends a bare `/plan` command with no inline arguments and not replying to any message
- THEN the bot MUST respond in <100ms with a `ForceReply(selective=True)` interface
- AND the reply message text MUST prompt the user for the plan instruction
- AND a pending directive for `/plan` MUST be stored in `PendingDirectiveTracker` for `(chat_id, thread_id)`.

#### Scenario: [DIR-02] Inline Argument Directive Executes Immediately Without ForceReply
- GIVEN an authorized Telegram user in an active forum topic
- WHEN the user sends `/plan Design the authentication database schema`
- THEN the bot MUST NOT send a `ForceReply` prompt
- AND the prompt payload MUST be dispatched immediately to the Topic Queue with directive `/plan` anchored at index 0.

#### Scenario: [DIR-03] Reply-Coupled Bare Directive Dispatches Replied Message Content Immediately
- GIVEN an authorized Telegram user replying to a message containing `"Refactor the user model"`
- WHEN the user sends a bare `/boost` command as the reply
- THEN the bot MUST NOT send a `ForceReply` prompt
- AND the replied message content MUST be extracted as the prompt payload
- AND the prompt payload MUST be dispatched immediately to the Topic Queue with directive `/boost` anchored at index 0.

#### Scenario: [DIR-04] Directive with Bot Mention Strips Mention and Handles Payload
- GIVEN an authorized Telegram user in a group chat
- WHEN the user sends `/plan@telemote_bot Refactor the intake debouncer`
- THEN the bot mention `@telemote_bot` MUST be stripped
- AND the prompt payload MUST be dispatched immediately with normalized directive `/plan`.

#### Scenario: [EDGE-01] Bare Directive with Whitespace Only Triggers ForceReply
- GIVEN an authorized Telegram user in an active forum topic
- WHEN the user sends `/goal` followed exclusively by trailing whitespace and newlines
- THEN the system MUST treat the invocation as a bare directive without arguments
- AND MUST emit a `ForceReply` prompt requesting the goal description
- AND MUST register `/goal` in the `PendingDirectiveTracker`.

#### Scenario: [EDGE-07] Bare Directive Replying to Empty or Non-Text Message Triggers ForceReply Fallback
- GIVEN an authorized Telegram user replying to a message containing only a sticker or media without a caption
- WHEN the user sends a bare `/plan` command as the reply
- THEN the handler MUST detect that no textual prompt payload exists in the replied message
- AND MUST fall back to emitting a `ForceReply(selective=True)` prompt asking for plan instructions
- AND MUST register `/plan` in `PendingDirectiveTracker` for `(chat_id, thread_id)`.

#### Scenario: [ERR-01] Unauthorized User Directive Invocation Rejected Silently
- GIVEN an incoming Telegram update containing `/plan Design schema`
- WHEN `check_auth` evaluates the sender and returns `False`
- THEN the command handler MUST immediately terminate without replying
- AND NO message MUST be dispatched to the Topic Queue.

#### Scenario: [ERR-08] Directive Invoked with Only Punctuation or Delimiters Safely Sanitized
- GIVEN an authorized Telegram user sending `/plan ???` or `/boost ...`
- WHEN `directive_handler` processes the arguments
- THEN the handler MUST preserve the argument string without crashing
- AND MUST dispatch the instruction to the Topic Queue with the directive anchored at index 0.

### Requirement: Ephemeral Pending Directive Tracker & State Lifecycle
The Intake module (`src/intake.py`) MUST maintain an in-memory `PendingDirectiveTracker` bound to `(chat_id, thread_id)` with a 5-minute Time-To-Live (TTL), automatically consuming pending directives on incoming messages, pruning expired entries, and isolating state across topic threads.

#### Scenario: [TRK-01] Pending Directive Consumed by Next Incoming Text Message
- GIVEN a pending directive `/plan` registered for `(chat_id=1001, thread_id=5)`
- WHEN the user sends a standard text message `"Implement OAuth2 login flow"` in that topic
- THEN the pending directive MUST be retrieved and cleared from the tracker
- AND the resulting `IngestedPrompt` MUST anchor `/plan` at token index 0.

#### Scenario: [TRK-02] Pending Directive Consumed by Incoming Voice Note Transcription
- GIVEN a pending directive `/boost` registered for `(chat_id=1001, thread_id=5)`
- WHEN the user sends a voice note in that topic that transcribes to `"Analyze performance bottleneck"`
- THEN the pending directive MUST be consumed and cleared from the tracker
- AND the resulting `IngestedPrompt` prompt MUST anchor `/boost` at token index 0 preceding the transcribed payload.

#### Scenario: [TRK-03] Pending Directive Consumed by Document or Photo Caption
- GIVEN a pending directive `/learn` registered for `(chat_id=1001, thread_id=5)`
- WHEN the user uploads a document with caption `"Always follow Google Python style guide"`
- THEN the pending directive MUST be consumed and cleared from the tracker
- AND the resulting `IngestedPrompt` prompt MUST anchor `/learn` at token index 0 preceding the caption.

#### Scenario: [TRK-04] Overwriting Existing Pending Directive with Newer Directive
- GIVEN a pending directive `/plan` registered for `(chat_id=1001, thread_id=5)`
- WHEN the user sends a bare `/boost` command in the same topic before consuming the plan directive
- THEN the pending directive for that topic MUST be updated to `/boost`
- AND the 5-minute TTL timer MUST reset to the current timestamp.

#### Scenario: [EDGE-02] Expired Pending Directive Pruned After 5-Minute TTL
- GIVEN a pending directive `/goal` registered at timestamp $T_0$
- WHEN an incoming message arrives at timestamp $T_0 + 301$ seconds
- THEN `PendingDirectiveTracker` MUST identify the pending directive as expired
- AND MUST prune the entry and return `None`
- AND the incoming message MUST be processed as a standard prompt without any directive prefix.

#### Scenario: [EDGE-03] Topic Queue Cancellation or Clear Handler Purges Pending Directive
- GIVEN a pending directive registered for `(chat_id=1001, thread_id=5)`
- WHEN the user invokes `/stop` or `/clear` in that topic
- THEN `PendingDirectiveTracker.clear_pending(1001, 5)` MUST be called
- AND subsequent incoming messages MUST NOT inherit any previous directive.

#### Scenario: [EDGE-08] Atomic Directive Consumption Prevents Concurrent Double-Spend Race
- GIVEN an active pending directive `/plan` registered for `(chat_id=1001, thread_id=5)`
- WHEN two incoming messages in that topic arrive concurrently and call `consume_pending` simultaneously
- THEN exactly ONE message MUST receive `/plan`
- AND the concurrent sibling message MUST receive `None`
- AND the directive MUST NOT be attached more than once.

#### Scenario: [EDGE-09] Pending Directive Consumed by Media Message Without Caption Transmits Directive
- GIVEN a pending directive `/learn` registered for `(chat_id=1001, thread_id=5)`
- WHEN the user uploads an image without any accompanying text caption
- THEN the tracker MUST consume `/learn`
- AND the resulting `IngestedPrompt` MUST include directive `/learn` with an empty or default instruction payload alongside the uploaded file path.

#### Scenario: [ERR-02] Topic Isolation Prevents Pending Directive Leakage Across Threads
- GIVEN a pending directive `/plan` registered for `(chat_id=1001, thread_id=10)`
- WHEN the user sends a message in topic `(chat_id=1001, thread_id=20)`
- THEN `PendingDirectiveTracker` MUST NOT return the directive for thread 20
- AND the message in thread 20 MUST be processed without any directive.

#### Scenario: [ERR-09] High Volume Ephemeral State Pruning Does Not Mutate Dict During Iteration
- GIVEN `PendingDirectiveTracker` populated with 500 expired topic entries
- WHEN `prune_expired` executes during an intake event or background cycle
- THEN it MUST remove all expired keys safely without raising `RuntimeError: dictionary changed size during iteration`
- AND active non-expired topic directives MUST remain intact.

### Requirement: Leading-Token Prompt Assembly & Directive Normalization Invariant
The prompt assembly pipeline in `src/intake.py` MUST ensure that whenever a directive is present, the normalized directive token (`/{directive}`) is anchored strictly at index 0 of the assembled prompt string before the `<context ... />` envelope and `<reply_context ...>` block, preserving Antigravity CLI slash-command compatibility.

#### Scenario: [ASM-01] Prompt Assembled with Directive Anchored at Token Index 0 Before Context Envelope
- GIVEN an incoming instruction `"Create unit tests"` with active directive `/plan`
- AND an active Context Envelope `<context source="telegram" sender="@alice" chat_type="supergroup" topic="Feature" message_id="101" />`
- WHEN `_assemble_prompt` generates the final prompt string
- THEN the prompt string MUST begin with `/plan <context ` at character index 0
- AND the Context Envelope MUST reside on the first line immediately following the directive.

#### Scenario: [ASM-02] Prompt Assembled with Directive, Context Envelope, Reply Context, and User Payload
- GIVEN an instruction `"Fix this test failure"` with directive `/boost`
- AND a Context Envelope `<context ... />`
- AND a Reply Context block `<reply_context id="99" sender="assistant">AssertionError: expected 1 got 0</reply_context>`
- WHEN `_assemble_prompt` generates the prompt
- THEN the prompt string MUST match the structure:

#### Scenario: [ASM-03] Prompt Assembled Without Directive Retains Standard Envelope at Index 0
- GIVEN an incoming instruction `"Hello assistant"` without any directive
- AND an active Context Envelope `<context ... />`
- WHEN `_assemble_prompt` generates the prompt
- THEN the prompt string MUST begin with `<context ` at character index 0
- AND NO slash prefix MUST be present.

#### Scenario: [ASM-04] Directive Syntax Normalization Maps Aliases and Strips Bot Mentions
- GIVEN raw user input containing Telegram-specific command variants:
- WHEN `normalize_command` evaluates each input string
- THEN variant 1 MUST normalize to `/grill-me Review architecture`
- AND variant 2 MUST normalize to `/teamwork-preview Run parallel audit`
- AND variant 3 MUST normalize to `/plan Design auth`.

#### Scenario: [EDGE-04] Directive with Empty Payload After Stripping Whitespace
- GIVEN an assembled prompt where the body consists solely of whitespace
- WHEN `_assemble_prompt` is invoked with directive `/plan` and an active envelope
- THEN the function MUST return the directive and envelope components without dangling empty payload blocks.

#### Scenario: [EDGE-10] Directive Normalization with Mixed Case and Multiple At-Mentions
- GIVEN raw user input containing `/GRILL_ME@first_bot@second_bot Check security boundaries`
- WHEN `normalize_command` processes the command
- THEN all `@bot` mentions MUST be stripped
- AND the command name MUST normalize case-insensitively to `/grill-me Check security boundaries`.

#### Scenario: [ERR-03] Malformed Directive Prefix Handled Gracefully Without Crashing Intake
- GIVEN an incoming message containing malformed directive input such as `///plan` or `/plan\x00payload`
- WHEN `normalize_command` and `_assemble_prompt` process the string
- THEN null bytes MUST be stripped and multiple leading slashes collapsed safely
- AND intake MUST NOT raise an uncaught exception.

#### Scenario: [ERR-10] Prompt Assembly Sanitizes Embedded Newlines in Directive Token
- GIVEN an untrusted directive parameter containing newline injections such as `plan\nmalicious_token`
- WHEN `_assemble_prompt` validates and formats the leading token
- THEN embedded newlines MUST be stripped or sanitized from the directive identifier
- AND the directive token at index 0 MUST strictly remain a single-line command token preceding the envelope.

### Requirement: Topic Title & Tab Synchronization (`/title`, `/rename`)
The Command Handler module (`src/handlers/commands.py`) and Message Intake module (`src/intake.py`) MUST provide bidirectional topic title synchronization and administrative state interception via `/title` (and alias `/rename`). When invoked with inline arguments, the title is updated immediately across SQLite and Telegram forum topic tabs. When invoked bare without arguments, the handler MUST respond with `ForceReply(selective=True)` and register an ephemeral `PENDING_TITLE_RENAME` state with a 5-minute TTL in `PendingActionTracker`. Subsequent user replies MUST be intercepted by `MessageIntake.handle_message` prior to prompt assembly, updating the SQLite `topic_name`, invoking Telegram API `bot.edit_forum_topic(chat_id, thread_id, name=new_title)` for forum threads (`thread_id > 0`), delivering a confirmation reply, and terminating the intake pipeline immediately with zero LLM token consumption.

#### Scenario: [TTL-01] Topic Title Updated in SQLite Database and Telegram Forum Topic API
- GIVEN an authorized Telegram user inside a Supergroup forum topic with `thread_id=42`
- WHEN the user sends `/title Database Migration Task`
- THEN the database record in `db.get_topic` MUST reflect `topic_name="Database Migration Task"`
- AND the Telegram bot API method `bot.edit_forum_topic(chat_id, 42, name="Database Migration Task")` MUST be called
- AND the bot MUST confirm the title update with a confirmation reply.

#### Scenario: [TTL-02] Bare Title Command Sets Pending State and Prompts via ForceReply
- GIVEN an authorized Telegram user inside an active forum topic with `thread_id=42`
- WHEN the user sends a bare `/title` command with no inline arguments
- THEN the bot MUST respond in <100ms with a `ForceReply(selective=True)` interface prompting for the new topic title
- AND `PendingActionTracker` MUST register pending action `PENDING_TITLE_RENAME` for `(chat_id, 42)` with a 5-minute TTL
- AND NO database mutation or Telegram API edit MUST occur until the user replies.

#### Scenario: [TTL-03] Title Truncation and Control Character Sanitization Under 128 Characters
- GIVEN a user providing a new title with 150 characters containing newlines and control characters
- WHEN `title_handler` processes the argument string
- THEN newlines and control characters MUST be collapsed to spaces
- AND the title MUST be truncated safely to at most 128 characters using `truncate_topic_title`
- AND the sanitized title MUST be passed to both SQLite and `edit_forum_topic`.

#### Scenario: [EDGE-05] General Thread Title Rename Updates Database With Telegram Fallback
- GIVEN an authorized user in the General thread (`thread_id=0`)
- WHEN the user sends `/title Main Project Hub`
- THEN `db.save_topic` MUST update the topic name in SQLite
- AND because `edit_forum_topic` is not supported on thread 0 by Telegram, the API call MUST NOT be attempted or any `BadRequest` MUST be caught gracefully
- AND the user MUST receive a notice confirming the internal session title update.

#### Scenario: [EDGE-11] Title Composed of Astral Multi-Byte Emojis Safely Truncated at UTF-16 Boundary
- GIVEN a new title consisting of 70 astral surrogate-pair emojis (each occupying 2 UTF-16 code units, totaling 140 code units)
- WHEN `title_handler` processes the title via `truncate_topic_title`
- THEN the title MUST be truncated to 64 emojis (128 UTF-16 code units) without splitting surrogate pairs or producing invalid Unicode
- AND the valid truncated string MUST be dispatched to `edit_forum_topic`.

#### Scenario: [EDGE-12] Whitespace-Only Title Argument Reverts to ForceReply Interface
- GIVEN an authorized Telegram user in an active forum topic
- WHEN the user sends `/title      ` with whitespace and tabs but no text
- THEN `title_handler` MUST treat the command as an empty invocation
- AND MUST reply with a `ForceReply(selective=True)` prompt asking for the new title.

#### Scenario: [ERR-04] Telegram API Forbidden or BadRequest During Topic Edit Handled Gracefully
- GIVEN a forum topic where the bot lacks `can_manage_topics` permission
- WHEN `bot.edit_forum_topic` raises a `TelegramError` (such as `Forbidden` or `BadRequest`)
- THEN `title_handler` MUST catch the exception, log a warning
- AND MUST still update the local database `topic_name`
- AND MUST inform the user that the local title was updated but Telegram tab renaming failed due to permissions.

#### Scenario: [ERR-11] Telegram API Rate Limiting RetryAfter During Topic Rename Handled Gracefully
- GIVEN an authorized user issuing rapid `/title` updates
- WHEN `bot.edit_forum_topic` raises `RetryAfter(retry_after=15)`
- THEN `title_handler` MUST catch `RetryAfter`, log a warning
- AND MUST update SQLite local state
- AND MUST reply to the user indicating the rate limit delay and asking them to wait before updating Telegram tab visual title again.

#### Scenario: [ERR-12] Telegram API NetworkError or TimedOut During Topic Rename Preserves Local Consistency
- GIVEN an authorized user issuing `/title Critical Hotfix` during Telegram API connectivity drops
- WHEN `bot.edit_forum_topic` raises `NetworkError` or `TimedOut`
- THEN `title_handler` MUST catch the network error safely
- AND the SQLite database MUST retain `topic_name="Critical Hotfix"`
- AND the user MUST receive an advisory notice that the title is saved locally but Telegram API synchronization timed out.

#### Scenario: [TTL-04] Reply to Title Prompt Intercepted to Update Database and Telegram Tab with Zero LLM Tokens
- GIVEN an active pending action `PENDING_TITLE_RENAME` registered for `(chat_id=1001, thread_id=42)`
- WHEN the user sends a reply message with text `"Refactor Engine Architecture"`
- THEN `MessageIntake.handle_message` MUST intercept the update before prompt assembly or queue dispatch
- AND MUST update SQLite database `topic_name` to `"Refactor Engine Architecture"`
- AND MUST invoke Telegram API `bot.edit_forum_topic(1001, 42, name="Refactor Engine Architecture")`
- AND MUST deliver confirmation message `🏷️ Topic title updated to Refactor Engine Architecture`
- AND MUST clear the pending action from `PendingActionTracker`
- AND MUST terminate processing immediately without dispatching to the LLM agent or consuming LLM turn tokens.

#### Scenario: [TTL-05] Bare New Command Sets Pending State to Intercept Initial Topic Title via Reply
- GIVEN an authorized Telegram user in the General thread or active chat
- WHEN the user sends a bare `/new` command without title arguments
- THEN the bot MUST create the forum topic with fallback name and register `PENDING_TITLE_RENAME` for the newly created thread in `PendingActionTracker`
- AND MUST prompt the user for the topic title
- AND the user's initial reply in the new thread MUST be intercepted to rename the topic cleanly.

#### Scenario: [EDGE-TITLE-EMPTY] Empty or Whitespace-Only Reply Re-prompts or Rejects Without Corrupting Topic Title
- GIVEN an active pending action `PENDING_TITLE_RENAME` registered for `(chat_id=1001, thread_id=42)`
- WHEN the user sends a reply message containing solely whitespace, newlines, or empty content
- THEN `MessageIntake` MUST reject the empty title without updating SQLite or invoking `edit_forum_topic`
- AND the existing topic title in SQLite MUST remain unchanged
- AND the bot MUST reply with an advisory notice requesting a non-empty title while preserving the pending state.

#### Scenario: [EDGE-TITLE-TTL-EXPIRED] Expired Pending Title Action Treats Late Reply as Standard Prompt Payload
- GIVEN a pending action `PENDING_TITLE_RENAME` registered for `(chat_id=1001, thread_id=42)` older than the 5-minute TTL
- WHEN the user sends a message after the pending state has expired
- THEN `PendingActionTracker.get_pending` MUST return `None` and prune the expired state
- AND `MessageIntake.handle_message` MUST NOT intercept the message as a title rename
- AND the message MUST proceed to standard prompt assembly and turn dispatch.

#### Scenario: [EDGE-TITLE-CONCURRENT] Concurrent Duplicate Replies Consume Pending Title State Idempotently
- GIVEN an active pending action `PENDING_TITLE_RENAME` for `(chat_id=1001, thread_id=42)`
- WHEN two user replies arrive in near-simultaneous succession
- THEN the first reply MUST atomically consume `PENDING_TITLE_RENAME` and execute the title update
- AND the second reply MUST observe `get_pending` as `None`
- AND the second reply MUST NOT re-trigger `edit_forum_topic` or corrupt the persisted title.

### Requirement: Two-Step Interactive Confirmation Gate for Topic Deletion (`/delete`)
The Command Handler module (`src/handlers/commands.py`) MUST intercept the `/delete` command in forum topics, protecting General thread 0 from deletion, and presenting an interactive `InlineKeyboardMarkup` confirmation gate before executing destructive queue draining, session purging, and topic removal.

#### Scenario: [DEL-01] Delete Command in Specific Topic Presents Confirmation Inline Keyboard
- GIVEN an authorized Telegram user in an active forum topic with `thread_id=77` and title `"Auth Spike"`
- WHEN the user sends `/delete`
- THEN the bot MUST NOT delete the topic immediately
- AND the bot MUST reply with an interactive confirmation message:
- AND the message MUST include an `InlineKeyboardMarkup` with buttons:

#### Scenario: [DEL-02] Confirm Button Triggers Topic Drain, Conversation Purge, and Topic Deletion
- GIVEN a confirmation prompt displayed in topic `thread_id=77` with conversation ID `conv_abc123`
- WHEN the authorized user clicks `[ 🗑️ Ya, Hapus ]`
- THEN `delete_callback_handler` MUST answer the callback query
- AND MUST drain active and queued turns via `topic_queue.drain(77, chat_id=chat_id)`
- AND MUST delete the conversation from disk via `agentapi.delete_conversation("conv_abc123")`
- AND MUST delete the topic record from SQLite via `db.delete_topic(chat_id, 77)`
- AND MUST delete the forum topic via `bot.delete_forum_topic(chat_id, 77)`
- AND MUST post a permanent deletion summary message to the General thread (`thread_id=0`).

#### Scenario: [DEL-03] Cancel Button Deletes Confirmation Keyboard Prompt Cleanly
- GIVEN a confirmation prompt displayed in topic `thread_id=77`
- WHEN the user clicks `[ ❌ Batal ]`
- THEN `delete_callback_handler` MUST answer the callback query with `"Penghapusan dibatalkan."`
- AND MUST delete the confirmation message via `query.message.delete()`
- AND NO topic draining, conversation deletion, or SQLite mutation MUST occur.

#### Scenario: [EDGE-06] Delete Invoked in General Thread Rejects Immediately Without Keyboard
- GIVEN an authorized Telegram user in General thread (`thread_id=0`)
- WHEN the user sends `/delete`
- THEN the bot MUST NOT send an inline confirmation keyboard
- AND MUST reply with an advisory notice explaining that General thread cannot be deleted and suggesting `/clear` instead.

#### Scenario: [EDGE-13] Rapid Duplicate Confirm Button Clicks Handled Idempotently
- GIVEN an active deletion confirmation prompt in topic `thread_id=77`
- WHEN the user rapidly clicks `[ 🗑️ Ya, Hapus ]` twice in succession
- THEN the first callback MUST initiate the topic drain and deletion sequence
- AND the second callback MUST answer the query cleanly with an informational notice
- AND MUST NOT throw a database `KeyError` or duplicate drain error.

#### Scenario: [ERR-05] Unauthorized User Clicks Confirmation Button Blocked Silently
- GIVEN a deletion confirmation prompt displayed in a group forum topic
- WHEN an unauthorized user clicks `[ 🗑️ Ya, Hapus ]`
- THEN `check_auth` MUST evaluate to `False`
- AND `delete_callback_handler` MUST answer the query with an unauthorized alert
- AND NO deletion actions MUST be performed.

#### Scenario: [ERR-06] Non-Existent Topic ID in Callback Handled Gracefully Without Exceptions
- GIVEN a callback query with `delete_confirm:9999` where topic `9999` does not exist in SQLite
- WHEN `delete_callback_handler` processes the query
- THEN the handler MUST handle the missing database record gracefully
- AND MUST attempt topic queue drain and Telegram topic deletion without throwing an uncaught exception.

#### Scenario: [ERR-13] AgentAPI Conversation Purge Failure Does Not Abort Topic Deletion
- GIVEN a topic deletion in progress with conversation ID `conv_faulty`
- WHEN `agentapi.delete_conversation("conv_faulty")` raises an RPC connection or filesystem exception
- THEN `delete_callback_handler` MUST catch the exception and log a warning
- AND MUST still proceed to delete the SQLite topic record and Telegram forum topic
- AND MUST still notify General thread that the topic was deleted.

#### Scenario: [ERR-14] Telegram API Deletion Failure Logs Warning and Retains General Thread Notification
- GIVEN a topic deletion in progress where `bot.delete_forum_topic` raises `BadRequest` or `Forbidden`
- WHEN `delete_callback_handler` encounters the Telegram API error
- THEN the handler MUST catch the error, log a warning
- AND MUST ensure SQLite topic record is removed
- AND MUST deliver the deletion confirmation message to General thread (`thread_id=0`).

### Requirement: Bot Application Command & Callback Routing Registration
The Application Lifecycle module (`src/bot.py`) MUST register command handlers for all prompt directives, title synchronization commands, and callback query handlers for deletion confirmation gates, while registering descriptive entries in Telegram's bot command menu.

#### Scenario: [REG-01] Bot Application Registers Directive Commands and Canonical Aliases
- GIVEN the application builder in `src/bot.py`
- WHEN `build_application` configures handler routing
- THEN `CommandHandler` entries MUST be registered for `plan`, `boost`, `goal`, `grill_me`, `grill-me`, `teamwork`, `teamwork-preview`, and `learn`
- AND each directive handler MUST route to `commands.directive_handler`.

#### Scenario: [REG-02] Bot Application Registers Title and Rename Commands
- GIVEN the application builder in `src/bot.py`
- WHEN `build_application` configures command handlers
- THEN `CommandHandler` entries MUST be registered for `title` and `rename`
- AND both commands MUST route to `commands.title_handler`.

#### Scenario: [REG-03] Bot Application Registers Delete Confirmation Callback Pattern
- GIVEN the application builder in `src/bot.py`
- WHEN `build_application` configures callback query handlers
- THEN a `CallbackQueryHandler` MUST be registered with regex pattern `^delete_(confirm|cancel):`
- AND MUST route callbacks to `commands.delete_callback_handler`.

#### Scenario: [REG-04] Post-Init Command Menu Registration Includes Title and Directive Commands
- GIVEN `post_init` in `src/bot.py`
- WHEN `post_init` builds the `BotCommand` list for `application.bot.set_my_commands`
- THEN the command list MUST include `title` along with `plan`, `boost`, `goal`, `grill_me`, `teamwork`, and `learn`
- AND `bot.set_my_commands` MUST be invoked with these commands.

#### Scenario: [ERR-07] Unrecognized Command Prefix Does Not Trigger Directive Routing
- GIVEN an incoming message containing an unregistered command `/unknown_directive test`
- WHEN the bot evaluates application handlers
- THEN directive handlers MUST NOT match
- AND the message MUST route to standard message processing or be ignored without error.

#### Scenario: [ERR-15] Post-Init SetMyCommands Telegram Failure Logs Warning Without Crashing Startup
- GIVEN `post_init` executing during a transient Telegram API outage
- WHEN `application.bot.set_my_commands` raises `TelegramError` or `TimedOut`
- THEN `post_init` MUST catch the exception, log an error
- AND MUST NOT crash the bot application initialization.

#### Scenario: [ERR-16] Malformed Callback Query Pattern Handled Without Uncaught Exception
- GIVEN an incoming callback query with malformed data such as `delete_confirm:not_an_int`
- WHEN `delete_callback_handler` parses the thread ID
- THEN the handler MUST handle the parsing error gracefully, answer the callback query
- AND MUST NOT raise an uncaught `ValueError`.

### Requirement: Deliverable Artifact Capture & Document Upload
The Turn Runner module (`src/turn_runner.py`) and Presentation module (`src/presentation.py`) MUST detect and capture agent-generated deliverable artifacts emitted by tool execution steps, filtering out raw source code modifications while automatically delivering eligible documents, plans, and reports to the Telegram topic via `effective_bot.send_document`. Tool execution events for `write_file`, `write_to_file`, and `edit_file` MUST extract candidate paths from parameters `Path`, `TargetFile`, `path`, and `file_path`. Only files satisfying the Hygienic Artifact Filter (possessing `ArtifactMetadata`, located within `.gemini/.../brain/` or `.scratch/`, or matching deliverable extensions `.md`, `.pdf`, `.png`, `.jpg`, `.svg`, `.html`, `.csv`, `.json` while excluding source code files unless `ArtifactMetadata` is explicitly present) MUST be forwarded upon reaching step state `DONE` with on-disk verification (`p.is_file()`).

#### Scenario: [ART-01] Deliverable Markdown Plan with ArtifactMetadata Triggers Document Upload
- GIVEN an active Subprocess Runner turn executing an agent task
- WHEN a tool step `write_file` or `write_to_file` completes with `state == "DONE"` and contains `ArtifactMetadata` (or targets `.scratch/` or `.gemini/.../brain/` with deliverable extension `.md`)
- THEN `TurnRunner` MUST verify that the target file physically exists on disk (`p.is_file()`)
- AND MUST capture the artifact path in the turn's collected artifacts set
- AND `effective_bot.send_document` MUST upload the file as a Telegram document to the active topic thread.

#### Scenario: [ART-02] Source Code Edit Without ArtifactMetadata Omitted from Document Upload
- GIVEN an active Subprocess Runner turn modifying project source code
- WHEN a tool step `edit_file` or `write_file` modifies a source code file (`.py`, `.ts`, `.js`, `.json`) without `ArtifactMetadata` outside artifact directories
- THEN `TurnRunner` MUST identify the target path as source code
- AND MUST omit the file from Telegram document forwarding
- AND NO `send_document` invocation MUST be executed for the source code edit.

#### Scenario: [ART-03] Completion Safety Net Verifies and Delivers All Collected Artifacts
- GIVEN an active turn that completed execution
- WHEN `TurnRunner.run_turn` reaches completion (`on_complete`)
- THEN it MUST iterate over all collected artifacts in the turn session
- AND MUST re-verify that each artifact file physically exists on disk
- AND MUST guarantee that any deliverable artifact not yet forwarded is delivered via `sink.on_artifact`.

#### Scenario: [EDGE-ART-MISSING] Missing File on Disk Skipped Gracefully Without Raising Exception
- GIVEN a tool execution event reporting a completed `write_file` operation for target path `/tmp/non_existent_artifact.md`
- WHEN `TurnRunner` checks file presence and `p.is_file()` evaluates to `False`
- THEN `TurnRunner` MUST skip artifact upload gracefully
- AND MUST log an advisory warning without interrupting or aborting the active turn stream.

#### Scenario: [EDGE-ART-TRAVERSAL] Path Traversal or Null-Byte Artifact Path Rejected Safely
- GIVEN a tool step reporting a target file path containing path traversal sequences `../../etc/passwd` or null bytes `\x00`
- WHEN `TurnRunner` parses and resolves the artifact target path
- THEN it MUST reject or sanitize the traversal sequence outside allowed project or artifact directories
- AND MUST NOT upload the sensitive host file to Telegram
- AND MUST log a security warning.

#### Scenario: [EDGE-ART-EMPTY] Zero-Byte Empty Artifact Skipped to Prevent Telegram Upload Rejection
- GIVEN a tool execution step creating a 0-byte file on disk
- WHEN `TurnRunner` checks the candidate artifact before forwarding
- THEN it MUST detect that the file size is 0 bytes
- AND MUST skip uploading the empty file to prevent Telegram API `send_document` rejection
- AND MUST log an advisory notice.

#### Scenario: [EDGE-ART-DEDUP] Duplicate Artifact Tool Events Upload Document Exactly Once
- GIVEN an agent turn that emits multiple step events or updates referencing the identical artifact path `/workspace/.scratch/plan.md`
- WHEN `TurnRunner` processes the sequential tool step events
- THEN the artifact path MUST be tracked in `seen_artifacts`
- AND `sink.on_artifact` MUST be invoked exactly once for that artifact path during the turn
- AND duplicate document uploads to the Telegram topic MUST be prevented.

#### Scenario: [ERR-ART-UPLOAD-FAIL] Telegram Document Upload API Failure Handled Cleanly
- GIVEN a verified deliverable artifact ready for delivery to Telegram
- WHEN `effective_bot.send_document` raises `NetworkError`, `TimedOut`, or `TelegramError`
- THEN the exception MUST be caught and logged as an error
- AND active turn execution MUST NOT abort
- AND the Subprocess Runner MUST complete cleanly and deliver its final turn content.

#### Scenario: [ERR-ART-FS-FAIL] Filesystem Permission or Read Error Handled Gracefully Without Aborting Turn
- GIVEN an artifact candidate file created with restricted permissions or locked by another process
- WHEN `TurnRunner` or the Telegram upload helper attempts to inspect or read the file
- THEN any `PermissionError` or `OSError` MUST be caught safely
- AND an error warning MUST be logged
- AND turn processing and milestone streaming MUST continue uninterrupted.

### Requirement: Topic Reasoning Effort Parameter Control (/effort)
The State Database module (`src/db.py`), Command Handler module (`src/handlers/commands.py`), and Turn Runner module (`src/turn_runner.py`) MUST provide topic-level reasoning effort parameter control (`low`, `medium`, `high`) persisted in SQLite and passed to the Antigravity CLI via `--effort <level>`. The `topics` table MUST support an `effort` column (`TEXT DEFAULT 'medium'`) applied via automated database schema migration in `src/db.py`. The Command Handler MUST provide `/effort`, displaying current effort and an `InlineKeyboardMarkup` selection interface when called bare, and validating and updating `topics.effort` in SQLite when invoked with inline arguments or callback queries. The Subprocess Runner MUST retrieve the topic's configured effort and inject `--effort <level>` into the CLI execution arguments.

#### Scenario: [EFF-01] Bare Effort Command Displays Current Setting and Inline Selection Keyboard
- GIVEN an authorized Telegram user inside an active forum topic
- WHEN the user sends a bare `/effort` command without arguments
- THEN the bot MUST query SQLite for the topic's current `effort` setting (defaulting to `'medium'`)
- AND the bot MUST reply with a status message displaying the active effort level
- AND the message MUST include an `InlineKeyboardMarkup` with selectable buttons `[ 🟢 Low ]`, `[ 🟡 Medium ]`, and `[ 🔴 High ]`.

#### Scenario: [EFF-02] Inline Effort Command Updates Setting in SQLite and Confirms to User
- GIVEN an authorized Telegram user inside an active forum topic
- WHEN the user sends `/effort high` (or clicks the `[ 🔴 High ]` inline button)
- THEN the command handler MUST validate `'high'` against allowed effort levels `{'low', 'medium', 'high'}`
- AND MUST persist `effort = 'high'` in the `topics` table of the State Database (`.gateway/state.db`)
- AND MUST reply with a confirmation message informing the user that reasoning effort for this topic has been set to `high`.

#### Scenario: [EFF-03] Subprocess Runner Passes Configured Effort Flag to CLI Invocation
- GIVEN an active topic with `effort = 'high'` in SQLite
- WHEN `TurnRunner.run_turn` constructs the CLI execution command for an incoming turn prompt
- THEN the constructed argument list MUST include `--effort` followed by `high`
- AND the Subprocess Runner MUST spawn the `agy` process with the `--effort high` flag.

#### Scenario: [EFF-04] Interactive Callback Query Updates Effort Setting and Edits Message Inline
- GIVEN an inline effort selection keyboard displayed in an active topic
- WHEN the authorized user clicks the callback button with payload `"effort_set:low"`
- THEN `effort_callback_handler` MUST answer the callback query
- AND MUST update `effort = 'low'` in SQLite for that topic
- AND MUST edit the Telegram status message inline to reflect that reasoning effort is now updated to `low`.

#### Scenario: [EDGE-EFF-INVALID] Invalid Effort Level Argument Warns User Without Mutating Database
- GIVEN an authorized Telegram user inside an active forum topic
- WHEN the user sends `/effort ultra` or an unrecognized effort argument
- THEN the handler MUST reject the invalid value
- AND the existing `effort` setting in SQLite MUST NOT be modified
- AND the bot MUST reply with an explanatory warning listing valid options (`low`, `medium`, `high`).

#### Scenario: [EDGE-EFF-CASE-INSENSITIVE] Effort Command Normalizes Case and Leading Whitespace
- GIVEN an authorized Telegram user inside an active forum topic
- WHEN the user sends `/effort   HIGH  ` with arbitrary casing and whitespace padding
- THEN the command handler MUST strip whitespace and lowercase the input to `"high"`
- AND MUST successfully validate and persist `effort = 'high'` in SQLite
- AND the bot MUST confirm the update to the user.

#### Scenario: [EDGE-EFF-FALLBACK-DEFAULT] Unmigrated or Null Effort Column Defaults Safely to Medium
- GIVEN an existing topic record in SQLite where `effort` is `NULL` or not yet populated
- WHEN `TurnRunner.run_turn` or `db.get_topic` queries the topic configuration
- THEN the system MUST coalesce the value to `'medium'`
- AND MUST pass `--effort medium` to the CLI invocation without error.

#### Scenario: [EDGE-EFF-CALLBACK-STALE] Malformed or Stale Callback Query Payload Handled Gracefully
- GIVEN a callback query received with a malformed payload such as `"effort_set:corrupted_value"` or an empty string
- WHEN `effort_callback_handler` parses the query data
- THEN it MUST reject the invalid payload
- AND MUST answer the callback query with an alert warning the user
- AND the SQLite database MUST NOT be corrupted.

#### Scenario: [ERR-EFF-DB-FAIL] Database Mutation Failure During Effort Update Preserves Session and Notifies User
- GIVEN an authorized user issuing `/effort medium`
- WHEN `db.save_topic` or SQLite execution raises an operational or disk I/O error
- THEN the error MUST be caught and logged
- AND the active topic session and queue MUST NOT crash or be corrupted
- AND the bot MUST reply with an advisory error notice informing the user that the setting could not be saved.

#### Scenario: [ERR-EFF-TG-CALLBACK-FAIL] Telegram Callback Answer Network Failure Preserves Updated Database State
- GIVEN an authorized user clicking an inline effort button
- WHEN `query.answer` or `query.edit_message_text` raises `NetworkError` or `TimedOut`
- THEN the network error MUST be caught and logged
- AND the SQLite database `topics.effort` MUST remain safely committed
- AND the application MUST NOT raise an uncaught exception.
