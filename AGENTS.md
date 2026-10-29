# AGENTS.md

## Agent skills

### Issue tracker

Issues and specs live as local markdown files under `.scratch/<feature-slug>/`. See `docs/agents/issue-tracker.md`.

### Triage labels

Canonical triage roles mapped to standard status labels (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context layout (`CONTEXT.md` and `docs/adr/` at repo root). See `docs/agents/domain.md`.

### Command execution and test discipline

Run tests and linters via `.venv/bin/pytest` and `.venv/bin/ruff`. For tests taking <60s, prefer synchronous execution or verify background tasks immediately to prevent silent stalls. See `docs/agents/command-execution.md`.

### Matt Pocock engineering skills

25 engineering workflow skills packaged as a plugin at `.agents/plugins/matt-pocock/`. Entry point: `ask-matt` skill — use it to navigate to the right flow.

### Shared topic title synchronization

For topic title synchronization and Telegram topic API handling across commands and intake, use `src.presentation.sync_topic_title` instead of duplicating API calls.

