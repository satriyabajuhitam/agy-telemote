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

## Testing Seams

The features specified herein interact across three distinct system seams:
1. **Inbound Intake Seam (`src/intake.py`)**:
   - Class: `MessageIntake` (methods: `handle_message`, `_download_and_dispatch_single`, helper: `format_context_envelope`)
   - Class: `AlbumDebouncer` (methods: `add_message`, `_flush_buffer`)
   - Dataclass: `_MediaGroupBuffer` (origin metadata tracking: `chat_type`, `sender`, `topic_name` or leading message reference)
   - Data structure: `IngestedPrompt` (field: `prompt: str`)
2. **Outbound Formatting & Echo Sanitizer Seam (`src/formatting.py`)**:
   - Function: `clean_agent_response(text: str) -> str`
   - Precompiled regexes: `RE_CONTEXT_ENVELOPE`, `RE_CONTEXT_BLOCK` (with code fence masking to prevent accidental sanitization inside fenced code blocks)
3. **Configuration Seam (`src/config.py`)**:
   - Module variable: `INJECT_ORIGIN_METADATA: bool`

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
  `<context source="telegram" sender="@alice" chat_type="supergroup" topic="Feature Development" message_id="101" />`
- AND the original user text `"Please build the auth module"` MUST immediately follow the context envelope separated by a newline.

#### Scenario: [ENV-02] Single Document and Photo Upload Envelope Synthesis
- GIVEN an incoming Telegram message containing a single document or photo
- AND the message has `chat.type = "group"`, `message_id = 205`, and sender `from_user.username = "bob"`
- AND the message includes an optional caption `"Review schema changes"`
- WHEN `MessageIntake.handle_message` downloads the media file to `target_path`
- THEN `on_ingested` MUST receive an `IngestedPrompt` whose `prompt` starts with:
  `<context source="telegram" sender="@bob" chat_type="group" topic="General" message_id="205" />`
- AND the synthesized media prompt referencing `target_path` and caption MUST follow the context envelope.

#### Scenario: [ENV-03] Voice Note Transcription Envelope Synthesis
- GIVEN an incoming Telegram voice note message with `message_id = 309`, `chat.type = "supergroup"`, and sender `from_user.username = "carol"`
- AND voice transcription is enabled and produces transcribed text `"deploy to staging now"`
- WHEN `MessageIntake.handle_message` completes speech-to-text processing
- THEN `on_ingested` MUST receive an `IngestedPrompt` whose `prompt` begins with:
  `<context source="telegram" sender="@carol" chat_type="supergroup" topic="General" message_id="309" />`
- AND the transcribed audio text `"deploy to staging now"` MUST follow the context envelope.

#### Scenario: [ENV-04] Media Album Ingestion Envelope Synthesis
- GIVEN an incoming Telegram media group (album) containing multiple items with `media_group_id = "album_99"`
- AND the leading message has `message_id = 401`, `chat.type = "supergroup"`, and sender `from_user.username = "dave"`
- WHEN `AlbumDebouncer._flush_buffer` aggregates the uploaded files and combined caption
- THEN `on_ingested` MUST receive an `IngestedPrompt` whose `prompt` begins with:
  `<context source="telegram" sender="@dave" chat_type="supergroup" topic="General" message_id="401" />`
- AND the multi-file inventory prompt MUST follow the context envelope.

#### Scenario: [EDGE-01] Flat DM and Missing User Attributes Fallback
- GIVEN an incoming Telegram message in a private direct message (`chat.type = "private"`)
- AND `message_thread_id` is 0 or None
- AND `from_user.username` is None, but `from_user.first_name = "Eve"`
- WHEN `MessageIntake.handle_message` processes the message
- THEN the synthesized context envelope MUST contain:
  - `source="telegram"`
  - `sender="Eve"` (without `@` prefix)
  - `chat_type="private"`
  - `topic="General"`
  - `message_id` matching the message ID string.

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

---

### Requirement: Strict Untrusted Attribute Sanitization & Security Boundary

The `MessageIntake` module (`src/intake.py`) MUST treat all user-controlled metadata attributes (`sender`, `topic`) as untrusted edge data and strictly escape XML special characters (`"`, `'`, `<`, `>`, `&`) using `html.escape(..., quote=True)` before injecting attributes into the `<context ... />` envelope.

#### Scenario: [SEC-01] XML Attribute Breakout Neutralization
- GIVEN an incoming message where the sender display name contains XML breakout characters:
  `Eve" onclick="alert(1)" <tag> & foo`
- OR the forum topic name contains quotes and angle brackets:
  `Topic "Alpha" & <Beta>`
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
- OR the topic is unspecified in a non-forum group chat
- WHEN `MessageIntake` constructs the Context Envelope
- THEN the `topic` attribute MUST fallback to `"General"`
- AND the envelope MUST NOT contain empty or whitespace-padded attribute values like `topic=""` or `topic="   "`.

#### Scenario: [ERR-05] Attribute Length Overflow Truncation
- GIVEN an incoming message where the sender display name or forum topic string exceeds 256 characters (e.g., a 1000-character prompt-stuffing payload)
- WHEN `MessageIntake` constructs the Context Envelope
- THEN the oversized attribute string MUST be safely truncated to at most 256 characters before XML entity escaping
- AND the envelope MUST remain well-formed XML without unbounded token bloat.

---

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

---

### Requirement: Outbound Echo Sanitization in Response Formatting

The formatting module (`src/formatting.py: clean_agent_response`) MUST detect and strip any echoed Context Envelope tags (self-closing `<context ... />` or paired `<context>...</context>` blocks) from agent responses before delivering turn results to Telegram, preventing internal envelope leaks into user chat bubbles.

#### Scenario: [ECHO-01] Self-Closing Context Envelope Stripping
- GIVEN an agent turn response where the model reflected the envelope header:
  ```
  <context source="telegram" sender="@alice" chat_type="supergroup" topic="General" message_id="101" />
  Here is the implementation plan you requested:
  - Step 1: Initialize database
  ```
- WHEN `clean_agent_response` processes the text
- THEN the `<context ... />` tag MUST be completely removed
- AND the returned text MUST be:
  ```
  Here is the implementation plan you requested:
  - Step 1: Initialize database
  ```

#### Scenario: [ECHO-02] Paired Context Block Stripping
- GIVEN an agent turn response containing paired context tags:
  ```
  <context source="telegram">
  sender=@bob chat_type=supergroup
  </context>
  The deployment completed successfully.
  ```
- WHEN `clean_agent_response` processes the text
- THEN both the `<context>` and `</context>` tags and any metadata enclosed within them MUST be stripped
- AND the returned text MUST be:
  ```
  The deployment completed successfully.
  ```

#### Scenario: [ECHO-03] Multi-Line and Whitespace Resilient Sanitization
- GIVEN an agent turn response where the echoed context tag spans multiple lines with variable whitespace:
  ```
  <context
      source="telegram"
      sender="@carol"
      chat_type="private"
      message_id="500"
  />
  All tests passed.
  ```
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
  ````
  To inspect metadata, observe the incoming header format:
  ```xml
  <context source="telegram" sender="@alice" chat_type="supergroup" topic="General" message_id="101" />
  ```
  That header is injected on every turn.
  ````
- WHEN `clean_agent_response` processes the response
- THEN the context envelope inside the fenced code block MUST be preserved
- AND any un-fenced top-level echoed envelope outside the code block MUST be stripped.

#### Scenario: [EDGE-07] Pure-Envelope Echo Response Sanitization
- GIVEN an agent turn response where the model reflected ONLY the `<context ... />` envelope with no conversational text:
  ```
  <context source="telegram" sender="@alice" chat_type="supergroup" topic="General" message_id="101" />
  ```
- WHEN `clean_agent_response` processes the text
- THEN `clean_agent_response` MUST return an empty string `""` without errors or stray whitespace.

#### Scenario: [ERR-06] Idempotency Under Repeated Sanitization Passes
- GIVEN an agent turn response containing echoed context envelopes, internal thinking tags, and user markdown text
- WHEN `clean_agent_response` is executed on the output multiple consecutive times (`clean_agent_response(clean_agent_response(text))`)
- THEN subsequent passes MUST produce the exact same sanitized string without mutating or degrading markdown formatting or user code.
