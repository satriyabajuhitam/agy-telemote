# 05: Command Terminology Sanitization, BadRequest Payload Differentiation & UTF-16 Title Bounding

## Primary Sources & Contract References
- **Master Specification**: [.scratch/dm-threaded-mode-and-topic-identity/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/dm-threaded-mode-and-topic-identity/spec.md)
- **Relevant Research / Docs**: [docs/research/telegram-dm-topics-analysis.md](file:///srv/agy-workspaces/booster/agy-telemote/docs/research/telegram-dm-topics-analysis.md)
- **ADRs**: [docs/adr/0009-adaptive-dm-threaded-mode-and-composite-topic-identity.md](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0009-adaptive-dm-threaded-mode-and-composite-topic-identity.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (`Session`, `Topic`, `Target Project`, `Voice Transcriber`, `Presentation`)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `src/handlers/commands.py` (domain terminology sanitization, `BadRequest` payload vs capability differentiation, UTF-16 title truncation, and `presentation.deliver_text` in `delete_handler`)
  - `src/handlers/topics.py` (UTF-16 title truncation helper usage)
  - `src/handlers/messages.py` (remove dead `_current_bot` global)
  - `tests/test_commands.py` (verify `BadRequest` payload validation preserves session, UTF-16 emoji truncation, and updated strings)
  - `tests/test_ecosystem.py` (assert strict canonical terminology across `src/handlers/commands.py`)
- **Prohibitions (What NOT to do)**:
  - DO NOT use forbidden domain synonyms (`"conversations"`, `"conversation history"`, `"STT Status"`, `"Whisper STT"`) in user-facing messages in `src/handlers/commands.py`; strictly use `"Sessions"`, `"active Session trajectory"`, and `"Voice Transcriber"`.
  - DO NOT trigger a destructive flat DM fallback reset when `create_forum_topic` raises `BadRequest` due to payload/title validation errors (`topic_title_too_long`, `topic_name_invalid`, `name is empty`).
  - DO NOT bypass `presentation.deliver_text` with raw `context.bot.send_message` and manual `.replace("`", "")` in `delete_handler`.
  - DO NOT leave dead mutable globals (`_current_bot`) in `src/handlers/messages.py`.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 1: Fast / Standard` (`flash` class)
- **Recommended Model**: `Gemini 3.8 Flash (High)` (or currently active runtime equivalent)
- **Model Rationale & Fallback**: Bounded handler error classification, deterministic UTF-16 string bounding, presentation adapter wiring, and domain vocabulary assertions. If a task exceeds single-turn capacity, escalate to `Gemini 3.8 Pro`.

## What to build
Eliminate all remaining Standards and Spec review warnings across command, topic, and message handlers:

1. **Canonical Domain Vocabulary Sanitization (`src/handlers/commands.py`)**:
   - In `help_handler` (`lines 61, 66`):
     - Replace `"All conversations here operate directly..."` with `"All Sessions here operate directly..."`.
     - Replace `"• /clear — Reset conversation history in this topic (fresh start)"` with `"• /clear — Reset active Session trajectory in this topic (fresh start)"`.
   - In `clear_handler` (`line 395`):
     - Replace `"🧹 Cleared! Conversation history in this topic has been reset. Ready for a fresh session!"` with `"🧹 Cleared! Active Session trajectory in this topic has been reset. Ready for a fresh Session!"`.
   - In `status_handler` (`lines 548, 554`):
     - Replace `"🖥️ *VPS & STT Status:*"` with `"🖥️ *VPS & Voice Transcriber Status:*"`.
     - Replace `"• Whisper STT: ..."` with `"• Voice Transcriber: ..."`.
2. **UTF-16 Code Unit Topic Title Bounding (`src/handlers/commands.py`, `src/handlers/topics.py`)**:
   - Telegram Bot API measures forum topic titles in UTF-16 code units (1–128 UTF-16 code units, i.e. 256 bytes in `utf-16-le`), where astral emojis count as 2 units each.
   - Implement a shared or helper truncation function `truncate_topic_title(title: str, max_utf16_units: int = 128) -> str` using `title.encode("utf-16-le")[: max_utf16_units * 2].decode("utf-16-le", errors="ignore")` and apply it in `new_handler`, `topic_created_handler`, and `topic_edited_handler`.
3. **`BadRequest` Payload vs. Capability Error Differentiation (`src/handlers/commands.py:new_handler`)**:
   - When `context.bot.create_forum_topic` raises `BadRequest as e`:
     - Inspect `err_msg = str(e).lower()`.
     - If `err_msg` indicates a topic title/payload validation error (e.g. `"topic_title"`, `"topic_name"`, `"name is empty"`, `"title is too long"`), log a warning, reply `"⚠️ Invalid topic title. Active Session preserved; please retry with a valid title."`, and `return` immediately without resetting the active Session.
     - Otherwise (e.g. `"chat is not a forum"`, `"topics are not enabled"`, `"forum_closed"`, `"not enough rights"`), proceed with the terminal flat DM fallback reset.
4. **Presentation Layering & Dead Code Cleanup (`src/handlers/commands.py`, `src/handlers/messages.py`)**:
   - In `delete_handler`, replace the raw `context.bot.send_message` + manual backtick stripping fallback block with `await deliver_text(context.bot, chat_id, 0, del_msg)`.
   - In `src/handlers/messages.py`, remove the unused `_current_bot` module global and its assignment in `message_router`.

**Blocked by:** Ticket 04

**Status:** completed

## Acceptance Criteria
- [x] `src/handlers/commands.py` contains zero occurrences of `"conversation history"`, `"All conversations"`, `"STT Status"`, or `"Whisper STT"`, strictly using `"Session"` and `"Voice Transcriber"`.
- [x] Topic titles containing 65+ surrogate-pair emojis (4-byte Unicode characters) are cleanly truncated to at most 128 UTF-16 code units (`<= 256` bytes in `utf-16-le`) without raising `UnicodeDecodeError`.
- [x] When `create_forum_topic` raises `BadRequest("Topic_title_too_long")` or `BadRequest("Topic_name_invalid")`, `new_handler` preserves the active Session in SQLite and notifies the user instead of wiping the Session in-place.
- [x] `delete_handler` delivers its confirmation message via `deliver_text` and `_current_bot` is removed from `src/handlers/messages.py`.
- [x] `tests/test_ecosystem.py` and `tests/test_commands.py` assert all new invariants, and `.venv/bin/pytest` and `.venv/bin/ruff check .` pass with zero failures and zero warnings.
