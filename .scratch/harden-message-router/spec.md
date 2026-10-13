# Specification: Harden Message Router and Telegram Message Immutability

## Background & Problem Statement
In `python-telegram-bot` v22.8, `telegram.Message` objects inherit from `TelegramObject`, which freezes all attributes post-initialization. Additionally, `chat_id` is a read-only `@property` returning `self.chat.id`.
Attempting to mutate `msg.chat_id, msg.chat = chat_id, update.effective_chat` in `src/handlers/messages.py` triggers runtime `AttributeError: Attribute 'chat_id' of class 'Message' can't be set!`.
Because this fatal exception halts `message_router` before message intake delegation, topics cannot be auto-registered and incoming user prompts fail to enter the **Topic Queue**.

## Scope of Work
1. **Source Fix**:
   - In `src/handlers/messages.py`, eliminate line 46 (`msg.chat_id, msg.chat = chat_id, update.effective_chat`).
   - Audit all handlers, tasks, and intake files to verify zero illegal attribute mutations on Telegram objects.

2. **Test Fixtures & Regression Tests**:
   - In `tests/test_messages.py`, clean up `_create_mock_update` to eliminate illegal mutations on mock message instances.
   - Add integration regression test(s) verifying `message_router` with real `telegram.Message`, `telegram.Chat`, and `telegram.Update` instances.

3. **Validation & Stability**:
   - Verify 100% test passing via `.venv/bin/pytest`.
   - Verify zero lint/format issues via `.venv/bin/ruff check .` and `.venv/bin/ruff format --check .`.
   - Ensure the Gateway daemon restarts cleanly and functions reliably.
