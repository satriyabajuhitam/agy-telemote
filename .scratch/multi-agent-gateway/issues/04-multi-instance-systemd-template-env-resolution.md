# 04: Parameterized Multi-Instance Systemd Template & Environment Resolution

## Primary Sources & Contract References
- **Master Specification**: [.scratch/multi-agent-gateway/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/multi-agent-gateway/spec.md)
- **Governing ADRs**:
  - [ADR-0004: Multi-Agent Isolation Architecture](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0004-multi-agent-colocated-state-and-passive-soul-awareness.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `src/config.py` (multi-env discovery for `AGY_AGENT` / `AGY_ENV_FILE`)
  - `systemd/agy-telemote@.service` (new user template unit)
  - `environments/.gitignore` (ignore `*.env` except `.gitkeep`)
  - `environments/example.env` (multi-agent template)
  - `install.sh` (systemd template installation)
  - `tests/test_config.py`
- **Prohibitions (What NOT to do)**:
  - Do NOT commit sensitive agent `.env` files to git.
  - Do NOT break backward compatibility for existing deployments running without `AGY_AGENT`.
  - Do NOT require root or sudo for systemd user services.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 1: Fast / Standard` (`flash` class)
- **Recommended Model**: `Gemini Flash` (active generation: e.g. `Gemini 3.8 Flash (High)`)
- **Model Rationale & Fallback**: Environment loading priority, template file creation, and installer adjustments. Highly focused and declarative.

## What to build
Implement parameterized multi-instance configuration resolution and systemd user unit templates:
1. Environment resolution in `src/config.py`:
   - Priority:
     - 1. Explicit `AGY_ENV_FILE` env var or CLI argument.
     - 2. `~/.config/agy-telemote/<AGY_AGENT>.env` (if `AGY_AGENT` is set).
     - 3. `BASE_DIR / "environments" / f"{AGY_AGENT}.env"` (if `AGY_AGENT` is set).
     - 4. `BASE_DIR / ".env"` (default / standalone fallback).
2. Create `systemd/agy-telemote@.service`:
   - Template unit parameter `%I` mapped to `Environment=AGY_AGENT=%I`.
   - Load `-%h/.config/agy-telemote/%I.env` and `-%h/agy-telemote/environments/%I.env`.
   - ExecStart points to `.venv/bin/python -m src.bot`.
3. Create `environments/` directory:
   - Add `environments/.gitignore` ignoring `*.env`.
   - Add `environments/example.env` documenting all instance settings.
4. Update `install.sh` to install the template service into `~/.config/systemd/user/` when systemd is available.
5. Add unit tests in `tests/test_config.py` validating resolution hierarchy.

**Blocked by:** 01 (Colocated .gateway/ State Encapsulation, Secure Uploads & Silent Migration)

**Status:** resolved

## Acceptance Criteria
- [x] Setting `AGY_AGENT=foo` loads `environments/foo.env` or `~/.config/agy-telemote/foo.env`.
- [x] Running without `AGY_AGENT` falls back gracefully to `.env`.
- [x] `systemd/agy-telemote@.service` is generated and passes `systemd-analyze verify` syntax checks.
- [x] `environments/.gitignore` successfully ignores `*.env` files.
- [x] `install.sh` installs the template unit into `~/.config/systemd/user/agy-telemote@.service`.
- [x] Automated tests in `tests/test_config.py` pass cleanly.

