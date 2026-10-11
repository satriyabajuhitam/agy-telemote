# 02: Status Bubble & Milestone Lifecycle Coordination in TelegramProgressSink

## Primary Sources & Contract References
- **Master Specification**: [.scratch/collapse-presentation-module/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/collapse-presentation-module/spec.md)
- **ADRs**: 
  - [ADR-0007: Consolidate Outbound Delivery & Live Status into a Presentation Module](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0007-consolidate-outbound-delivery-and-live-status-into-presentation-module.md)
  - [ADR-0005: Collapse Subprocess Runner and Progress Stream Orchestration](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0005-collapse-subprocess-runner-and-progress-stream-orchestration.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (Gateway, Presentation, Progress Sink, Turn, Artifact)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `src/presentation.py` (enhance `TelegramProgressSink` implementation)
  - `tests/test_presentation.py` (add lifecycle tests for debouncing, milestones, cancellation, and completions)
- **Prohibitions (What NOT to do)**:
  - Do NOT modify the `ProgressSink` Protocol defined in `src/turn_runner.py`.
  - Do NOT leave orphaned debounce background tasks (`_debounce_task`) running when status messages are deleted or turns finish.
  - Do NOT emit redundant default completion messages when `_has_delivered_milestone` is True and no text/artifacts remain.
  - Do NOT use wall-clock `asyncio.sleep` in tests; use mocked time or patched sleeps for deterministic execution.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 2: Deep Reasoning` (`pro` class)
- **Recommended Model**: `Gemini 3.8 Pro`
- **Model Rationale & Fallback**: Requires careful handling of asyncio task lifecycles, race-free ephemeral message cleanup, trailing-edge debouncing, and milestone state transitions. If Pro quota is limited, execute with Gemini Flash under rigorous test-driven red-green cycles.

## What to build
Enhance [`TelegramProgressSink`](file:///srv/agy-workspaces/booster/agy-telemote/src/presentation.py#L30) to coordinate the full status bubble, milestone, and reaction lifecycle during a Turn.

The sink throttles typing heartbeats (`ChatAction.TYPING`) to 4.0-second minimum intervals and debounces streaming status edits to 0.8-second intervals. When an intermediate milestone is emitted via `on_milestone`, the sink cancels pending debounces, deletes the ephemeral status message, delivers the milestone text permanently via `deliver_text`, and sets `_has_delivered_milestone = True`. On `on_complete` or `on_error`, the sink safely cancels any pending debounce, cleans up the ephemeral status bubble, and updates reactions (`✅` on completion, reaction removed on error/cancellation).

**Blocked by:** 01: Core Resilient Delivery Primitives & Zero-I/O Formatting

**Status:** ready-for-agent

## Acceptance Criteria
- [ ] `TelegramProgressSink` delegates text delivery to `deliver_text` by default.
- [ ] `on_heartbeat` throttles typing indicators to a 4.0-second minimum window, normalizing thread 0 to `None`.
- [ ] `on_status` sends initial status message via Markdown (falling back to plain text) and debounces subsequent edits to 0.8s intervals.
- [ ] Consecutive identical status updates are suppressed without sending redundant API edits.
- [ ] `on_milestone` cancels pending debounce, deletes ephemeral status bubble, delivers milestone text permanently, and flags `_has_delivered_milestone = True`.
- [ ] `on_complete` suppresses redundant `"✅ Beres!..."` message if `_has_delivered_milestone` is True and no text/artifacts remain.
- [ ] `on_complete` safely deletes status bubble and sets `✅` reaction on user message ID.
- [ ] `on_error` safely deletes status bubble, clears reactions, and delivers formatted error alert.
- [ ] All debounce and backoff tests in `tests/test_presentation.py` run deterministically in < 2 seconds using mocked sleeps.
- [ ] `ruff check .` and `pytest tests/test_presentation.py` pass cleanly.
