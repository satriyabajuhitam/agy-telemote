# 01: Colocated .gateway/ State Encapsulation, Secure Uploads & Silent Migration

## Primary Sources & Contract References
- **Master Specification**: [.scratch/multi-agent-gateway/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/multi-agent-gateway/spec.md)
- **Governing ADRs**:
  - [ADR-0003: Lock Gateway to 100% Single-Project Mode](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0003-lock-gateway-to-single-project-mode.md)
  - [ADR-0004: Multi-Agent Isolation Architecture](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0004-multi-agent-colocated-state-and-passive-soul-awareness.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `src/config.py` (derivations for `GATEWAY_DIR`, `DB_PATH`, `UPLOADS_DIR`)
  - `src/db.py` (`ensure_gateway_directory()`, exclusive lock, silent legacy migration)
  - `src/handlers/messages.py` (route uploads to `.gateway/uploads/`, path traversal hardening)
  - `tests/test_config.py`, `tests/test_db.py`, `tests/test_messages.py`
- **Prohibitions (What NOT to do)**:
  - Do NOT store SQLite database files or upload folders directly in the Target Project root.
  - Do NOT perform lexical-only path validation on uploads (`path.is_relative_to()`); MUST resolve symlinks via `Path.resolve(strict=True)` first.
  - Do NOT perform legacy data migration without acquiring the `.gateway/.migration.lock` exclusive lock.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 2: Deep Reasoning` (`pro` class)
- **Recommended Model**: `Gemini Pro` (active generation: e.g. `Gemini 3.8 Pro`)
- **Model Rationale & Fallback**: High reasoning requirement for concurrent filesystem locking, SQLite migration integrity, and strict symlink security checks. Fallback to `Gemini 3.8 Flash (High)` with strict TDD test execution.

## What to build
Encapsulate all Gateway state and artifacts inside the Target Project under `PROJECT_DIR/.gateway/`:
1. The database default moves to `PROJECT_DIR/.gateway/state.db`.
2. Uploaded documents and photos are stored in `PROJECT_DIR/.gateway/uploads/`.
3. In `ensure_gateway_directory(project_dir)`:
   - Create `.gateway/` and `.gateway/uploads/` with mode `0o700`.
   - Ensure `.gateway/` and `uploads/` are appended to `PROJECT_DIR/.gitignore`.
   - Acquire exclusive lock `.gateway/.migration.lock`.
   - Check if legacy `PROJECT_DIR/uploads/` has files; relocate them into `.gateway/uploads/`.
   - Check if legacy `BASE_DIR/gateway.db` exists and `PROJECT_DIR/.gateway/state.db` does not; migrate the database file.
   - Release lock.
4. Hardened path traversal in `messages.py` by resolving symlinks with `Path.resolve(strict=True)` prior to checking `is_relative_to()`.

**Blocked by:** None (can start immediately — Frontier)

**Status:** resolved

## Acceptance Criteria
- [x] `config.GATEWAY_DIR`, `config.DB_PATH`, and `config.UPLOADS_DIR` resolve cleanly to `PROJECT_DIR / ".gateway"`, `.../state.db`, and `.../uploads/`.
- [x] `ensure_gateway_directory()` creates `.gateway` directories with mode `0o700` and injects `.gateway/` into `PROJECT_DIR/.gitignore`.
- [x] Exclusive lock `.gateway/.migration.lock` prevents concurrent race conditions during legacy migration.
- [x] Legacy files in `PROJECT_DIR/uploads` are relocated to `.gateway/uploads/` automatically.
- [x] Document/photo uploads reject symlinks and path traversal attempts pointing outside `PROJECT_DIR/.gateway/uploads/`.
- [x] Automated tests in `tests/test_config.py`, `tests/test_db.py`, and `tests/test_messages.py` pass cleanly.
