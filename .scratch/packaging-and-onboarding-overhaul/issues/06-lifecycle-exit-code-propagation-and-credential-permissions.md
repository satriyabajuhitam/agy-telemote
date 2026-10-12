# 06: Lifecycle Exit Code Propagation & Secure Credential Permissions

## Primary Sources & Contract References
- **Master Specification**: [.scratch/packaging-and-onboarding-overhaul/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/packaging-and-onboarding-overhaul/spec.md)
- **Code Review Audit**: Code Review Report (`HARD-01`, `HARD-02`)
- **Governing ADRs**: [ADR-004 in DECISIONS.md](file:///srv/agy-workspaces/booster/agy-telemote/DECISIONS.md#L71), [ADR-005 in DECISIONS.md](file:///srv/agy-workspaces/booster/agy-telemote/DECISIONS.md#L90)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (`Gateway`, `Target Project`)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `manage.py` (`cmd_lifecycle`, `cmd_new`)
  - `tests/test_manage.py` (unit tests)
- **Prohibitions (What NOT to do)**:
  - DO NOT swallow subprocess return codes in `cmd_lifecycle`; non-zero exit codes from `systemctl` or `journalctl` must propagate to the shell.
  - DO NOT create `.env` files with default umask (`0644`, world-readable); open file descriptors atomically with mode `0600` (`os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600`).
  - DO NOT log, print, or expose raw Telegram bot tokens in console messages or test traces.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 1: Fast / Standard` (`flash` class)
- **Recommended Model**: `Gemini 3.8 Flash (High)` (active runtime equivalent)
- **Model Rationale & Fallback**: Bounded functional fixes for POSIX exit code propagation, atomic file permission setting, and deterministic unit tests.

## What to build
Lifecycle exit code propagation and secure file permissions for Gateway management:
1. In `manage.py:cmd_lifecycle`:
   - Capture `res = subprocess.run(...)`.
   - Return `res.returncode` so `main()` exits with non-zero when `systemctl` or `journalctl` fails.
2. In `manage.py:cmd_new`:
   - Open `target_env_file` atomically with mode `0600` (`fd = os.open(target_env_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)`).
   - Emit complete configuration schema: `TELEGRAM_BOT_TOKEN`, `PROJECT_DIR`, `TELEGRAM_ALLOWED_USERS`, `DEFAULT_MODEL`, `ENABLE_VOICE=false`, `LOG_LEVEL=INFO`.
3. In `tests/test_manage.py`:
   - Add unit test verifying that `cmd_lifecycle` returns non-zero when `systemctl` exits with non-zero (e.g. exit code 1, 3, or 5).
   - Add unit test asserting that generated `.env` file permissions are strictly `0600` (`stat.S_IMODE(path.stat().st_mode) == 0o600`).

**Blocked by:** None (can start immediately — Frontier)

**Status:** resolved

## Acceptance Criteria
- [x] `cmd_lifecycle` returns the exact return code of `subprocess.run` instead of `None`.
- [x] `./manage.py start <slug>` exits with non-zero in the shell when `systemctl` fails.
- [x] `cmd_new` creates `.env` files with file mode `0600` (readable/writable solely by owner).
- [x] `cmd_new` emits `ENABLE_VOICE=false` and `LOG_LEVEL=INFO` alongside primary variables.
- [x] Unit tests in `tests/test_manage.py` assert `0600` permissions and non-zero exit code propagation.
- [x] Full test suite passes without regressions (`.venv/bin/pytest`).
