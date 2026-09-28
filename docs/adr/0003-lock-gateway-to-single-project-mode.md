# 0003: Lock Gateway to Single-Project Mode

Dynamic multi-workspace management (where each Telegram forum topic could bind to arbitrary directories via `/create` or `/bind`) caused UX friction ("No Project" unbound topics), security risks (path traversal), unnecessary disk I/O scanning project JSONs, and mismatched VPS/container deployment realities.

We locked `agy-telemote` strictly into 100% Single-Project Mode anchored to a single target directory configured via `PROJECT_DIR`. Telegram forum topics represent individual conversation threads within this single project, uploads go to `PROJECT_DIR/uploads/`, and multi-workspace commands are deprecated in favor of unified project execution.

## Consequences

- **Positive:** Zero setup friction — every topic is immediately ready for coding tasks on the project without manual path binding.
- **Positive:** Eliminates workspace path drift, unbound topic states, and path traversal risks.
- **Positive:** Predictable artifact delivery and upload tracking within the project's own repository (`uploads/`).
- **Positive:** Faster CLI invocation through cached project ID lookups.
- **Negative:** Managing multiple distinct codebases simultaneously requires running multiple gateway instances (e.g. via separate Docker Compose services or systemd user units with dedicated `PROJECT_DIR` and bot tokens).
