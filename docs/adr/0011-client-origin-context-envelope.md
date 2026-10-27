# ADR-0011: Client Origin Context Envelope and Echo Sanitization

## Context
When interacting with Google Antigravity agents via `agy-telemote`, the Subprocess Runner invokes the standalone `agy` CLI using the `-p "<prompt>"` interface. Because prompts were forwarded verbatim without ambient metadata, the underlying agent lacked situational awareness regarding the execution origin (unable to distinguish whether a prompt was initiated directly from a local shell CLI or remotely through Telegram).

In group chats and Supergroups with Telegram Forum Topics, this lack of context created multiple operational issues:
1. **Source Ignorance**: The agent could not tailor its output, formatting, or assumptions to the Telegram medium (e.g. knowing it is running in a chat interface rather than an interactive local TTY).
2. **Multi-User Ambiguity**: In multi-user Supergroup topics, incoming turns appeared indistinguishable, making it impossible for the agent to know which user initiated a request.
3. **Reference Disconnect**: Without message or topic IDs in the prompt payload, the agent could not correlate requests with specific Telegram messages or topic threads.
4. **Echo Vulnerability**: Prior art in related gateway ecosystems (such as OpenClaw) demonstrated that poorly isolated metadata injection blocks could leak or echo back into outbound user responses if not strictly encapsulated and defensively sanitized.

## Decision
1. **Adopt XML Context Envelope Architecture**:
   - In [`src/intake.py`](../../src/intake.py), encapsulate ambient execution metadata into an XML `<context ... />` block prepended to every `IngestedPrompt.prompt`:
     ```xml
     <context source="telegram" sender="@username" chat_type="supergroup" topic="General" message_id="123" />
     <user_prompt>
     ```
   - Attributes:
     - `source`: Fixed string `"telegram"`.
     - `sender`: Sanitized username (e.g. `@alice`) or display name.
     - `chat_type`: Telegram chat classification (`"private"`, `"group"`, or `"supergroup"`).
     - `topic`: Forum topic name or thread classification (e.g. `"General"` or topic title).
     - `message_id`: Numeric string of the incoming Telegram message ID.
   - For media uploads (photos, documents, voice notes), prepend the same `<context ... />` envelope to the synthesized caption/transcription prompt.

2. **Attribute Sanitization & Untrusted Boundary**:
   - Treat all incoming user-derived attributes (`sender`, `topic`) as untrusted input.
   - Strictly escape XML special characters (`"`, `&`, `<`, `>`) in attributes via standard XML/HTML escaping before prompt synthesis to prevent attribute injection.

3. **Every-Turn Prompt Injection**:
   - Inject the Context Envelope on **every turn** rather than solely on conversation initialization. This ensures long conversations and multi-user thread transitions maintain continuous situational awareness without context drift.

4. **Outbound Echo Sanitization**:
   - In [`src/formatting.py`](../../src/formatting.py), augment `clean_agent_response` with an Echo Sanitizer regex that strips any `<context ... />` or `<context>...</context>` tags from model output before delivering Turn Results to Telegram topics, preventing internal envelope leaks into user chat bubbles.

5. **Configurable Opt-Out**:
   - Provide an optional configuration flag `INJECT_ORIGIN_METADATA=true` in [`src/config.py`](../../src/config.py) and `.env`, enabled by default.

## Consequences
- **Positive:** Agent gains immediate, persistent situational awareness of the Telegram platform, user identity, and topic context on every turn.
- **Positive:** Multi-user forum topics gain clear sender disambiguation.
- **Positive:** Semantic XML boundaries isolate metadata from user prompt instructions, preventing prompt confusion.
- **Positive:** Outbound Echo Sanitizer prevents metadata leakage into user-facing Telegram messages.
- **Negative:** Minimal token overhead (~15-25 tokens) added to each turn prompt.
