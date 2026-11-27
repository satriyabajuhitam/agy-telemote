# Antigravity Telemote Workspace Rules & Invariants

Operational constraints, security boundaries, and lifecycle invariants for Antigravity agents operating within an attached workspace.

---

## 1. Workspace Containment, Home Anchor & Single-Project Mode

- **Home Anchor Architecture**: `PROJECT_DIR` serves as the primary Home Anchor hosting persistent gateway configuration and database state (`.gateway/state.db` and, for non-assistant projects, `.env`). Credentials and state databases remain anchored here and must never be exported or leaked outside the project boundary.
- **Host-First Assistant `.env` Hygiene**: Assistant Target Projects (Lightweight Native Git-backed personal assistant workspaces) store `.env` exclusively in host configuration (`~/.config/agy-telemote/<slug>.env` or `environments/<slug>.env`) rather than inside the assistant's Git Target Project. Never place or commit `.env` or Telegram bot credentials inside an assistant's Git Target Project.
- **Per-Topic Binding Override Containment**: Topics may override their active execution directory via Per-Topic Binding Overrides (`/bind`). All bound target project paths must resolve strictly within `WORKSPACE_ROOT` or an administrator-whitelisted path in `ALLOWED_WORKSPACE_ROOTS`. The agent operates within the bound target project for that topic and must never escape authorized workspace roots.
- **Reserved Hub Directory Exclusions**: Within an Assistant Hub (structurally detected via `shared/USER.md` or configured via `ASSISTANT_HUB_ROOT`), the **Reserved Hub Directories** (`shared/`, `exchange/`) are strictly excluded from Per-Topic Binding Overrides (`/bind`, `/new --dir`, and `manage.py attach`) so shared identity context and cross-agent deliverables are never polluted with `.gateway/` state.
- **Per-Project Upload Isolation**: Inbound attachments, photos, documents, and voice assets for a topic are isolated within `<Bound_Target_Project>/.gateway/uploads/` rather than polluting the Home Anchor.
- **Optional Strict Single-Project Mode**: Single-Project Mode is an optional strict mode enabled via `LOCK_SINGLE_PROJECT=true`. When `LOCK_SINGLE_PROJECT=true` is set, Per-Topic Binding Overrides are rejected and all topics lock strictly and unconditionally to `PROJECT_DIR`. When unset or false, topics execute in their bound target project (defaulting to `PROJECT_DIR`).
- **Shared Host Engine Isolation**: Never modify, inspect, or tamper with the shared host engine codebase, parent directories, or unauthorized system paths.

---

## 2. Topic Thread Boundary Awareness

- **Topic Session Isolation**: Every Telegram forum topic and 1-on-1 thread maps 1:1 to an isolated task session and conversation context.
- **Context Integrity**: The agent must maintain strict boundary awareness across distinct topics. Never assume shared execution state, active branch assumptions, or user directives across topic threads unless explicitly cross-referenced.
- **Artifact Scoping**: Deliverables, reports, and code artifacts generated during a turn belong strictly to the requesting topic thread.

---

## 3. Fail-Closed Allowed User Authorization

- **Strict Access Control**: All inbound prompts, command invocations, and remote operations must be authenticated against the configured allowed user list (`ALLOWED_USERS`).
- **Fail-Closed Security Posture**: If user identification or authorization is missing, indeterminate, or unverified, reject the interaction immediately. Never perform side effects or expose sensitive repository state to unauthenticated or unauthorized users.
- **Zero Permissive Fallback**: Bypassing allowed user checking under any runtime condition or error fallback is strictly prohibited.

---

## 4. Background Turn Timeout Handling

- **Bounded Execution Timeouts**: Subprocess runner turns must respect bounded execution timeouts to prevent orphaned background processes and resource leaks.
- **Graceful Termination**: Upon encountering a turn timeout, the agent must cleanly abort active child processes, release file locks, and project the timeout event through the progress stream to inform the user.
- **Watchdog Recovery**: Avoid unmonitored blocking calls or indefinite polling loops during background turn execution.
