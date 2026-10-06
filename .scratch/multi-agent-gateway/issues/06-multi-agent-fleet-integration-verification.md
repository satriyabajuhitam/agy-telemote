# 06: Multi-Agent Fleet Integration Verification & Documentation

## Primary Sources & Contract References
- **Master Specification**: [.scratch/multi-agent-gateway/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/multi-agent-gateway/spec.md)
- **Governing ADRs**:
  - [ADR-0003: Lock Gateway to 100% Single-Project Mode](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0003-lock-gateway-to-single-project-mode.md)
  - [ADR-0004: Multi-Agent Isolation Architecture](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0004-multi-agent-colocated-state-and-passive-soul-awareness.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `tests/test_ecosystem.py` (multi-agent simulation integration tests)
  - `README.md` (updated user documentation)
  - `CONTRIBUTING.md`
- **Prohibitions (What NOT to do)**:
  - Do NOT allow cross-talk or state contamination between simulated agents in tests.
  - Do NOT document outdated single-instance assumptions (e.g. root `gateway.db` or root `uploads/`).
  - Do NOT commit with failing tests or lint violations.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 2: Deep Reasoning` (`pro` class)
- **Recommended Model**: `Gemini Pro` (active generation: e.g. `Gemini 3.8 Pro`)
- **Model Rationale & Fallback**: Multi-process integration testing, verification across all prior slices, and comprehensive documentation alignment.

## What to build
Perform end-to-end multi-agent integration verification and update project documentation:
1. Multi-Agent Ecosystem Test in `tests/test_ecosystem.py`:
   - Instantiate two isolated mock Target Projects with distinct identities (one with `SOUL.md`, one bare).
   - Configure two mock Gateway instances with independent bot tokens and distinct `PROJECT_DIR` paths.
   - Verify each writes solely to its respective `.gateway/state.db` and `.gateway/uploads/`.
   - Verify `/start` and `/status` render distinct persona metadata without cross-talk.
   - Verify simultaneous execution maintains process group isolation and clean shutdowns.
2. Documentation Overhaul:
   - Update `README.md` to document:
     - Multi-agent architecture overview.
     - `manage.py` provisioning and lifecycle commands (`new`, `list`, `start`, `stop`).
     - Systemd template service (`agy-telemote@<agent>`).
     - The `.gateway/` encapsulated directory structure and `.gitignore` behavior.
     - `ENABLE_VOICE` toggle and 300s Voice Transcriber watchdog.
   - Update `CONTRIBUTING.md` to reflect new modules (`src/identity.py`, `manage.py`).

**Blocked by:** 03 (Deterministic Voice Transcriber Watchdog & Audio Toggle), 05 (Interactive Agent Provisioning CLI & Lifecycle Manager)

**Status:** resolved

## Acceptance Criteria
- [x] Integration test simulates 2 concurrent agents with zero cross-talk, independent `.gateway/` state, and distinct identity displays.
- [x] `README.md` thoroughly documents multi-agent fleet operations and `manage.py` usage.
- [x] `CONTRIBUTING.md` accurately describes the updated directory structure and test suites.
- [x] 100% of the entire pytest test suite passes without regressions.
- [x] `ruff check .` passes with zero violations.
