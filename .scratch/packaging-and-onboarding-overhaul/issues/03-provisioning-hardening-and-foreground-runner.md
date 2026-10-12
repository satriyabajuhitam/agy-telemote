# 03: Provisioning Hardening & Foreground Runner with Polling Mutex

## Primary Sources & Contract References
- **Master Specification**: [.scratch/packaging-and-onboarding-overhaul/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/packaging-and-onboarding-overhaul/spec.md)
- **Governing ADRs**: [ADR-004 in DECISIONS.md](file:///srv/agy-workspaces/booster/agy-telemote/DECISIONS.md#L71), [ADR-005 in DECISIONS.md](file:///srv/agy-workspaces/booster/agy-telemote/DECISIONS.md#L90)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (`Gateway`, `Target Project`, `Turn`)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `manage.py` (`cmd_new`, `cmd_run`, `validate_slug`, argument parser)
  - `tests/test_manage.py` (unit and integration tests)
- **Prohibitions (What NOT to do)**:
  - DO NOT silently overwrite existing agent configurations in `cmd_new` without requiring `--overwrite`.
  - DO NOT write `.env` before verifying write permissions on `PROJECT_DIR` (`os.access(proj_path, os.W_OK)`).
  - DO NOT launch `cmd_run` while the corresponding background systemd service is active without `--force`, preventing duplicate Telegram polling and `409 Conflict` crash storms.
  - DO NOT execute `os.execv` directly inside tests; use the elevated `runner` callable seam.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 2: Deep Reasoning` (`pro` class)
- **Recommended Model**: `Gemini 3.8 Pro` (active runtime equivalent)
- **Model Rationale & Fallback**: Multi-constraint lifecycle management, concurrency mutex logic, POSIX environment variables, and interactive CLI argument handling.

## What to build
Hardened provisioning and foreground execution for Gateway instances:
1. Update `cmd_new` in `manage.py`:
   - Wire `validate_token`, `validate_allowed_users`, `verify_agy_binary`, and `ensure_systemd_template` from Tickets 01 and 02.
   - Guard against slug collisions: if configuration exists, abort unless `--overwrite` is provided. If the service is active, reject overwriting.
   - Transactional safety: validate `PROJECT_DIR` existence and write access before writing `.env`.
   - Headless safety: detect non-interactive environments (`sys.stdin.isatty()`) and require all necessary arguments via CLI flags, failing with a clean exit code 1 if required flags are missing rather than throwing `EOFError`.
   - Guard systemd enablement: only call `run_systemctl` if `is_systemd_available()` is True.
2. Implement `cmd_run(args, runner=None) -> int`:
   - Validate slug and resolve configuration path.
   - Active Service Mutex: check if `agy-telemote@<slug>` is active. If active and not `--force`, print actionable error and return exit code 1.
   - Prepare child environment with `AGY_AGENT=<slug>`.
   - Dispatch `sys.executable -m src.bot --env <config_path>` via `runner or os.execvpe`.

**Blocked by:** Ticket 01, Ticket 02

**Status:** resolved

## Acceptance Criteria
- [x] `cmd_new` rejects overwriting an existing agent slug unless `--overwrite` is provided.
- [x] `cmd_new` aborts if the target agent service is currently running.
- [x] `cmd_new` validates `PROJECT_DIR` write permissions and creates the gateway directory *before* writing `.env`.
- [x] In non-interactive mode (`not sys.stdin.isatty()`), missing required arguments exit cleanly with code 1 instead of raising `EOFError`.
- [x] `cmd_new` automatically invokes `ensure_systemd_template` and gracefully bypasses `run_systemctl` on non-systemd environments.
- [x] `cmd_run` rejects execution if the systemd service is already active, returning exit code 1 unless `--force` is specified.
- [x] `cmd_run` injects `AGY_AGENT=<slug>` into the execution environment.
- [x] `cmd_run` supports a mockable `runner` parameter for isolated unit testing.
- [x] Unit tests in `tests/test_manage.py` cover all new validation, collision, and execution branches.
