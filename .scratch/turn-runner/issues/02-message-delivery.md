# 02: Consolidated Telegram Message Delivery Module

**What to build:** A unified markdown formatting and chunk delivery interface that accepts full markdown responses and reliably sends them to Telegram. It encapsulates paragraph- and line-aware splitting within Telegram's 4096-character limit, unclosed HTML tag auto-repair, entity expansion protections, and plain-text fallbacks.

**Blocked by:** None (can start immediately)

**Status:** ready-for-agent

- [x] `deliver_markdown_message` interface accepts `(bot, chat_id, thread_id, text)` and handles all chunking, formatting, and dispatch.
- [x] Text exceeding Telegram character limits is split cleanly at paragraph and newline boundaries without breaking markdown elements.
- [x] Incomplete or unclosed HTML tags across split chunk boundaries are repaired before transmission.
- [x] Telegram transmission failures (such as BadRequest on invalid entities) cleanly fallback to sanitized plain-text transmission.
- [x] Unit tests verify chunk splitting boundaries, HTML repair, and fallback logic across standard and edge-case inputs.
