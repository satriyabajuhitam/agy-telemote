# 01: Decouple Telegram Progress Sink Adapter into src/presentation.py

## Primary Sources & Contract References
- **Master Specification**: [.scratch/collapse-turn-runner-stream-orchestration/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/collapse-turn-runner-stream-orchestration/spec.md)
- **Governing ADRs**:
  - [ADR-0001: Standalone CLI Streaming Decoupling](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0001-standalone-cli-streaming-decoupling.md)
  - [ADR-0005: Collapse Subprocess Runner and Progress Stream Orchestration](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0005-collapse-subprocess-runner-and-progress-stream-orchestration.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `src/presentation.py` (new adapter module containing `TelegramProgressSink`)
  - `src/turn_runner.py` (remove `TelegramProgressSink` class and Telegram Bot API imports)
  - `src/handlers/messages.py` (update import to `from ..presentation import TelegramProgressSink`)
  - `tests/test_presentation.py` (dedicated tests for TelegramProgressSink debouncing, reactions, and milestone delivery)
- **Prohibitions (What NOT to do)**:
  - Do NOT modify `TurnRunner.run_turn` signature or internal execution logic in this ticket.
  - Do NOT leave any `telegram`, `telegram.constants`, or `telegram.error` imports inside `src/turn_runner.py`.
  - Do NOT remove `ProgressSink` Protocol or `InMemoryProgressSink` from `src/turn_runner.py`.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 1: Fast / Standard` (`flash` class)
- **Recommended Model**: `Gemini Flash` (active runtime: `Gemini 3.8 Flash (High)`)
- **Model Rationale & Fallback**: Bounded adapter extraction and import refactor with localized unit test coverage. If context or quota is constrained, standard flash models easily handle this deterministic refactor.

## What to build
Extract `TelegramProgressSink` from `src/turn_runner.py` into a new, dedicated presentation adapter module `src/presentation.py`. This ensures `src/turn_runner.py` is 100% headless, containing only the `ProgressSink` protocol and `InMemoryProgressSink`, paving the way for Candidate 3 (Presentation Module consolidation).

Update all callers (`src/handlers/messages.py`) and existing tests in `tests/test_turn_runner.py` to import `TelegramProgressSink` from `src.presentation`. Create `tests/test_presentation.py` to maintain thorough test coverage of Telegram status debouncing, milestone delivery, and reaction updates.

**Blocked by:** None (can start immediately — Frontier)

**Status:** resolved

## Acceptance Criteria
- [x] `TelegramProgressSink` is cleanly relocated to `src/presentation.py` with full type annotations and docstrings.
- [x] `src/turn_runner.py` contains zero imports from the `telegram` library (`telegram`, `telegram.constants`, `telegram.error`).
- [x] `ProgressSink` (Protocol) and `InMemoryProgressSink` remain in `src/turn_runner.py` and are imported by `src/presentation.py`.
- [x] `src/handlers/messages.py` imports `TelegramProgressSink` from `..presentation` and executes without regression.
- [x] `tests/test_presentation.py` covers status debouncing, typing heartbeats, artifact document upload, milestone delivery, and reaction clearing.
- [x] All existing tests in `tests/test_turn_runner.py` and `tests/test_messages.py` pass cleanly.
- [x] `.venv/bin/ruff check .` and `.venv/bin/pytest` pass with zero errors.
