# 01: Eliminate Message Attribute Mutation and Harden Router Tests

Status: resolved

## Primary Sources & Contract References
- **Master Specification**: [.scratch/harden-message-router/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/harden-message-router/spec.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md)
- **Governing Handler**: [src/handlers/messages.py](file:///srv/agy-workspaces/booster/agy-telemote/src/handlers/messages.py)

## Target Layout & Architectural Constraints
- **Target Files**:
  - `src/handlers/messages.py`
  - `tests/test_messages.py`
- **Prohibitions**:
  - DO NOT assign or mutate attributes on `telegram.Message` or any `TelegramObject`.
  - DO NOT break auto-registration of Topics in SQLite database.
  - DO NOT break `set_reaction` (⚡) visual confirmation.
  - DO NOT alter `MessageIntake.handle_message` signature.

## Task Checklist
- [x] Remove `msg.chat_id, msg.chat = chat_id, update.effective_chat` from `src/handlers/messages.py`.
- [x] Clean `_create_mock_update` in `tests/test_messages.py` to remove attribute mutations.
- [x] Add integration regression test with real `telegram.Message` and `telegram.Update` instances.
- [x] Run full test suite (`.venv/bin/pytest`) and verify 100% pass (560/560 passed).
- [x] Run linter (`.venv/bin/ruff check .` & `.venv/bin/ruff format --check src/handlers/messages.py tests/test_messages.py`) and verify 0 errors.

## Comments
- Removed illegal and redundant `msg.chat_id, msg.chat = chat_id, update.effective_chat` in `src/handlers/messages.py`.
- Added `test_message_router_real_telegram_message_success` and `test_message_router_real_telegram_message_forum_topic` to `tests/test_messages.py`.
- Verified entire test suite: 560 tests passed in 17.17s.
- Verified ruff checks and formatting cleanly.
