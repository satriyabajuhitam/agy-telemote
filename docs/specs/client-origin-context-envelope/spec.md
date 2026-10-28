# Spec: Client Origin Context Envelope and Echo Sanitization

Domain: client-origin-context-envelope
Status: ready-for-agent

## Context & Motivation
Antigravity Telemote (`agy-telemote`) bridges remote Telegram interactions to Google Antigravity CLI agent executions running on a host environment. During turn execution, the Subprocess Runner invokes the standalone `agy` CLI using the `-p "<prompt>"` execution interface. Previously, prompts were forwarded verbatim without ambient execution metadata, leaving the underlying agent unaware of its operational runtime context.

In Telegram group chats and Supergroups utilizing forum topics, this absence of ambient context produced four key operational deficiencies (ADR-0011):
1. **Source Ignorance**: The agent could not tailor its output, formatting, or behavioral assumptions to the Telegram medium (e.g. recognizing that it is operating in a remote chat interface rather than a local interactive terminal).
2. **Multi-User Ambiguity**: In multi-user Supergroup topics, incoming turns appeared indistinguishable, making it impossible for the agent to know which user initiated a request or command.
3. **Reference Disconnect**: Without message or topic identifiers in the prompt payload, the agent could not correlate requests with specific Telegram messages or topic threads.
4. **Echo Vulnerability**: Prior art in related gateway ecosystems (e.g., OpenClaw) demonstrated that poorly isolated metadata injection blocks could leak or echo back into outbound user responses if not strictly encapsulated and defensively sanitized.

To resolve these issues, ADR-0011 establishes the **Client Origin Context Envelope** architecture:
- On every turn, `MessageIntake` (`src/intake.py`) encapsulates ambient execution metadata into an XML `<context ... />` block prepended to `IngestedPrompt.prompt`:
  ```xml
  <context source="telegram" sender="@username" chat_type="supergroup" topic="General" message_id="123" />
  ```
- All user-controlled metadata attributes (`sender`, `topic`) are treated as untrusted boundaries and strictly XML-escaped via `html.escape(..., quote=True)` to prevent attribute injection.
- Outbound responses are filtered in `clean_agent_response` (`src/formatting.py`) to defensively strip any reflected `<context ... />` or `<context>...</context>` tags prior to Telegram delivery.
- A configurable opt-out flag `INJECT_ORIGIN_METADATA: bool = True` is provided in `src/config.py`.

---

## Requirements
### Requirement: Context Envelope Synthesis Across Intake Message Types
The `MessageIntake` module (`src/intake.py`) MUST synthesize and prepend a structured XML Context Envelope to `IngestedPrompt.prompt` on every turn across all intake message pathways, including plain text, single document uploads, single photo uploads, voice notes, and media albums.

#### Scenario: [ENV-01] Text Message Context Envelope Generation
- GIVEN an incoming Telegram text message in a Supergroup forum topic
- AND the message has `chat.type = "supergroup"`, `message_thread_id = 42`, `message_id = 101`
- AND the sender has `from_user.username = "alice"`
- AND the topic name is `"Feature Development"`
- WHEN `MessageIntake.handle_message` processes the text message `"Please build the auth module"`
- THEN `on_ingested` MUST receive an `IngestedPrompt` whose `prompt` starts with:
- AND the original user text `"Please build the auth module"` MUST immediately follow the context envelope separated by a newline.

#### Scenario: [ENV-02] Single Document and Photo Upload Envelope Synthesis
- GIVEN an incoming Telegram message containing a single document or photo
- AND the message has `chat.type = "group"`, `message_id = 205`, and sender `from_user.username = "bob"`
- AND the message includes an optional caption `"Review schema changes"`
- WHEN `MessageIntake.handle_message` downloads the media file to `target_path`
- THEN `on_ingested` MUST receive an `IngestedPrompt` whose `prompt` starts with:
- AND the synthesized media prompt referencing `target_path` and caption MUST follow the context envelope.

#### Scenario: [ENV-03] Voice Note Transcription Envelope Synthesis
- GIVEN an incoming Telegram voice note message with `message_id = 309`, `chat.type = "supergroup"`, and sender `from_user.username = "carol"`
- AND voice transcription is enabled and produces transcribed text `"deploy to staging now"`
- WHEN `MessageIntake.handle_message` completes speech-to-text processing
- THEN `on_ingested` MUST receive an `IngestedPrompt` whose `prompt` begins with:
- AND the transcribed audio text `"deploy to staging now"` MUST follow the context envelope.

#### Scenario: [ENV-04] Media Album Ingestion Envelope Synthesis
- GIVEN an incoming Telegram media group (album) containing multiple items with `media_group_id = "album_99"`
- AND the leading message has `message_id = 401`, `chat.type = "supergroup"`, and sender `from_user.username = "dave"`
- WHEN `AlbumDebouncer._flush_buffer` aggregates the uploaded files and combined caption
- THEN `on_ingested` MUST receive an `IngestedPrompt` whose `prompt` begins with:
- AND the multi-file inventory prompt MUST follow the context envelope.

#### Scenario: [EDGE-01] Flat DM and Missing User Attributes Fallback
- GIVEN an incoming Telegram message in a private direct message (`chat.type = "private"`)
- AND `message_thread_id` is 0 or None
- AND `from_user.username` is None, but `from_user.first_name = "Eve"`
- WHEN `MessageIntake.handle_message` processes the message
- THEN the synthesized context envelope MUST contain:

#### Scenario: [EDGE-05] Empty or Whitespace-Only Text Body After Envelope Prepending
- GIVEN an incoming Telegram text message containing only whitespace or empty string
- WHEN `MessageIntake.handle_message` evaluates the payload
- THEN `on_ingested` MUST NOT be invoked with an empty user instruction
- AND the message MUST be dropped without enqueuing a turn containing solely the context envelope.

#### Scenario: [ERR-03] Media Album Partial Download Failure and Debouncer Concurrency
- GIVEN an incoming Telegram media group with 3 items where 1 item fails to download due to a network timeout
- AND the items have differing captions or sender fields across the batch
- WHEN `AlbumDebouncer._flush_buffer` triggers after the debounce window
- THEN the synthesized prompt MUST prepend the single authoritative `<context ... />` envelope using the leading message metadata
- AND the prompt body MUST contain the successful file list and the download failure warning note `[Catatan: Gagal mengunduh 1 lampiran]`
- AND no duplicate or partial context envelopes MUST be generated.

### Requirement: Strict Untrusted Attribute Sanitization & Security Boundary
The `MessageIntake` module (`src/intake.py`) MUST treat all user-controlled metadata attributes (`sender`, `topic`) as untrusted edge data and strictly escape XML special characters (`"`, `'`, `<`, `>`, `&`) using `html.escape(..., quote=True)` before injecting attributes into the `<context ... />` envelope.

#### Scenario: [SEC-01] XML Attribute Breakout Neutralization
- GIVEN an incoming message where the sender display name contains XML breakout characters:
- WHEN `MessageIntake` constructs the Context Envelope
- THEN all quotes, ampersands, and angle brackets MUST be escaped into their corresponding XML entities (`&quot;`, `&amp;`, `&lt;`, `&gt;`)
- AND the envelope MUST NOT contain unescaped attribute boundaries or malformed XML tags.

#### Scenario: [SEC-02] Control Character and Newline Sanitization
- GIVEN an incoming message where sender or topic metadata contains embedded newlines (`\n`, `\r`) or tab characters (`\t`)
- WHEN `MessageIntake` constructs the Context Envelope
- THEN internal newlines and control whitespace MUST be stripped or replaced with single spaces
- AND the entire `<context ... />` tag MUST remain on a single well-formed header line.

#### Scenario: [ERR-01] Null Byte Injection Containment
- GIVEN an incoming message with a sender display name or topic string containing null bytes (`\x00`)
- WHEN `MessageIntake` processes the metadata
- THEN the null bytes MUST be stripped before attribute XML formatting
- AND the resulting context envelope MUST remain valid XML.

#### Scenario: [EDGE-02] Anonymous or Missing Sender Fallback
- GIVEN an incoming message where `from_user` is None, or where both `username` and `first_name` are empty strings
- WHEN `MessageIntake` constructs the Context Envelope
- THEN `sender` attribute MUST fallback to `"unknown"`
- AND the envelope MUST remain well-formed: `<context source="telegram" sender="unknown" ... />`.

#### Scenario: [EDGE-06] Whitespace-Only Topic or Empty String Attribute Fallback
- GIVEN an incoming message where the forum topic name is an empty string or whitespace-only (e.g. `"   "`)
- WHEN `MessageIntake` constructs the Context Envelope
- THEN the `topic` attribute MUST fallback to `"General"`
- AND the envelope MUST NOT contain empty or whitespace-padded attribute values like `topic=""` or `topic="   "`.

#### Scenario: [ERR-05] Attribute Length Overflow Truncation
- GIVEN an incoming message where the sender display name or forum topic string exceeds 256 characters (e.g., a 1000-character prompt-stuffing payload)
- WHEN `MessageIntake` constructs the Context Envelope
- THEN the oversized attribute string MUST be safely truncated to at most 256 characters before XML entity escaping
- AND the envelope MUST remain well-formed XML without unbounded token bloat.

### Requirement: Configurable Context Envelope Opt-Out
The configuration system (`src/config.py`) and `MessageIntake` module MUST provide an `INJECT_ORIGIN_METADATA: bool` configuration flag (defaulting to `True`) allowing administrators to disable metadata injection without disrupting turn execution.

#### Scenario: [CFG-01] Default Enabled Context Envelope Injection
- GIVEN the default environment configuration where `INJECT_ORIGIN_METADATA` is not set in `.env`
- WHEN `src.config.INJECT_ORIGIN_METADATA` is evaluated
- THEN it MUST evaluate to `True`
- AND incoming messages processed by `MessageIntake` MUST include the `<context ... />` envelope.

#### Scenario: [CFG-02] Explicit Opt-Out Disabling of Metadata Injection
- GIVEN an environment with `INJECT_ORIGIN_METADATA=false` (or `"0"`, `"no"`)
- WHEN `MessageIntake.handle_message` processes an incoming text, media, or voice message
- THEN `IngestedPrompt.prompt` MUST NOT contain the `<context ... />` envelope
- AND `IngestedPrompt.prompt` MUST contain only the original user prompt or media intake prompt verbatim.

#### Scenario: [EDGE-03] Resilient Boolean Parsing of Environment Flag
- GIVEN environment variable values with leading/trailing whitespace or mixed capitalization (e.g., `" True "`, `"1"`, `"YES"`, `"False"`, `"no"`)
- WHEN `src/config.py` initializes `INJECT_ORIGIN_METADATA`
- THEN truthy values MUST resolve to boolean `True` and falsy values MUST resolve to boolean `False`.

#### Scenario: [ERR-04] Corrupted or Non-Boolean Environment Configuration Fail-Safe
- GIVEN an environment where `INJECT_ORIGIN_METADATA` is set to an unparseable or unrecognized value (e.g., `"invalid_state"`, `"disabled"`, `"2"`, or malformed characters)
- WHEN `src/config.py` initializes the configuration flag
- THEN it MUST safely log a warning and fail-safe to `True` (default enabled)
- AND `MessageIntake` MUST proceed with metadata injection without raising an unhandled exception or halting turn execution.

### Requirement: Outbound Echo Sanitization in Response Formatting
The formatting module (`src/formatting.py: clean_agent_response`) MUST detect and strip any echoed Context Envelope tags (self-closing `<context ... />` or paired `<context>...</context>` blocks) from agent responses before delivering turn results to Telegram, preventing internal envelope leaks into user chat bubbles.

#### Scenario: [ECHO-01] Self-Closing Context Envelope Stripping
- GIVEN an agent turn response where the model reflected the envelope header:
- WHEN `clean_agent_response` processes the text
- THEN the `<context ... />` tag MUST be completely removed
- AND the returned text MUST be:

#### Scenario: [ECHO-02] Paired Context Block Stripping
- GIVEN an agent turn response containing paired context tags:
- WHEN `clean_agent_response` processes the text
- THEN both the `<context>` and `</context>` tags and any metadata enclosed within them MUST be stripped
- AND the returned text MUST be:

#### Scenario: [ECHO-03] Multi-Line and Whitespace Resilient Sanitization
- GIVEN an agent turn response where the echoed context tag spans multiple lines with variable whitespace:
- WHEN `clean_agent_response` processes the text
- THEN the multi-line tag MUST be stripped
- AND the user-facing text `"All tests passed."` MUST be preserved intact.

#### Scenario: [ERR-02] Malformed or Incomplete Echo Boundary Handling
- GIVEN an agent turn response containing a stray closing tag `</context>` or unclosed `<context` fragment
- WHEN `clean_agent_response` processes the text
- THEN stray `</context>` tags MUST be purged
- AND conversational text around it MUST NOT be truncated or corrupted.

#### Scenario: [EDGE-04] Markdown and Code Block Disambiguation
- GIVEN an agent turn response explaining context envelopes to the user within a markdown fenced code block:
- WHEN `clean_agent_response` processes the response
- THEN the context envelope inside the fenced code block MUST be preserved
- AND any un-fenced top-level echoed envelope outside the code block MUST be stripped.

#### Scenario: [EDGE-07] Pure-Envelope Echo Response Sanitization
- GIVEN an agent turn response where the model reflected ONLY the `<context ... />` envelope with no conversational text:
- WHEN `clean_agent_response` processes the text
- THEN `clean_agent_response` MUST return an empty string `""` without errors or stray whitespace.

#### Scenario: [ERR-06] Idempotency Under Repeated Sanitization Passes
- GIVEN an agent turn response containing echoed context envelopes, internal thinking tags, and user markdown text
- WHEN `clean_agent_response` is executed on the output multiple consecutive times (`clean_agent_response(clean_agent_response(text))`)
- THEN subsequent passes MUST produce the exact same sanitized string without mutating or degrading markdown formatting or user code.

### Requirement: Quoted and Replied Message Context Extraction Across Intake Pathways
The Intake module (`src/intake.py`) MUST inspect incoming Telegram messages across all intake pathways (plain text, single document, single photo, voice note transcription, and media album aggregation), extract quoted or referenced message context via the `Reply Extractor`, and synthesize an XML `<reply_context id="<id>" sender="<sender>">...</reply_context>` block placed immediately following the `<context ... />` envelope within `IngestedPrompt.prompt`.

#### Scenario: [REP-01] Text Message with Native Telegram Quote Extraction
- GIVEN an incoming Telegram text message in a Supergroup forum topic
- AND the message contains a native Telegram quote object (`message.quote`) with text `"def calculate_total(): return items[0]"`
- AND the message is replying to message ID 101 sent by user `@alice`
- WHEN `MessageIntake.handle_message` evaluates the text message `"Please fix this index error"`
- THEN `on_ingested` MUST receive an `IngestedPrompt` whose `prompt` begins with the `<context ... />` envelope immediately followed by:
- AND the user prompt `"Please fix this index error"` MUST follow the `<reply_context>` block separated by a newline
- AND the native quote text MUST take precedence over the full replied message text if both are present in the Telegram update payload.

#### Scenario: [REP-02] Text Message with Full Replied Message Text Fallback
- GIVEN an incoming Telegram text message replying to prior message ID 202
- AND the incoming message contains `message.reply_to_message` with text `"Server failed to start on port 8080: Address already in use"`
- AND the incoming message contains no native quote object (`message.quote` is None)
- AND the replied message was sent by user `@bob`
- WHEN `MessageIntake.handle_message` processes the user prompt `"How do I kill the old process?"`
- THEN `on_ingested` MUST receive an `IngestedPrompt` containing:
- AND the `<reply_context>` block MUST be positioned immediately after `<context ... />` and before the user instruction.

#### Scenario: [REP-03] Non-Text Media Reply with Descriptive Placeholder Fallback
- GIVEN an incoming Telegram message replying to message ID 303
- AND the replied message contains no text or caption, but contains a photo attachment
- AND in a separate case, a replied message contains a document named `"schema.sql"` with no caption
- AND in a third case, a replied message contains an audio voice note with no caption
- WHEN `MessageIntake.handle_message` extracts reply context for these messages
- THEN for the photo reply, the body of `<reply_context id="303" ...>` MUST be `[Photo]`
- AND for the document reply, the body of `<reply_context>` MUST be `[Document: schema.sql]`
- AND for the voice note reply, the body of `<reply_context>` MUST be `[Voice Note]`
- AND if a media reply contains a non-empty caption, the caption text MUST be used instead of the bracketed placeholder.

#### Scenario: [REP-04] Bot Output Replied Message Disambiguation (sender="assistant")
- GIVEN an incoming Telegram message replying to message ID 404
- AND the replied message was generated by the bot (`reply_to_message.from_user.is_bot` is True or `from_user.id` matches the current bot ID)
- AND the replied message text is `"I have updated src/auth.py with JWT verification."`
- WHEN `MessageIntake.handle_message` constructs the reply context
- THEN the `sender` attribute in `<reply_context>` MUST be set to `"assistant"`
- AND the resulting tag MUST be `<reply_context id="404" sender="assistant">`
- AND human senders MUST resolve to their `@username` or sanitized first name per `resolve_sender`.

#### Scenario: [REP-05] Length Truncation at 1,000 Characters with Warning Suffix
- GIVEN an incoming Telegram message replying to message ID 505 containing a lengthy log dump of 2,500 characters
- WHEN `MessageIntake.handle_message` processes the reply context
- THEN the extracted text within `<reply_context>` MUST be truncated to exactly 1,000 characters
- AND the truncation warning suffix `\n... [teks terpotong]` MUST be appended immediately after the 1,000th character
- AND the total enclosed text within `<reply_context>` MUST NOT exceed 1,000 characters plus the length of the warning suffix
- AND message content of 1,000 characters or fewer MUST NOT have any truncation suffix appended.

#### Scenario: [REP-06] Universal Intake Channel Reply Coverage (Document, Photo, Voice Note, Album)
- GIVEN incoming Telegram messages with replies across all supported intake channels:
- AND `INJECT_REPLY_CONTEXT` is True in `src/config.py` and `INJECT_ORIGIN_METADATA` is True
- WHEN `MessageIntake` and `AlbumDebouncer` dispatch their respective `IngestedPrompt` objects
- THEN each dispatched prompt MUST include `<reply_context>` with the respective replied message context placed between `<context ... />` and the synthesized file/audio instruction
- AND if `INJECT_REPLY_CONTEXT` is set to False in `src/config.py`, no `<reply_context>` block MUST be injected across any channel while `<context ... />` remains intact
- AND if `INJECT_ORIGIN_METADATA` is False, both `<context ... />` and `<reply_context>` MUST be omitted.

#### Scenario: [EDGE-08] Silent Omission for Telegram Service Messages and Empty Replies
- GIVEN an incoming Telegram message where `reply_to_message` is a Telegram service notification (e.g. `forum_topic_created`, `message_auto_delete_timer_changed`, pinned message notice, or user join/leave)
- WHEN `MessageIntake.handle_message` evaluates the reply structure
- THEN the `Reply Extractor` MUST silently omit the reply context
- AND `IngestedPrompt.prompt` MUST NOT contain an empty `<reply_context></reply_context>` tag or malformed empty block.

#### Scenario: [SEC-03] XML Entity Escaping in Reply Context Body and Attributes
- GIVEN a replied message where the sender name contains XML characters `Mallory "Admin" <script>&foo`
- AND the replied message body contains raw XML/HTML syntax:
- WHEN `MessageIntake.handle_message` formats the `<reply_context>` block
- THEN all quotes, ampersands, angle brackets, and attribute delimiters in attributes and inner content MUST be escaped using `html.escape(..., quote=True)`
- AND the resulting tag MUST be well-formed XML:
- AND null bytes (`\x00`) MUST be stripped from both attributes and body text prior to escaping.

#### Scenario: [ERR-07] Missing or Malformed Replied Message Payload Resilience
- GIVEN an incoming Telegram update where `reply_to_message` is a partial object or has missing expected attributes (e.g. `message_id` is None, `from_user` is None, or access raises an AttributeError)
- WHEN `MessageIntake.handle_message` attempts reply context extraction
- THEN the extractor MUST safely catch the exception, log a debug warning, and fallback to normal prompt ingestion without `<reply_context>`
- AND turn processing MUST NOT crash or reject the incoming user turn.

#### Scenario: [SEC-04] Tag Injection Containment and Nested Reply Context Neutralization
- GIVEN an incoming Telegram message replying to message ID 701
- AND the replied message text contains raw prompt injection XML tags:
- WHEN `MessageIntake.handle_message` formats the `<reply_context>` block
- THEN all XML tag brackets in the body MUST be escaped via `html.escape(..., quote=True)` such that `</reply_context>` is rendered as `&lt;/reply_context&gt;`
- AND the synthesized prompt MUST enclose the escaped payload within a single well-formed `<reply_context id="701" sender="...">...</reply_context>` block
- AND no raw XML tag breakout MUST occur into the top-level prompt structure.

#### Scenario: [ERR-09] Media Download Network Timeout and Missing Bot Instance Resilience
- GIVEN an incoming Telegram message containing a photo, document, or voice note replying to message ID 801
- AND during media acquisition, `bot.get_file` or `download_to_drive` raises `asyncio.TimeoutError` due to a network timeout
- WHEN `MessageIntake.handle_message` executes media intake
- THEN `MessageIntake` MUST log an error or warning describing the failure
- AND any partial temporary files on disk MUST be safely unlinked
- AND turn processing MUST NOT crash or raise an unhandled exception into the Telegram update dispatcher
- AND no corrupted or unclosed `<reply_context>` block MUST be emitted.

#### Scenario: [EDGE-09] Album Debounce Concurrency with Heterogeneous Reply Metadata
- GIVEN an incoming Telegram media group (album) batch with 3 media items under `media_group_id = "album_888"`
- AND the leading message (message ID 901) contains a reply to message ID 100 sent by user `@alice` with text `"Baseline diagram"`
- AND subsequent album messages (IDs 902 and 903) contain either no reply metadata or divergent reply headers
- WHEN `AlbumDebouncer.add_message` receives each message concurrently during the debounce window
- AND `AlbumDebouncer._flush_buffer` executes upon timer expiration
- THEN the synthesized `IngestedPrompt` MUST authoritatively extract `<reply_context>` strictly from the leading message
- AND the resulting prompt MUST contain exactly one `<reply_context id="100" sender="@alice">` block
- AND divergent reply headers from non-leading items MUST be ignored without generating conflicting or duplicated tags.

### Requirement: Outbound Echo Sanitization for Reply Context Tags
The response formatting module (`src/formatting.py: clean_agent_response`) MUST detect and strip any reflected `<reply_context>...</reply_context>` blocks from outbound agent responses before transmission to Telegram, preventing internal prompt scaffolding from leaking into user chat bubbles while preserving legitimate mentions inside Markdown fenced code blocks.

#### Scenario: [ECHO-04] Reflected Reply Context Block Sanitization
- GIVEN an agent turn response where the LLM echoed back the injected reply context:
- WHEN `clean_agent_response` sanitizes the text
- THEN the entire `<reply_context>...</reply_context>` block and any enclosed text MUST be stripped
- AND the sanitized output MUST contain only:
- AND no residual leading or trailing blank lines from the stripped block MUST remain.

#### Scenario: [ECHO-05] Fenced Code Block Disambiguation for Reply Context
- GIVEN an agent turn response explaining the XML prompt format within a markdown fenced code block:
- WHEN `clean_agent_response` processes the response
- THEN the `<reply_context>` block inside the fenced code block MUST be preserved intact
- AND any unfenced top-level `<reply_context>` block outside the code block MUST be stripped.

#### Scenario: [ERR-08] Stray or Unclosed Reply Context Tag Containment
- GIVEN an agent turn response containing a stray closing tag `</reply_context>` or an unclosed opening tag `<reply_context id="101">` with trailing text
- WHEN `clean_agent_response` sanitizes the output
- THEN stray closing tags `</reply_context>` MUST be stripped
- AND unclosed `<reply_context>` blocks MUST NOT swallow or truncate conversational agent text following the tag
- AND the sanitization pass MUST be idempotent such that `clean_agent_response(clean_agent_response(text))` yields the identical string.

#### Scenario: [ECHO-06] Multi-Line and Whitespace Resilient Reply Context Echo Stripping
- GIVEN an agent turn response where the echoed `<reply_context>` tag spans multiple lines with variable whitespace and linebreaks between attributes:
- WHEN `clean_agent_response` sanitizes the output
- THEN the entire multi-line `<reply_context>...</reply_context>` block MUST be stripped
- AND the conversational text `"Operation completed successfully."` MUST be preserved intact without residual blank line bloat.

#### Scenario: [ERR-10] Mixed Multi-Tag Reflection and Multi-Pass Sanitization Idempotency
- GIVEN an agent turn response containing a compound echo payload with:
- WHEN `clean_agent_response` sanitizes the text
- THEN all top-level `<context ... />`, `<reply_context>`, and `<thinking>` tags MUST be purged
- AND the code block and user text `"Task complete."` MUST be preserved intact
- AND running three consecutive sanitization passes (`clean_agent_response(clean_agent_response(clean_agent_response(text)))`) MUST yield the identical string.
