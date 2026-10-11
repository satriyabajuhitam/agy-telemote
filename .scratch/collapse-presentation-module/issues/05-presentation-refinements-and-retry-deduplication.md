# 05: Presentation Layer Refinements & Retry Deduplication

## Primary Sources & Contract References
- **Master Specification**: [.scratch/collapse-presentation-module/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/collapse-presentation-module/spec.md)
- **ADRs**: 
  - [ADR-0007: Consolidate Outbound Delivery & Live Status into a Presentation Module](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0007-consolidate-outbound-delivery-and-live-status-into-presentation-module.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (Gateway, Presentation, Topic, Session)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `src/presentation.py` (extract `_execute_with_retry` helper, replace ad-hoc replacements with `_strip_md`)
  - `src/handlers/commands.py` (replace raw `send_message` in `new_handler` with `deliver_text`)
  - `tests/test_presentation.py`
  - `tests/test_commands.py`
- **Prohibitions (What NOT to do)**:
  - Do NOT change the public interface or signatures of `deliver_text`, `safe_reply`, `safe_edit_message_text`, or `TelegramProgressSink`.
  - Do NOT re-introduce manual `try ... except Exception: send_message(...)` in command handlers.
  - Do NOT add external dependencies or change formatting behavior.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 1: Fast / Standard` (`flash` class)
- **Recommended Model**: `Gemini 3.8 Flash (High)`
- **Model Rationale & Fallback**: Highly localized, bounded refactoring with existing comprehensive mock test coverage. Rapid iteration and high token economy.

## What to build
Address the minor code smells and specification leaks identified during code review of commits `75cfbd5..0fc0e53`:

1. **Extract Async Retry Helper**: Extract a shared internal asynchronous retry helper (`_execute_with_retry` or similar) in `src/presentation.py` to encapsulate the 3-attempt `RetryAfter` backoff and logging logic, eliminating duplicate retry blocks across `deliver_text`, `safe_reply`, and `safe_edit_message_text`.
2. **Centralize Plain-Text Sanitization**: Replace ad-hoc `.replace("*", "").replace("`", "")` string replacements across `src/presentation.py` with `_strip_md` imported from `src.formatting`.
3. **Unify `new_handler` Welcome Dispatch**: In `src/handlers/commands.py:142-154`, replace the remaining ad-hoc `context.bot.send_message` markdown try/except block with `await deliver_text(context.bot, chat_id, thread_id, welcome_msg)`.
4. **Regression Verification**: Ensure all existing tests in `tests/test_presentation.py` and `tests/test_commands.py` pass cleanly.

**Blocked by:** 04: Collapse Message Handler Duplication & End-to-End Regression Verification

**Status:** resolved

## Acceptance Criteria
- [x] `src/presentation.py` uses a centralized helper for bounded `RetryAfter` backoff instead of duplicated retry blocks.
- [x] Plain-text fallback sanitization in `src/presentation.py` reuses `_strip_md` from `src.formatting`.
- [x] `new_handler` in `src/handlers/commands.py` uses `deliver_text` for topic welcome dispatch.
- [x] Existing tests in `tests/test_presentation.py` and `tests/test_commands.py` pass with zero regressions.
- [x] Linter (`.venv/bin/ruff check .`) and full test suite (`.venv/bin/pytest`) pass cleanly.
