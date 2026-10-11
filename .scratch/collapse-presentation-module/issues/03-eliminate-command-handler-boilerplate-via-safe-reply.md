# 03: Eliminate Command Handler Boilerplate via safe_reply

## Primary Sources & Contract References
- **Master Specification**: [.scratch/collapse-presentation-module/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/collapse-presentation-module/spec.md)
- **ADRs**: 
  - [ADR-0007: Consolidate Outbound Delivery & Live Status into a Presentation Module](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0007-consolidate-outbound-delivery-and-live-status-into-presentation-module.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (Gateway, Presentation, Topic, Session)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `src/handlers/commands.py` (refactor all command replies to use `safe_reply`)
  - `tests/test_commands.py` (verify command handlers and fallback replies)
- **Prohibitions (What NOT to do)**:
  - Do NOT write manual `try ... except BadRequest: reply_text(...)` blocks in command handlers.
  - Do NOT lose inline keyboard markups (e.g. `reply_markup` in `/model` or `/status`) when falling back to plain text.
  - Do NOT introduce unhandled exceptions when Telegram rejects formatting.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 1: Fast / Standard` (`flash` class)
- **Recommended Model**: `Gemini 3.8 Flash (High)`
- **Model Rationale & Fallback**: Localized, highly structured refactoring across command functions with existing mock test coverage. Rapid iteration and high token economy.

## What to build
Refactor all command functions in `src/handlers/commands.py` (`start_handler`, `help_handler`, `create_handler`, `new_handler`, `status_handler`, `model_handler`, `model_callback_handler`, `clear_handler`, `stop_handler`, `delete_handler`) to invoke `presentation.safe_reply` instead of directly calling `update.message.reply_text`.

Delete all manual `try ... except BadRequest` wrapper blocks and manual `.replace("*", "").replace("`", "")` stripping logic from `src/handlers/commands.py`. Ensure commands with reply markups (such as the model selection keyboard) pass `reply_markup` through `safe_reply`.

**Blocked by:** 01: Core Resilient Delivery Primitives & Zero-I/O Formatting

**Status:** ready-for-agent

## Acceptance Criteria
- [ ] All user-facing reply calls in `src/handlers/commands.py` use `await safe_reply(...)`.
- [ ] All redundant `try ... except BadRequest` reply wrappers in `src/handlers/commands.py` are eliminated.
- [ ] Command handlers preserve keyboard markups (`reply_markup`) during normal and fallback replies.
- [ ] Existing command test suite (`tests/test_commands.py`) passes without regressions.
- [ ] `ruff check .` and `pytest tests/test_commands.py` pass cleanly.
