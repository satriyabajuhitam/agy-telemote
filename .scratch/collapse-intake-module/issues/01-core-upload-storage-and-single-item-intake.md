# 01: Core UploadStorage and Single-Item Message Intake

## Primary Sources & Contract References
- **Master Specification**: [.scratch/collapse-intake-module/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/collapse-intake-module/spec.md)
- **Governing ADRs**:
  - [ADR-0003: Lock Gateway to Single-Project Mode](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0003-lock-gateway-to-single-project-mode.md)
  - [ADR-0004: Multi-Agent Isolation Architecture (Colocated State)](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0004-multi-agent-colocated-state-and-passive-soul-awareness.md)
  - [ADR-0006: Collapse Multi-Part Media & Voice Ingestion into an Intake Module](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0006-collapse-multipart-media-and-voice-into-intake-module.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md)

## Target Layout & Architectural Constraints
- **Target Files / Directory**: `src/intake.py`, `tests/test_intake.py`
- **Prohibitions (What NOT to do)**:
  - DO NOT import `src/turn_runner.py` or `src/db.py` in `src/intake.py`. Intake is strictly focused on ingestion and prompt synthesis.
  - DO NOT write any files outside `PROJECT_DIR/.gateway/uploads/`.
  - DO NOT start a live Telegram bot or connect to the network in `tests/test_intake.py`.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 1: Fast / Standard` (`flash` class)
- **Recommended Model**: `Gemini 3.8 Flash (High)`
- **Model Rationale & Fallback**: Bounded vertical slice focusing on deterministic filesystem security rules, dataclass schemas, and straightforward unit tests.

## What to build
Create the foundational `src/intake.py` module establishing `UploadStorage`, `PathTraversalError`, `IngestedPrompt`, and basic single-item message handling in `MessageIntake`:
1. `UploadStorage`:
   - Anchors strictly under `uploads_dir` (`PROJECT_DIR/.gateway/uploads/`).
   - Automatically initializes `.gateway/uploads/.gitignore` with `*\n!.gitignore\n`.
   - Validates candidate paths with `candidate.is_relative_to(uploads_dir)`; raises `PathTraversalError` on violation.
   - Deduplicates filename collisions by appending `_{file_id[:8]}` (with incremental counter fallback).
   - Rejects or prunes 0-byte empty files.
   - Deterministic photo path generation: `photo_<file_id>.jpg`.
2. `MessageIntake.handle_message`:
   - Normalizes command strings: `/grill_me` -> `/grill-me`, `/teamwork` -> `/teamwork-preview`.
   - Ingests text messages and dispatches `IngestedPrompt`.
   - Ingests single documents: downloads file, checks traversal safety, resolves collision names, and synthesizes prompt `"User uploaded document to '{target_path}'. Caption: {caption}"`.
   - Ingests single photos: downloads file and synthesizes prompt `"User uploaded photo to '{target_path}'. Caption: {caption}"`.
   - Invokes `await on_ingested(IngestedPrompt(...))` on completion.
3. Deliver headless unit tests in `tests/test_intake.py` verifying path traversal blocking, collision deduplication, `.gitignore` initialization, and single-item ingestion.

**Blocked by:** None (can start immediately — Frontier)

**Status:** resolved

## Acceptance Criteria
- [x] `UploadStorage` creates `.gateway/uploads/.gitignore` containing `*\n!.gitignore\n` on initialization.
- [x] Attempting to resolve a path traversal payload (e.g. `../../etc/passwd`) raises `PathTraversalError` and writes no files to disk.
- [x] Uploading two documents with identical filenames deduplicates the second with `_{file_id[:8]}`.
- [x] 0-byte empty files are rejected/pruned without crashing.
- [x] Single text, document, and photo messages dispatch a valid `IngestedPrompt` to the `on_ingested` callback.
- [x] `/grill_me` and `/teamwork` slash commands are normalized to Antigravity CLI format.
- [x] All new tests in `tests/test_intake.py` pass cleanly in `.venv/bin/pytest`.
