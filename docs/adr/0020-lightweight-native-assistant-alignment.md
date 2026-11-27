# ADR-0020: Lightweight Native Personal Assistant Hub Alignment

## Status
Accepted (amends ADR-0004, ADR-0010, and ADR-0019)

## Context
The `/personal-assistant-builder` skill establishes a Lightweight Native multi-assistant workspace standard: an **Assistant Hub** root (default `~/my-assistants/`) containing isolated per-agent Git repositories (`<root>/<agent-slug>/.git`), a shared read-only context layer (`<root>/shared/USER.md`, optional `BUSINESS.md`, `knowledge/`, `skills/`), and an optional cross-agent deliverable directory (`<root>/exchange/`). Each assistant declares its identity via `.agents/rules/01-identity.md` and `.agents/rules/02-soul.md` (`trigger: always_on`) and pulls shared user context via `@[User](/abs/path/...)` inside `AGENTS.md`.

`agy-telemote` previously assumed `.agents/identity/SOUL.md` for passive persona resolution ([ADR-0004](0004-multi-agent-colocated-state-and-passive-soul-awareness.md)), placed `.env` directly inside attached Target Projects ([ADR-0010](0010-workspace-plugin-packaging-and-vps-lifecycle.md)), permitted `/bind` to any subdirectory under `WORKSPACE_ROOT` ([ADR-0019](0019-topic-scoped-workspace-binding-and-deterministic-root.md)), restricted Artifact forwarding strictly to `working_dir` and `BRAIN_DIR`, and wrote flat `{"folderUri": ...}` project resource entries incompatible with Antigravity's native `{"gitFolder": {"folderUri": ...}}` schema.

## 3-Gate Evaluation
1. **Hard to Reverse**: Changing Agent Profile resolution precedence, adding Assistant Hub structural guards to Topic Binding, shifting secret `.env` placement for assistant repositories, and extending Artifact Forwarder root boundaries establish long-lived filesystem and CLI contracts across `manage.py`, `src/identity.py`, `src/workspace.py`, `src/projects.py`, and `src/turn_runner.py`.
2. **Surprising Without Context**: Future contributors would reasonably question why `shared/` and `exchange/` are blocked only inside Assistant Hubs, why `manage.py attach --assistant` withholds local `.env` files despite ADR-0010, and why the Artifact Forwarder accepts sibling `exchange/` paths outside `working_dir`.
3. **Real Trade-Off**:
   - Rejected a global name blocklist for `shared`/`exchange` to avoid false positives on ordinary coding repositories.
   - Rejected removing local `.env` globally in `manage.py attach` to maintain backward compatibility with ADR-0010 non-assistant deployments.
   - Rejected opening `shared/` to Artifact forwarding or Topic Binding to preserve the Identity Mutability Guard and prevent secret/profile exposure.

## Decision
1. **Contextual Guard for Reserved Hub Directories (Amends ADR-0019)**:
   - Detect an **Assistant Hub** structurally when a parent root contains `shared/USER.md` (or is explicitly configured as a hub root).
   - Within an Assistant Hub, classify `shared/` and `exchange/` as **Reserved Hub Directories** and fail closed on `/bind`, `/new --dir`, and `manage.py attach` targeting them, while leaving non-hub repositories named `shared` or `exchange` unaffected.

2. **Host-First Secret Hygiene for Assistant Repositories (Amends ADR-0010)**:
   - Preserve host-only `.env` storage in `manage.py new`.
   - For `manage.py attach`, support an `--assistant` preset (and automatic assistant workspace detection) that stores `.env` exclusively in host configuration (`~/.config/agy-telemote/<slug>.env` or `environments/<slug>.env`) without writing secrets inside the assistant's `.git` workspace.
   - Retain ADR-0010 local `.env` behavior for ordinary non-assistant projects, while unconditionally adding both `.gateway/` and `.env` to `.gitignore` when attaching.

3. **Non-Destructive Assistant Provisioning & Audit (`manage.py`)**:
   - Add `--lock-single-project` and `--assistant` flags to `manage.py new` and `manage.py attach`. When `--assistant` is used, default `LOCK_SINGLE_PROJECT=true` for dedicated Tier 3 single-assistant bots and run Lightweight Native compatibility checks (`.git`, clean parent root, no `rules.json`, `AGENTS.md` + `@[User]`, `01-identity.md` / `02-soul.md` frontmatter, 24 KB expanded budget).
   - Emit non-blocking `[WARN]` diagnostics by default unless `--strict` is passed, and expose an explicit `manage.py doctor <slug>` inspection command.

4. **Bounded Cross-Agent Exchange Artifact Forwarding**:
   - Allow the Artifact Forwarder to deliver read-only deliverable artifacts written inside an **Exchange Directory**, resolved either via explicit `EXCHANGE_DIR` in `.env` or via bounded sibling auto-discovery (`<working_dir.parent>/exchange/`) strictly when `working_dir` belongs to a verified Assistant Hub (`03-handoff.md` present or sibling `../shared/USER.md` exists).
   - Enforce symlink-escape and path-traversal rejection so `shared/` and arbitrary sibling folders remain strictly inaccessible.

5. **Native Antigravity Project Resource Schema & Passive Permission Grants (`src/projects.py`)**:
   - Emit `{"gitFolder": {"folderUri": "file://..."}}` (matching live Antigravity `~/.gemini/config/projects/*.json` records and `verify_assistant.py --smoke-test`) when auto-registering Git-backed workspaces, while continuing to read both nested and legacy flat `folderUri` entries.
   - Remain strictly passive regarding Antigravity IDE `permissionGrants` (never auto-mutating internal IDE grant schemas); surface an `[INFO]` reminder in `manage.py doctor` whenever `shared/knowledge/` or `exchange/` is present so operators can configure Desktop IDE grants if sharing the workspace with Antigravity Desktop.

6. **Lightweight Native Agent Profile Precedence & Passive Presentation (Amends ADR-0004)**:
   - Resolve `AgentProfile` in strict precedence order: `1) .agents/rules/01-identity.md` (extracting `Name`, `Role` → `archetype`, `Core Domain`, `Vibe`, `Emoji`, supporting both `**Key:**` and `**Key**:`) → `2) .agents/identity/SOUL.md` (legacy fallback) → `3) AGENTS.md` → `4) directory basename`.
   - Resolve `/start` against the active topic's bound workspace (falling back to `PROJECT_DIR`), greet with `Emoji + Name (Role)` when present, and use role-neutral phrasing instead of coding-only copy.
   - Surface passive Lightweight Native context-layer diagnostics in `/status` (`Vibe`, `Identity Source`, active status of `USER.md`, `BUSINESS.md`, `03-handoff.md`, `skills.json`, and broken `@[...]` include warnings) and show resolved assistant identity in `/bind` and `/new` confirmations.

7. **Hub-Mode Assistant Discovery in `/bind` (Amends ADR-0019)**:
   - When `/bind` is invoked without arguments and `WORKSPACE_ROOT` is structurally detected as an **Assistant Hub**, append an **Available Assistants** directory listing (`slug — Emoji Name (Role)` parsed from `01-identity.md`), excluding Reserved Hub Directories (`shared/`, `exchange/`) and hidden directories, without adding a separate Telegram slash command.

## Consequences
- **Positive:** Supports both deployment topologies seamlessly — dedicated Tier 3 bots per assistant (`LOCK_SINGLE_PROJECT=true`) and single-bot Assistant Hubs (`LOCK_SINGLE_PROJECT=false` with per-topic `/bind`).
- **Positive:** Eliminates risk of committing `TELEGRAM_BOT_TOKEN` into per-assistant Git repositories or polluting `shared/` and `exchange/` with `.gateway/` state.
- **Positive:** Cross-agent deliverables published to `exchange/` are forwarded automatically to Telegram without weakening workspace containment.
- **Negative:** Adds structural hub detection rules that must stay aligned with `/personal-assistant-builder` invariants if the skill layout evolves.
