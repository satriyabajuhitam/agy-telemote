# 01: Pre-Flight Validators & Token Verification Engine

## Primary Sources & Contract References
- **Master Specification**: [.scratch/packaging-and-onboarding-overhaul/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/packaging-and-onboarding-overhaul/spec.md)
- **Governing ADRs**: [ADR-005 in DECISIONS.md](file:///srv/agy-workspaces/booster/agy-telemote/DECISIONS.md#L90)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (`Gateway`, `Topic`, `Turn`)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `manage.py` (validator functions, token dataclass)
  - `tests/test_manage.py` (deterministic unit tests)
- **Prohibitions (What NOT to do)**:
  - DO NOT use rigid token length regexes (e.g. `\d{8,12}:[A-Za-z0-9_-]{35}`) that break existing test cases (`tests/test_manage.py: args.token = "123:ABC"`) or reject legitimate legacy 6-7 digit bot IDs.
  - DO NOT let network exceptions during online token checks crash setup or block offline execution; return `TokenValidationResult` with `is_verified_online=False` and a warning.
  - DO NOT use simple `.isdigit()` on allowed users that rejects valid negative Supergroup IDs (`-100...`).
  - DO NOT log, print, or persist raw Telegram bot tokens in console outputs or test logs.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 1: Fast / Standard` (`flash` class)
- **Recommended Model**: `Gemini 3.8 Flash (High)` (active runtime equivalent)
- **Model Rationale & Fallback**: Bounded functional logic, regex validators, dataclass definition, and pytest mocks with high quota efficiency.

## What to build
Robust, test-backed input validators and pre-flight verifiers for the Gateway provisioning lifecycle:
1. `TokenValidationResult` dataclass encapsulating `is_valid`, `bot_username`, `warning`, `error`, and `is_verified_online`.
2. `validate_token(token, client=None, timeout=5.0, allow_offline=True)` matching `^\d+:[A-Za-z0-9_-]+$`, verifying credentials against Telegram's `getMe` HTTP endpoint when online, and gracefully falling back with a warning when offline.
3. `validate_allowed_users(raw_input)` strictly accepting comma-separated integers (`^-?[1-9]\d*$`), supporting positive user IDs and negative Supergroup IDs, stripping whitespace, deduplicating IDs, and rejecting empty inputs or usernames (`@user`) with informative `@userinfobot` guidance.
4. `verify_agy_binary(agy_bin_path=None)` checking for the Google Antigravity CLI executable.

**Blocked by:** None (can start immediately — Frontier)

**Status:** resolved

## Acceptance Criteria
- [x] `TokenValidationResult` dataclass is defined and exported in `manage.py`.
- [x] `validate_token("123:ABC")` format passes without breaking existing test assertions in `tests/test_manage.py`.
- [x] `validate_token` against mocked Telegram `getMe` returning HTTP 200 returns `is_valid=True`, `bot_username`, and `is_verified_online=True`.
- [x] `validate_token` against mocked Telegram `getMe` returning HTTP 401 returns `is_valid=False` and actionable error message.
- [x] `validate_token` under simulated network timeout/exception with `allow_offline=True` returns `is_valid=True`, `warning="Network unreachable. Accepted offline."`, and `is_verified_online=False`.
- [x] `validate_allowed_users("12345, 67890")` returns `(True, [12345, 67890], "")`.
- [x] `validate_allowed_users("123, -1001234567890, 123")` deduplicates and returns `(True, [123, -1001234567890], "")`.
- [x] `validate_allowed_users("")` or whitespace returns `(False, [], "Error: Allowed users cannot be empty...")`.
- [x] `validate_allowed_users("123, @johndoe")` returns `(False, [], "Error: '@johndoe' is not a valid numeric Telegram ID. Use @userinfobot to obtain your numeric ID.")`.
- [x] `verify_agy_binary("/nonexistent/bin/agy")` returns `(False, "...")` and returns `(True, path)` when an executable binary is present.
- [x] All unit tests in `tests/test_manage.py` and existing test suite pass with zero regressions (`.venv/bin/pytest`).
