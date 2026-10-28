# ADR-0012: Quoted and Replied Message Context Extraction with Echo Sanitization

## Context
When interacting with Google Antigravity agents in Telegram via `agy-telemote`, users frequently reply to previous messages—such as previous bot responses, error logs, code snippets, or messages from other group members—using Telegram's native "Reply" or "Quote" interaction.

Previously, `MessageIntake` extracted only the new message payload and ambient client metadata (via ADR-0011 Context Envelope). The referenced message or specific quote was omitted from the prompt, causing several operational issues:
1. **Lost Reference**: When a user responded with "Fix this function" or "What does this error mean?" in reply to a previous turn or code snippet, the agent lacked immediate attention on the exact excerpt referenced.
2. **Manual Copy-Paste Overhead**: Users had to manually copy-paste prior outputs or error logs into their prompts.
3. **Multi-User Group Ambiguity**: In multi-user Supergroup forum topics, cross-user discussions lost context when one member replied to another member's proposal.

## Decision

1. **Adopt XML `<reply_context>` Semantics**:
   - Immediately following the ADR-0011 `<context ... />` envelope, inject an XML `<reply_context id="<id>" sender="<sender>">...</reply_context>` block into `IngestedPrompt.prompt` whenever a message contains a reply or quote:
     ```xml
     <context source="telegram" sender="@alice" chat_type="supergroup" topic="General" message_id="102" />
     <reply_context id="101" sender="assistant">
     def calculate_total(): ... IndexError: list index out of range
     </reply_context>
     Please fix this error.
     ```
   - Attributes (`id`, `sender`) and enclosed text are strictly XML-sanitized via `html.escape(..., quote=True)` to prevent attribute breakout and tag injection.

2. **Extraction Precedence & Multi-Modal Fallback**:
   - **Precedence 1**: Native Telegram Quote (`message.quote.text`). If the user highlighted a specific segment of text in the Telegram client, prioritize that exact excerpt.
   - **Precedence 2**: Full Message Text/Caption (`message.reply_to_message.text` or `message.reply_to_message.caption`).
   - **Precedence 3**: Descriptive Media Fallback. If the replied message is non-text media (e.g. photo, document, voice note) without caption, synthesize a concise placeholder: `[Photo]`, `[Voice Note]`, or `[Document: <filename>]`.

3. **Sender Disambiguation (`sender="assistant"`)**:
   - If the replied message originated from the bot itself (`from_user.is_bot` is True or matching the bot's ID), set `sender="assistant"`.
   - If the message originated from a human user, resolve `sender` to `@username` or sanitized first name (matching ADR-0011 `resolve_sender`).

4. **Budget Bounds & Truncation Guardrail**:
   - Truncate extracted reply text to a maximum of **1,000 characters** (approx. 250 tokens).
   - If the text exceeds 1,000 characters, append `\n... [teks terpotong]` to explicitly notify the agent of truncation without causing token bloat.

5. **Silent Omission for Service & Non-Content Messages**:
   - Telegram service messages (such as `forum_topic_created`, pinned message updates, user joins) or empty messages with no meaningful content MUST be silently omitted. No empty `<reply_context>` block will be generated.

6. **Universal Ingestion Coverage**:
   - Implement the `Reply Extractor` across all intake pathways in `MessageIntake` (`src/intake.py`): plain text, single photo upload, single document upload, voice note transcription, and `AlbumDebouncer` media groups.

7. **Outbound Echo Sanitization**:
   - Extend `clean_agent_response` in `src/formatting.py` with regex masking (`RE_REPLY_CONTEXT_BLOCK`) to strip any reflected `<reply_context>...</reply_context>` blocks from outbound agent responses, preserving any occurrences inside Markdown fenced code blocks.

8. **Configurable Opt-Out**:
   - Provide an optional configuration flag `INJECT_REPLY_CONTEXT: bool = True` in `src/config.py` (governed also by `INJECT_ORIGIN_METADATA`).

## Consequences

- **Positive:** Agent gains immediate, laser-focused situational context on referenced messages and specific user-selected quotes without manual copy-pasting.
- **Positive:** Semantic XML tagging prevents instruction confusion between quoted context and the user's new prompt instructions.
- **Positive:** Disambiguation of `sender="assistant"` allows the LLM to clearly identify its own prior turn responses.
- **Positive:** Truncation at 1,000 characters protects LLM reasoning budget from massive log outputs.
- **Positive:** Outbound Echo Sanitizer prevents internal XML leakage into user chat bubbles.
- **Negative:** Adds a modest token overhead (up to ~250 tokens) on turns that include a reply.
