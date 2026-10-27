# Antigravity Telemote Workspace Rules & Invariants

Operational constraints, security boundaries, and lifecycle invariants for Antigravity agents operating within an attached workspace.

---

## 1. Single-Project Mode Boundary

- **Target Project Containment**: The agent operates strictly within the designated target project directory anchored by `PROJECT_DIR`.
- **Shared Host Engine Isolation**: Never modify, inspect, or tamper with the shared host engine codebase, parent directories, or adjacent project directories.
- **Dedicated Gateway Workspace Assets**: Persistent gateway data (`.gateway/state.db`, `.gateway/uploads/`, and `.env`) is strictly scoped to this target project. Credentials and state databases must never be exported or leaked outside the project boundary.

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
