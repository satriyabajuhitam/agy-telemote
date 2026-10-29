# ADR-0014: Interactive Topic Title Synchronization, Deliverable Artifact Delivery, and Reasoning Effort Control

## Context
Following real-world testing of Telegram chat interactions in `agy-telemote`, three critical operational and architectural gaps were identified:

1. **Topic Title Rename Interception & Hallucination Leakage**:
   When `/title` was invoked without arguments, the bot responded with a `ForceReply` asking for a new topic title. However, the gateway lacked an interception state for the user's subsequent reply. Consequently, the user's reply was treated as standard prompt text, wrapped in `<USER_REQUEST>`, and dispatched to the LLM agent. The LLM then conversationalized a confirmation ("Topik di-rename jadi..."), while the underlying Telegram forum topic API (`editForumTopic`) was never invoked and the SQLite database was never updated. Additionally, invoking `/new` without arguments created a topic with a fallback name and similarly lacked a mechanism to assign a title via reply.
2. **Undetected Agent Artifacts & Telegram Delivery Failure**:
   The Turn Runner's artifact detection logic was restricted to legacy tool signatures (`tool_name == "write_to_file"` with parameter `TargetFile`). Modern Antigravity CLI agents use `write_file` and `edit_file` with the `Path` parameter. Because of this mismatch, generated artifacts (such as implementation plans, markdown designs, reports, and diagrams) were never detected. The agent emitted `file:///...` links in the chat text which are inaccessible from Telegram mobile/desktop clients, while the Telegram document delivery sink (`send_document`) was never triggered.
3. **Missing Reasoning Effort Control (`/effort`)**:
   Users had no mechanism to adjust the model's reasoning effort per topic (low, medium, high), despite being a planned capability in `docs/ROADMAP.md` (Fase 2).

## Decision

### 1. Interactive Topic Title Interception via `PendingActionTracker`
- Introduce a `PendingActionTracker` (or extend `PendingDirectiveTracker`) with a 5-minute TTL to track pending administrative actions, specifically `PENDING_TITLE_RENAME` bound to `(chat_id, thread_id)`.
- When `/title` is called without arguments:
  - Record `PENDING_TITLE_RENAME` for the topic.
  - Send the `ForceReply` prompt message.
- In `MessageIntake.handle_message`:
  - Before assembling the prompt envelope or dispatching to the LLM, check if `PENDING_TITLE_RENAME` is active for the topic (or if the message is a reply to the title prompt).
  - If active, **intercept the message**:
    1. Sanitize and truncate the new title (UTF-16 safe, 128 units).
    2. Persist the updated `topic_name` in `.gateway/state.db`.
    3. If `thread_id > 0`, call Telegram API `bot.edit_forum_topic(chat_id, thread_id, name=new_title)`.
    4. Send confirmation: `🏷️ Topic title updated to <sanitized_title>`.
    5. Clear the pending state and **terminate turn processing immediately** without dispatching to the LLM (0 token cost, eliminating conversational hallucination).
- For `/new`:
  - When invoked with inline arguments (`/new <title>`), preserve immediate topic creation with the designated title.
  - When invoked bare (`/new`), retain immediate topic creation with the fallback name, but automatically register `PENDING_TITLE_RENAME` on the newly created thread and include a title prompt prompt so the initial message in the new topic can name it cleanly.

### 2. Deliverable Artifact Capture & Hygienic Document Upload
- Update `TurnRunner` to inspect tool events for `write_file`, `write_to_file`, and `edit_file`.
- Extract file paths across candidate parameter keys: `Path`, `TargetFile`, `path`, and `file_path`.
- **Hygienic Artifact Filter**:
  To prevent polluting the Telegram chat with raw source code edits (`.py`, `.ts`, config files), only forward files as Telegram documents (`effective_bot.send_document`) if:
  1. The tool parameters contain `ArtifactMetadata` (the canonical Antigravity artifact descriptor), OR
  2. The target path resides within an artifact/brain directory (`.gemini/.../brain/` or `.scratch/`), OR
  3. The file extension is a designated deliverable format (`.md`, `.pdf`, `.png`, `.jpg`, `.svg`, `.html`, `.csv`, `.json`), excluding source code files unless `ArtifactMetadata` is present.
- **Verification on Completion**:
  Execute `_forward_artifact` when the tool step reaches `state == "DONE"` and verify that the file physically exists on disk (`p.is_file()`). In addition, re-verify all collected artifacts during `on_complete` as a safety net.

### 3. Topic Reasoning Effort Parameter Control (`/effort`)
- Extend the `topics` table schema in `.gateway/state.db` with an `effort` column (`TEXT DEFAULT 'medium'`).
- Provide `/effort` command:
  - When called bare, display the current effort setting and inline buttons `[low] [medium] [high]`.
  - When called with arguments (`/effort <low|medium|high>`), validate against allowed levels, update SQLite `topics.effort`, and confirm to the user.
- In `TurnRunner`, retrieve the topic's configured `effort` and pass the `--effort <level>` flag to the `agy` CLI process.

## Consequences

- **Positive**: Eliminates LLM title rename hallucinations and ensures the actual Telegram forum topic tab reflects the requested title.
- **Positive**: Native delivery of plans, reports, and diagrams as accessible Telegram documents without chat spam from source code edits.
- **Positive**: Granular control over model reasoning depth per topic tab via `/effort`.
- **Negative**: Adds an interception branch in `MessageIntake` that bypasses normal prompt assembly for administrative states.
- **Negative**: Requires a lightweight database schema migration for the `effort` column.
