# ADR-0013: Interactive Prompt Directives, Topic Title Synchronization, and Deletion Confirmation Gate

## Context
Google Antigravity provides powerful directive slash commands (`/plan`, `/boost`, `/goal`, `/grill-me`, `/teamwork`, `/learn`) that guide agent reasoning modes and workflows. In `agy-telemote`, integrating these directives via Telegram encountered three architectural and UX challenges:

1. **Telegram Menu Click Transmit Behavior**:
   When commands are registered in Telegram's `BotCommand` menu (`set_my_commands`), clicking a menu item transmits the command string immediately without arguments. For directives requiring an instruction payload (e.g. `/plan <prompt>`), transmitting an empty command either failed or wasted LLM turns asking basic clarification questions.
2. **CLI Leading-Token Invariant vs. Context Envelope Placement**:
   Antigravity CLI detects slash-command directives only when the leading character of the prompt is `/` (`strings.HasPrefix(prompt, "/")`). Under ADR-0011 (`<context ... />`) and ADR-0012 (`<reply_context ...>`), prepending metadata envelopes placed XML tags at index 0, blinding the CLI parser to directives and treating them as standard prompt text.
3. **Accidental Deletion Risk**:
   The `/delete` command immediately drained the topic queue, purged the conversation from the Antigravity session store, and deleted the topic record from SQLite. An accidental click from the Telegram popup menu could irreversibly destroy an active session without warning.
4. **Session Renaming Lack of Visual Sync**:
   Topic titles stored in SQLite could not be dynamically renamed via Telegram, and changes did not reflect in Telegram's forum topic tabs.

## Decision

### 1. Interactive Prompt Directives via `ForceReply` & Ephemeral Pending State
- For directives (`/plan`, `/boost`, `/goal`, `/grill_me`, `/teamwork`, `/learn`):
  - **Inline Prompt Path**: If the user provides text arguments (e.g. `/plan Design auth module`), normalize and dispatch immediately without prompting.
  - **Reply-Coupled Path**: If the user sends a bare directive as a reply to an existing message, treat the replied message as the prompt payload and dispatch immediately.
  - **Interactive `ForceReply` Path**: If sent with no arguments and no reply, respond immediately (<100ms, 0 tokens) with a tailored `ForceReply(selective=True)` prompt focusing the user's Telegram input bar.
  - **Pending Directive Tracker**: Record an in-memory `Pending Directive` associated with `(chat_id, thread_id)` with a **5-minute TTL**. The next incoming turn (text, voice note, photo, or document caption) in that topic automatically inherits the directive prefix and clears the pending state.

### 2. Leading Token Assembly Invariant
- Restructure `_assemble_prompt` in `src/intake.py` so that when a directive is present, the directive prefix is anchored at token index 0:
  ```text
  /{directive} <context source="telegram" sender="@user" chat_type="private" topic="General" message_id="123" />
  <reply_context id="101" sender="assistant">...</reply_context>

  <User Instruction / Audio Transcription / Caption>
  ```
- **Syntax Normalization**:
  - Map Telegram-compliant command names to Antigravity CLI format: `/grill_me` $\rightarrow$ `/grill-me`, `/teamwork` $\rightarrow$ `/teamwork-preview`.
  - Strip bot username mentions (e.g. `/plan@MyBot <prompt>` $\rightarrow$ `/plan <prompt>`).

### 3. Two-Step Confirmation Gate for `/delete`
- When `/delete` is invoked in a topic, do not execute deletion immediately. Instead, send an inline confirmation keyboard:
  ```text
  ⚠️ Apakah Anda yakin ingin menghapus topik ini dan seluruh memori sesinya?
  [ 🗑️ Ya, Hapus ]   [ ❌ Batal ]
  ```
- Execution of topic drain, conversation deletion via `agentapi`, and SQLite purge is strictly gated on the callback query from `[ 🗑️ Ya, Hapus ]`. The `[ ❌ Batal ]` button deletes the prompt message cleanly.

### 4. Topic Title Synchronization (`/title`, `/rename`)
- Provide `/title <name>` (with alias `/rename <name>`).
- Update `topic_name` in `.gateway/state.db`.
- If operating in a Supergroup Forum Topic, call Telegram API `bot.edit_forum_topic(chat_id, thread_id, name=new_title)` to synchronize the visual tab name in Telegram.
- If called without arguments, respond with `ForceReply` asking for the new title.

## Consequences

- **Positive**: Seamless Telegram menu interaction: users can tap `/plan`, `/boost`, etc. and immediately type or speak their prompt via `ForceReply` without token waste.
- **Positive**: Directives reliably trigger Antigravity CLI slash command workflows due to index-0 string placement.
- **Positive**: Safeguards active sessions and topic queues against accidental deletion via the Confirmation Gate.
- **Positive**: Bidirectional topic title synchronization between Telegram UI and SQLite state.
- **Negative**: Requires managing an ephemeral in-memory dictionary for pending directive states per topic (mitigated by 5-minute TTL auto-pruning).
