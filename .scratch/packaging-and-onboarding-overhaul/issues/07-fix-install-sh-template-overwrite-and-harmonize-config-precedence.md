# 07: Fix `install.sh` Template Overwrite Hazard & Harmonize Config Precedence

## Primary Sources & Contract References
- **Master Specification**: [.scratch/packaging-and-onboarding-overhaul/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/packaging-and-onboarding-overhaul/spec.md)
- **Code Review Audit**: Code Review Report (`HARD-03`, Spec Axis #1 & #2)
- **Governing ADRs**: [ADR-004 in DECISIONS.md](file:///srv/agy-workspaces/booster/agy-telemote/DECISIONS.md#L71), [ADR-005 in DECISIONS.md](file:///srv/agy-workspaces/booster/agy-telemote/DECISIONS.md#L90)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (`Gateway`, `Target Project`)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `install.sh` (dynamic template rendering via sed to destination)
  - `systemd/agy-telemote@.service` (unit file template with pristine placeholders and precedence ordering)
  - `manage.py` (`find_agent_config`, `cmd_list`, `DEFAULT_SYSTEMD_TEMPLATE`)
  - `tests/test_config.py` (systemd template regression test)
  - `tests/test_manage.py` (configuration precedence tests)
- **Prohibitions (What NOT to do)**:
  - DO NOT overwrite or modify the git-tracked `systemd/agy-telemote@.service` template file during `install.sh` execution.
  - DO NOT prioritize `environments/` over `~/.config/agy-telemote/`; user-level configuration must take precedence across all entry points.
  - DO NOT hardcode absolute user paths in the tracked unit file.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 1: Fast / Standard` (`flash` class)
- **Recommended Model**: `Gemini 3.8 Flash (High)` (active runtime equivalent)
- **Model Rationale & Fallback**: Shell script path substitution, configuration lookup ordering harmonization, and test assertion updates.

## What to build
Template preservation and unified configuration precedence across the Gateway ecosystem:
1. In `install.sh`:
   - Keep `systemd/agy-telemote@.service` untouched with its `@REPO_DIR@` and `@PYTHON_BIN@` placeholders.
   - Render dynamic values directly into the target user service file `~/.config/systemd/user/agy-telemote@.service` using `sed -e "s|@REPO_DIR@|${REPO_DIR}|g" -e "s|@PYTHON_BIN@|${PYTHON_BIN}|g"`.
2. In `systemd/agy-telemote@.service` and `manage.py:DEFAULT_SYSTEMD_TEMPLATE`:
   - Reorder `EnvironmentFile` directives so user config takes precedence:
     ```ini
     EnvironmentFile=-@REPO_DIR@/environments/%I.env
     EnvironmentFile=-%h/.config/agy-telemote/%I.env
     ```
     (In systemd, later directives override earlier ones, so `%h/.config/` overrides `@REPO_DIR@/environments/`).
3. In `manage.py:find_agent_config` and `manage.py:cmd_list`:
   - Update candidate lookup order so `USER_HOME_DIR / ".config" / "agy-telemote" / f"{slug}.env"` is checked before repository `environments/`.
4. In `tests/test_config.py` and `tests/test_manage.py`:
   - Verify `systemd/agy-telemote@.service` retains `@REPO_DIR@` and `@PYTHON_BIN@` placeholders.
   - Update test assertions to reflect `~/.config/` having higher precedence over `environments/`.

**Blocked by:** Ticket 06

**Status:** resolved

## Acceptance Criteria
- [x] Executing `./install.sh` leaves `systemd/agy-telemote@.service` completely untouched in git working tree (`git diff --exit-code systemd/agy-telemote@.service` succeeds).
- [x] Rendered unit file installed to `~/.config/systemd/user/agy-telemote@.service` contains the actual repository path and Python interpreter path.
- [x] `find_agent_config` and `cmd_list` prioritize `~/.config/agy-telemote/<slug>.env` over `environments/<slug>.env`.
- [x] `systemd/agy-telemote@.service` orders `EnvironmentFile` so `~/.config/` overrides `environments/`.
- [x] `tests/test_config.py::test_systemd_template_service_syntax` passes with 0 regressions.
- [x] `tests/test_manage.py` precedence assertions pass cleanly.
