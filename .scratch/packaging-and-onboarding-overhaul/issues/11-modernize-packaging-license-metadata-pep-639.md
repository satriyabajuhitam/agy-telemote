# 11: Modernize Packaging License Metadata for PEP 639

## Primary Sources & Contract References
- **Master Specification**: [.scratch/packaging-and-onboarding-overhaul/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/packaging-and-onboarding-overhaul/spec.md)
- **Code Review Audit**: Code Review Report (`JUDGEMENT-02`, Actionable Recommendation #3)
- **Governing ADRs**: [ADR-002 in DECISIONS.md](file:///srv/agy-workspaces/booster/agy-telemote/DECISIONS.md#L25), [ADR-005 in DECISIONS.md](file:///srv/agy-workspaces/booster/agy-telemote/DECISIONS.md#L90)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `pyproject.toml`
  - `tests/test_packaging.py`
- **Prohibitions (What NOT to do)**:
  - DO NOT break wheel or sdist builds.
  - DO NOT omit license file inclusion in distributed artifacts.
  - DO NOT leave unhandled deprecation warnings in test runs.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 1: Fast / Standard` (`flash` class)
- **Recommended Model**: `Gemini 3.8 Flash (High)` (active runtime equivalent)
- **Model Rationale & Fallback**: Declarative TOML metadata modernization and packaging regression test assertion updates.

## What to build
Modernize package license metadata to PEP 639 and eliminate setuptools deprecation warnings:
1. In `pyproject.toml`:
   - Replace deprecated table syntax `license = { text = "MIT" }` with the PEP 639 standard for `setuptools >= 77`:
     ```toml
     license = "MIT"
     license-files = ["LICENSE*"]
     ```
2. In `tests/test_packaging.py`:
   - Update `test_pyproject_license_pep621_table` (or replace with `test_pyproject_license_pep639`) to assert that `project.license` is the string `"MIT"` and `project.license-files` includes `LICENSE*`.
   - Verify that running `test_wheel_distribution_bundles_src_migrations_systemd` produces zero `SetuptoolsDeprecationWarning`.
3. In test suite execution:
   - Verify `pytest` runs completely clean with 0 warnings (`446 passed, 0 warnings`).

**Blocked by:** Ticket 10

**Status:** resolved

## Acceptance Criteria
- [x] `pyproject.toml` specifies PEP 639 compliant `license = "MIT"` and `license-files = ["LICENSE*"]`.
- [x] `SetuptoolsDeprecationWarning` is completely eliminated during wheel build tests.
- [x] Unit tests in `tests/test_packaging.py` assert the modernized license metadata.
- [x] Full test suite `.venv/bin/pytest` passes with **0 failures and 0 warnings**.
- [x] `.venv/bin/ruff check .` passes with 0 errors.
