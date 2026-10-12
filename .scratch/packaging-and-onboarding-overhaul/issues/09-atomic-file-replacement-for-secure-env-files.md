# 09: Implement True Atomic File Replacement for Secure Environment Files

## Primary Sources & Contract References
- **Master Specification**: [.scratch/packaging-and-onboarding-overhaul/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/packaging-and-onboarding-overhaul/spec.md)
- **Code Review Audit**: Code Review Report (`SMELL-02`, Actionable Recommendation #1)
- **Governing ADRs**: [ADR-004 in DECISIONS.md](file:///srv/agy-workspaces/booster/agy-telemote/DECISIONS.md#L71), [ADR-005 in DECISIONS.md](file:///srv/agy-workspaces/booster/agy-telemote/DECISIONS.md#L90)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (`Gateway`, `Target Project`)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `manage.py` (`write_secure_env_file`)
  - `tests/test_manage.py` (unit tests for atomic write and error cleanup)
- **Prohibitions (What NOT to do)**:
  - DO NOT truncate target `.env` files in-place before new content is safely written and synced to disk.
  - DO NOT leave orphaned temporary files behind if writing or permission setting fails midway.
  - DO NOT create temporary files in world-readable `/tmp` or across differing filesystem mount points; temporary files must reside in `target_file.parent` with mode `0600`.
  - DO NOT weaken permission mode: final file mode must strictly remain `0600` (`stat.S_IMODE == 0o600`).

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 1: Fast / Standard` (`flash` class)
- **Recommended Model**: `Gemini 3.8 Flash (High)` (active runtime equivalent)
- **Model Rationale & Fallback**: Bounded functional implementation of POSIX file descriptor lifecycle, atomic file replacement (`os.replace`), and cleanup handling.

## What to build
Atomic file writing pattern for Gateway `.env` configuration files:
1. In `manage.py:write_secure_env_file`:
   - Create parent directory if needed (`target_file.parent.mkdir(parents=True, exist_ok=True)`).
   - Generate a secure temporary path in the target directory:
     `temp_file = target_file.with_name(f".{target_file.name}.{os.getpid()}.{time.time_ns()}.tmp")`.
   - Open `temp_file` exclusively with `flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL` and mode `0o600`.
   - Write payload bytes to the file descriptor, execute `os.fsync(fd)`, and enforce `os.fchmod(fd, 0o600)`.
   - Close descriptor and atomically replace target via `os.replace(temp_file, target_file)`.
   - Wrap the entire operation in `try...finally`: ensure `temp_file.unlink(missing_ok=True)` runs if an exception interrupts execution before `os.replace`.
2. In `tests/test_manage.py`:
   - Add unit test verifying that if an error occurs during write/sync, any preexisting `target_file` remains unmodified and no `.tmp` files linger in the directory.
   - Assert `stat.S_IMODE(target_file.stat().st_mode) == 0o600` after replacement.

**Blocked by:** Ticket 08

**Status:** resolved

## Acceptance Criteria
- [x] `write_secure_env_file` writes payload to a hidden temporary file in `target_file.parent` and commits via `os.replace`.
- [x] Temporary files are opened exclusively with mode `0600` and unlinked in a `finally` block if an error occurs.
- [x] Preexisting target configuration file content is preserved without 0-byte truncation if writing fails midway.
- [x] Resulting target file permissions remain strictly `0600` (`stat.S_IMODE == 0o600`).
- [x] Unit tests in `tests/test_manage.py` assert atomic swap, rollback cleanup, and permission preservation.
- [x] Full test suite passes without regressions (`.venv/bin/pytest`) and `ruff` check is clean.
