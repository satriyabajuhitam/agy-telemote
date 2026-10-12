# 02: Dynamic Systemd Templating & Platform Abstraction

## Primary Sources & Contract References
- **Master Specification**: [.scratch/packaging-and-onboarding-overhaul/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/packaging-and-onboarding-overhaul/spec.md)
- **Governing ADRs**: [ADR-004 in DECISIONS.md](file:///srv/agy-workspaces/booster/agy-telemote/DECISIONS.md#L71), [ADR-005 in DECISIONS.md](file:///srv/agy-workspaces/booster/agy-telemote/DECISIONS.md#L90)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (`Gateway`, `Target Project`)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `manage.py` (`is_systemd_available`, `ensure_systemd_template`, `get_default_env_dir`)
  - `systemd/agy-telemote@.service` (unit file template with dynamic placeholders)
  - `install.sh` (dynamic path generation and pre-flight check)
  - `tests/test_manage.py` (unit tests)
- **Prohibitions (What NOT to do)**:
  - DO NOT hardcode `%h/agy-telemote` or absolute `/home/...` paths in `systemd/agy-telemote@.service` or `install.sh`.
  - DO NOT write to `BASE_DIR / "environments"` when executing as an installed package outside a git repository (must fall back to `~/.config/agy-telemote/`).
  - DO NOT let `ensure_systemd_template` fail with unhandled exceptions when systemd is unavailable (macOS, Docker, WSL); gracefully return `None`.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 1: Fast / Standard` (`flash` class)
- **Recommended Model**: `Gemini 3.8 Flash (High)` (active runtime equivalent)
- **Model Rationale & Fallback**: Template string processing, POSIX platform detection, and file system helper functions.

## What to build
Dynamic platform abstraction and systemd unit generation:
1. `is_systemd_available() -> bool` checking systemctl availability and user bus responsiveness.
2. `ensure_systemd_template(repo_dir, dest_dir=None, reload_daemon=True)` reading `systemd/agy-telemote@.service` (or built-in fallback constant string), dynamically substituting `@REPO_DIR@` with `str(repo_dir.resolve())` and `@PYTHON_BIN@` with `sys.executable` (with legacy fallback for `%h/agy-telemote`), writing to `dest_dir` (`~/.config/systemd/user/agy-telemote@.service`), and reloading the systemd user daemon if active.
3. `get_default_env_dir() -> Path` routing to `BASE_DIR / "environments"` when inside a git repository, and falling back to `USER_HOME_DIR / ".config" / "agy-telemote"` when running as an installed package.
4. Update `install.sh` to generate the systemd template unit dynamically using `$(pwd)` and verify the `agy` CLI binary pre-flight.

**Blocked by:** None (can start immediately — Frontier)

**Status:** resolved

## Acceptance Criteria
- [x] `is_systemd_available()` returns `False` when `systemctl` is missing or when `systemctl --user status` fails, without raising uncaught exceptions.
- [x] `ensure_systemd_template` dynamically substitutes repository directory and Python interpreter executable path.
- [x] `ensure_systemd_template` includes an embedded fallback template constant so that it functions even if `systemd/*.service` is missing from disk.
- [x] `ensure_systemd_template` safely skips `daemon-reload` when systemd is not active.
- [x] `get_default_env_dir()` returns `~/.config/agy-telemote` when executed outside a git repo or pyproject.toml root.
- [x] `install.sh` generates `systemd/agy-telemote@.service` dynamically without hardcoded `%h/agy-telemote` and checks for `agy` CLI binary.
- [x] Unit tests in `tests/test_manage.py` verify template generation and substitution logic.
