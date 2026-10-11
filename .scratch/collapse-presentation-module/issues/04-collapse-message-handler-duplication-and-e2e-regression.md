# 04: Collapse Message Handler Duplication & End-to-End Regression Verification

## Primary Sources & Contract References
- **Master Specification**: [.scratch/collapse-presentation-module/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/collapse-presentation-module/spec.md)
- **ADRs**: 
  - [ADR-0007: Consolidate Outbound Delivery & Live Status into a Presentation Module](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0007-consolidate-outbound-delivery-and-live-status-into-presentation-module.md)
  - [ADR-0006: Collapse Multi-Part Media & Voice Ingestion into an Intake Module](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0006-collapse-multipart-media-and-voice-into-intake-module.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (Gateway, Presentation, Intake, Turn, Topic Queue)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `src/handlers/messages.py` (strip duplicate retry/edit/reaction functions, import from `presentation`)
  - `tests/test_messages.py` (update imports and verify handler regression)
  - Full test suite across all modules
- **Prohibitions (What NOT to do)**:
  - Do NOT retain duplicate `get_retry_delay`, `_safe_bot_edit_message_text`, or `_set_reaction` definitions in `src/handlers/messages.py`.
  - Do NOT break existing `IngestedPrompt` intake pipeline or `TaskRegistry` queue interactions.
  - Do NOT skip running the full regression test suite (`.venv/bin/pytest`) or linter (`.venv/bin/ruff`).

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 1: Fast / Standard` (`flash` class)
- **Recommended Model**: `Gemini 3.8 Flash (High)`
- **Model Rationale & Fallback**: Straightforward adapter cleanup, import redirection, and full-suite regression verification. High execution speed and token economy.

## What to build
Clean up `src/handlers/messages.py` by removing duplicated logic:
- Delete local `get_retry_delay`, `_safe_bot_edit_message_text`, and `_set_reaction` implementations.
- Import `set_reaction`, `safe_edit_message_text`, `deliver_text`, and `TelegramProgressSink` directly from `src.presentation`.
- Wire `_process_agent_prompt` and `_on_ingested` to use `presentation.set_reaction` for initial `⚡` thinking and completion/error states.
- Verify end-to-end turn execution flow and execute full regression test suite (`.venv/bin/pytest`) and linter (`.venv/bin/ruff check .`).

**Blocked by:** 
- 02: Status Bubble & Milestone Lifecycle Coordination in TelegramProgressSink
- 03: Eliminate Command Handler Boilerplate via safe_reply

**Status:** ready-for-agent

## Acceptance Criteria
- [ ] `src/handlers/messages.py` contains no duplicate retry delay, message editing, or reaction helper definitions.
- [ ] `_process_agent_prompt` and `_on_ingested` use `presentation.set_reaction` and `TelegramProgressSink`.
- [ ] `tests/test_messages.py` passes cleanly with zero regressions.
- [ ] Complete test suite passes with 100% green tests (`.venv/bin/pytest`).
- [ ] Code formatting and typing checks pass cleanly (`.venv/bin/ruff check .`).
