# 03: Wire Gateway Router to TurnResult & Prune Obsolete Subprocess Generator

## Primary Sources & Contract References
- **Master Specification**: [.scratch/collapse-turn-runner-stream-orchestration/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/collapse-turn-runner-stream-orchestration/spec.md)
- **Governing ADRs**:
  - [ADR-0001: Standalone CLI Streaming Decoupling](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0001-standalone-cli-streaming-decoupling.md)
  - [ADR-0002: Modular Testing Suite and CI Packaging](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0002-modular-testing-suite-and-ci-packaging.md)
  - [ADR-0005: Collapse Subprocess Runner and Progress Stream Orchestration](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0005-collapse-subprocess-runner-and-progress-stream-orchestration.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `src/handlers/messages.py` (consume returned `TurnResult` from `runner.run_turn`)
  - `src/agentapi.py` (delete `execute_and_stream_response` and disk transcript reader `get_cascade_trajectory_steps`)
  - `tests/test_agentapi.py` (clean up generator tests, retain model mapping & environment scrubbing tests)
  - `tests/test_messages.py` (update router turn execution mocks to mock `TurnRunner.run_turn` or `TurnResult`)
- **Prohibitions (What NOT to do)**:
  - Do NOT modify the Gateway router's per-topic queueing or media buffering logic.
  - Do NOT leave dead generator code in `agentapi.py`.
  - Do NOT break `clean_user_prompt`, `map_model`, or `get_antigravity_env` in `src/agentapi.py`.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 1: Fast / Standard` (`flash` class)
- **Recommended Model**: `Gemini Flash` (active runtime: `Gemini 3.8 Flash (High)`)
- **Model Rationale & Fallback**: Caller contract updates, dead code deletion, and test mock cleanup. A fast standard model handles this clean-up slice with high efficiency.

## What to build
Integrate the message router with the deepened `TurnRunner` and remove obsolete intermediate streaming code:

1. Update `src/handlers/messages.py`:
   - Consume the returned `TurnResult` from `runner.run_turn(...)`.
   - Log completion details (`result.last_synced_step_index`, `result.conversation_id`, error state).
   - Ensure clean reaction handling (`✅` or removing reactions on error/cancel).
2. Prune obsolete generator and disk transcript helpers from `src/agentapi.py`:
   - Delete `execute_and_stream_response` (the 300+ line generator).
   - Delete `get_cascade_trajectory_steps` (the post-turn disk transcript reader).
   - Retain `_preexec_setup`, `MODEL_CLI_MAP`, `map_model`, `get_antigravity_env`, and `clean_user_prompt`.
3. Update test suite:
   - Update `tests/test_messages.py` where `agentapi.execute_and_stream_response` was previously monkeypatched to mock `TurnRunner.run_turn` returning `TurnResult`.
   - Update `tests/test_agentapi.py` to focus on environment isolation, CLI parameter synthesis, and prompt tag stripping.
   - Verify the entire test suite passes green without warnings.

**Blocked by:** Ticket 02 (Deepen TurnRunner with Subprocess Containment)

**Status:** resolved

## Acceptance Criteria
- [x] `src/handlers/messages.py` consumes `TurnResult` explicitly from `runner.run_turn`.
- [x] `execute_and_stream_response` and `get_cascade_trajectory_steps` are completely removed from `src/agentapi.py`.
- [x] `src/agentapi.py` retains pure helpers (`map_model`, `get_antigravity_env`, `clean_user_prompt`) and passes unit tests.
- [x] `tests/test_messages.py` and `tests/test_agentapi.py` are updated and pass with zero failures.
- [x] Entire test suite (`pytest`) and linter (`ruff check .`) pass cleanly.
