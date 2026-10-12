# 08: Standardize Packaging Metadata & Sanitize Domain Nomenclature in Documentation

## Primary Sources & Contract References
- **Master Specification**: [.scratch/packaging-and-onboarding-overhaul/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/packaging-and-onboarding-overhaul/spec.md)
- **Code Review Audit**: Code Review Report (`HARD-04`, Spec Axis Scope Creep #1)
- **Governing ADRs**: [ADR-002 in DECISIONS.md](file:///srv/agy-workspaces/booster/agy-telemote/DECISIONS.md#L25), [ADR-005 in DECISIONS.md](file:///srv/agy-workspaces/booster/agy-telemote/DECISIONS.md#L90)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (`Gateway`, `Topic`, `Session`, `Turn`)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `pyproject.toml` (PEP 621 license table syntax)
  - `README.md` (domain vocabulary cleanup in lines 230, 266, 293)
  - `tests/test_packaging.py` (PEP 621 license assertions)
  - `tests/test_ecosystem.py` (vocabulary checks)
- **Prohibitions (What NOT to do)**:
  - DO NOT use non-standard raw string `license = "MIT"` in `pyproject.toml`; use strict PEP 621 table syntax `license = { text = "MIT" }`.
  - DO NOT leave forbidden domain synonyms in `README.md` (`conversation context` -> `active Session context`, `conversation trajectory` -> `turn trajectory`).

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 1: Fast / Standard` (`flash` class)
- **Recommended Model**: `Gemini 3.8 Flash (High)` (active runtime equivalent)
- **Model Rationale & Fallback**: Declarative TOML configuration, technical documentation editing, and ecosystem assertions.

## What to build
Standardize packaging metadata and sanitize domain terminology:
1. In `pyproject.toml`:
   - Restore `license = { text = "MIT" }` conforming to PEP 621 specification and Master Spec line 229.
2. In `README.md`:
   - Clean line 230: Replace `"The /new [title] command resets conversation context..."` with `"The /new [title] command resets active Session context and starts a fresh Session..."`.
   - Clean line 266: Replace `"- /clear: Clear conversation context history for the active Topic."` with `"- /clear: Clear active Session context history for the active Topic."`.
   - Clean line 293: Replace `"Each Topic maintains its own Antigravity conversation trajectory, context, and model settings."` with `"Each Topic maintains its own Antigravity turn trajectory, Session context, and model settings."`.
3. In `tests/test_packaging.py`:
   - Verify `pyproject.toml` uses `license = { text = "MIT" }`.
4. In `tests/test_ecosystem.py`:
   - Strengthen ecosystem vocabulary test to assert `assert "conversation context" not in content.lower()` and `assert "conversation trajectory" not in content.lower()`.

**Blocked by:** Ticket 07

**Status:** resolved

## Acceptance Criteria
- [x] `pyproject.toml` specifies `license = { text = "MIT" }` conforming strictly to PEP 621.
- [x] `README.md` contains zero occurrences of "conversation context" or "conversation trajectory".
- [x] `tests/test_packaging.py` passes asserting PEP 621 license metadata table.
- [x] `tests/test_ecosystem.py` passes asserting strict domain glossary compliance.
- [x] All 434+ tests pass synchronously (`.venv/bin/pytest`) and `ruff check .` reports zero errors.
