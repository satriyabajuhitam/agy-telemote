# 10: Deduplicate Candidate Lookup & Centralize Configuration Resolution

## Primary Sources & Contract References
- **Master Specification**: [.scratch/packaging-and-onboarding-overhaul/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/packaging-and-onboarding-overhaul/spec.md)
- **Code Review Audit**: Code Review Report (`SMELL-01`, `SMELL-03`, Actionable Recommendations #2 & #4)
- **Governing ADRs**: [ADR-004 in DECISIONS.md](file:///srv/agy-workspaces/booster/agy-telemote/DECISIONS.md#L71), [ADR-005 in DECISIONS.md](file:///srv/agy-workspaces/booster/agy-telemote/DECISIONS.md#L90)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (`Gateway`, `Target Project`)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `manage.py` (`find_agent_config`, `cmd_list`)
  - `tests/test_manage.py`
- **Prohibitions (What NOT to do)**:
  - DO NOT alter established precedence ordering (`~/.config/agy-telemote/` must always be evaluated before repository `environments/`).
  - DO NOT break discovery or listing of configured agents across home configuration and repository environments.
  - DO NOT introduce dead code or redundant candidate path evaluations.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 1: Fast / Standard` (`flash` class)
- **Recommended Model**: `Gemini 3.8 Flash (High)` (active runtime equivalent)
- **Model Rationale & Fallback**: Surgical dead code elimination in CLI lookup routines and unit test synchronization.

## What to build
Deduplicate configuration discovery and candidate evaluation paths:
1. In `manage.py:find_agent_config`:
   - Eliminate redundant 3rd candidate (`get_default_env_dir() / f"{slug}.env"`).
   - Retain exactly the two canonical, prioritized candidates:
     ```python
     candidates = [
         USER_HOME_DIR / ".config" / "agy-telemote" / f"{slug}.env",
         BASE_DIR / "environments" / f"{slug}.env",
     ]
     ```
2. In `manage.py:cmd_list`:
   - Deduplicate `env_dirs` list to scan distinct directories only:
     ```python
     env_dirs = [
         USER_HOME_DIR / ".config" / "agy-telemote",
         BASE_DIR / "environments",
     ]
     ```
3. In `tests/test_manage.py`:
   - Ensure unit test assertions for `find_agent_config` and `cmd_list` test both distinct candidate directories and verify resolution precedence without dead branches.

**Blocked by:** Ticket 09

**Status:** resolved

## Acceptance Criteria
- [x] `find_agent_config` evaluates only the two distinct candidates (`~/.config/agy-telemote/<slug>.env` and `environments/<slug>.env`).
- [x] `cmd_list` scans distinct configuration directories without duplicate path traversal.
- [x] Agent discovery retains identical resolution order (`~/.config/agy-telemote/` beats `environments/`).
- [x] All unit tests in `tests/test_manage.py` pass cleanly.
- [x] Full test suite passes without regressions (`.venv/bin/pytest`) and `ruff` reports 0 errors.
