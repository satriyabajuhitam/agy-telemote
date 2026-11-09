# ADR-0015: Threaded Root Ingestion Barrier and Command Greeting Filter

## Context
With the introduction of Telegram Threaded Mode for 1-on-1 Bot DMs (ADR-0009) and Forum Supergroups, users interact with `agy-telemote` across isolated Topic tabs. However, the client interface in Telegram maintains an "All" / overview tab representing the topic-less root container (`thread_id = 0` / `message_thread_id = None`).

Empirical investigation into recent user sessions revealed critical operational defects in this interaction model:
1. **Unintended Prompt Ingestion in Root**: When a user typed a prompt from the "All" view, Telegram's client automatically spawned a new forum topic (`forum_topic_created`) while simultaneously transmitting the message with `message_thread_id = None`. In `src/handlers/messages.py`, the fallback `thread_id = msg.message_thread_id or 0` registered `thread_id = 0` as a `"General"` topic, set a `⚡` reaction, delivered a `🤔 Thinking...` status bubble, and spawned a full Subprocess Runner turn in the root overview stream.
2. **Topic Proliferation via Command Messages**: When attempting to cancel or control the runaway root turn, users typed `/stop` into the "All" view. The Telegram client treated this text as a request to create a new topic named `'/stop'`. The `topic_created_handler` in `src/handlers/topics.py` indiscriminately greeted every new topic with the `🤖 Antigravity Telemote ... Status: 🟢 Ready` template, resulting in confusing phantom command topics.
3. **Session Disconnection**: The legitimate newly created topic remained stranded with only a welcome greeting, while the actual user prompt was consumed in the root thread 0.

## 3-Gate Evaluation
1. **Hard to Reverse**: Changing routing semantics between flat DM fallback and threaded root ingestion alters how every incoming message is classified and persisted in `state.db`.
2. **Surprising Without Context**: Developers might expect all incoming text messages to be routed to `MessageIntake`; silently dropping root prompts when Threaded Mode is active requires explicit architectural intent.
3. **Real Trade-Off**: Users in Threaded Mode cannot execute scratch turns directly in the "All" tab—they must open or create a dedicated topic tab. In exchange, the overview stream remains pristine, stray turns are prevented, and token/quota waste is eliminated.

## Decision
1. **Establish the Topic Ingestion Barrier in `message_router`**:
   - Check whether Threaded Mode is active on the bot (`context.bot.has_topics_enabled` or `effective_chat.is_forum`).
   - If Threaded Mode is active and `msg.message_thread_id` is `None` (or `thread_id == 0`), silently ignore incoming non-command messages (text, voice, photo, document).
   - Do NOT emit `⚡` reactions, do NOT deliver `🤔 Thinking...` status bubbles, and do NOT dispatch to `topic_queue`.
   - Preserve flat DM compatibility: If Threaded Mode is disabled, retain the existing fallback routing to `thread_id = 0`.
2. **Preserve Root Administrative Commands**:
   - Administrative and status commands (`/start`, `/help`, `/new`, `/status`, `/quota`, `/switch`) remain fully operational when invoked from the Threaded Root (`thread_id = 0`), allowing users to inspect bot health or initiate `/new` sessions from the root container.
3. **Implement the Topic Greeting Filter in `topics.py`**:
   - In `topic_created_handler`, evaluate the sanitized topic name.
   - If `raw_name` starts with `/` or matches any registered bot command alias (`/stop`, `/new`, `/start`, `/clear`, `/help`, `/status`, etc.), suppress the automated template greeting (`🤖 Antigravity Telemote ... Status: 🟢 Ready`).
   - For standard user-named topics, deliver the welcome message as normal.

## Consequences
- **Positive:** Eliminates accidental turn executions, `🤔 Thinking...` status bubbles, and runaway processes in the Telegram "All" overview tab.
- **Positive:** Stops the creation of phantom welcome greetings when users type slash commands in the root tab.
- **Positive:** Fully preserves flat DM fallback for bots without Threaded Mode enabled.
- **Negative:** Non-command messages typed in the "All" tab in Threaded Mode will not receive an AI response (prompt must be sent inside a dedicated topic).
