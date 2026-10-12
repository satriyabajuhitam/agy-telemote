# 05: User-Centric Documentation & Troubleshooting Overhaul

## Primary Sources & Contract References
- **Master Specification**: [.scratch/packaging-and-onboarding-overhaul/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/packaging-and-onboarding-overhaul/spec.md)
- **Governing ADRs**: [ADR-003 in DECISIONS.md](file:///srv/agy-workspaces/booster/agy-telemote/DECISIONS.md#L43), [ADR-004 in DECISIONS.md](file:///srv/agy-workspaces/booster/agy-telemote/DECISIONS.md#L71), [ADR-005 in DECISIONS.md](file:///srv/agy-workspaces/booster/agy-telemote/DECISIONS.md#L90)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (`Gateway`, `Topic`, `Session`, `Target Project`, `Voice Transcriber`, `Subprocess Runner`, `Turn`)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `README.md`
- **Prohibitions (What NOT to do)**:
  - DO NOT promise "native New Topic button" in 1-on-1 private DMs; explicitly explain the difference between 1-on-1 DM (single continuous session) and Supergroup with Topics (multi-topic tabs).
  - DO NOT place multi-agent fleet commands as the primary option for first-time users.
  - DO NOT document hyphenated `/grill-me` or `/teamwork-preview` as the primary Telegram autocomplete commands; show Telegram's `/grill_me` and `/teamwork` commands.
  - DO NOT use non-canonical domain synonyms (`workspace`, `server`, `daemon`, `STT model`).
  - DO NOT include obsolete instructions like `touch gateway.db`.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 1: Fast / Standard` (`flash` class)
- **Recommended Model**: `Gemini 3.8 Flash (High)` (active runtime equivalent)
- **Model Rationale & Fallback**: Documentation restructuring, technical copywriting, and troubleshooting cataloging.

## What to build
A comprehensive, beginner-friendly overhaul of `README.md` reflecting the actual codebase architecture:
1. Reorder Quick Start into 3 clear tiers from simplest to advanced:
   - **Tier 1 (Beginner):** Direct Run (`python -m src.bot`) with real-time interactive terminal logs.
   - **Tier 2 (VPS Standalone):** Automated Linux Background Service (`./install.sh`).
   - **Tier 3 (Advanced):** Multi-Agent Fleet Coordinator (`./manage.py`).
2. Add a mandatory **"Step 0: Prerequisites & Credentials"** walkthrough:
   - Creating a bot via `@BotFather` (`/newbot`).
   - Obtaining the numeric User ID via `@userinfobot` with an explicit warning: *Do not enter your @username*.
   - Verifying Google Antigravity CLI (`agy --version`) and system requirements (`ffmpeg`).
3. Accurately document the **Dual-Interface Paradigm**:
   - 1-on-1 Private DM as Single Continuous Session (reset by `/new`).
   - Supergroup with Topics as Multi-Topic Parallel Sessions (with native Telegram topic tabs).
4. Synchronize commands and configurations:
   - Telegram slash command menu: `/grill_me`, `/teamwork`.
   - Lifecycle commands in `manage.py`: include `./manage.py run <slug>` and `./manage.py restart <slug>`.
   - Voice Transcriber TTL: consistently 300 seconds.
   - Clean Docker Compose setup without `touch gateway.db`.
5. Add an actionable **Troubleshooting & FAQ** section covering:
   - Bot silent / non-responsive (numeric user ID check).
   - Voice notes failing (`ffmpeg` check).
   - `FileNotFoundError: agy` (`AGY_BIN` path check).
   - Background service dying on SSH disconnect (`loginctl enable-linger`).
   - Telegram 409 Conflict error (active service collision check).

**Blocked by:** Ticket 03, Ticket 04

**Status:** resolved

## Acceptance Criteria
- [x] `README.md` features Tier 1 (Direct Run) as the recommended first step for beginners.
- [x] Step 0 provides step-by-step guidance for `@BotFather` and numeric ID via `@userinfobot`.
- [x] Dual-interface section accurately distinguishes 1-on-1 DM and Supergroup Topics.
- [x] Telegram commands list displays `/grill_me` and `/teamwork` matching the Telegram autocomplete menu.
- [x] Lifecycle section documents `./manage.py run <slug>` and `./manage.py restart <slug>`.
- [x] Voice Transcriber TTL is documented as 300 seconds across all tables and prose.
- [x] Obsolete `touch gateway.db` instruction is removed from Docker instructions.
- [x] Troubleshooting section provides actionable fixes for the 5 most common failure modes.
- [x] Documentation strictly adheres to domain terms in `CONTEXT.md`.
