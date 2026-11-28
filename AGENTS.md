# AGENTS.md

## Agent skills

### Issue tracker

Issues and specs live as local markdown files under `.scratch/<feature-slug>/`. See `docs/agents/issue-tracker.md`.

### Triage labels

Canonical triage roles mapped to standard status labels (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context layout (`CONTEXT.md` and `docs/adr/` at repo root). See `docs/agents/domain.md`.

### Command execution and test discipline

Run tests and linters via `.venv/bin/pytest` and `.venv/bin/ruff`. For tests taking <60s, prefer synchronous execution or verify background tasks immediately to prevent silent stalls. When inspecting SQLite databases, use `.venv/bin/python -c "import sqlite3..."` as the `sqlite3` CLI binary is not installed on this host. See `docs/agents/command-execution.md`.

### Gateway service and journal logs

The active gateway daemon runs as user systemd service `agy-telemote.service`. Check status with `systemctl --user status agy-telemote.service` and inspect journal logs with `journalctl --user -u agy-telemote.service -n 50 --no-pager`. The active SQLite database location is defined by `DB_PATH` in `.env` (typically `.gateway/state.db` within the target project).

### Matt Pocock engineering skills

25 engineering workflow skills packaged as a plugin at `.agents/plugins/agy-matt/`. Entry point: `ask-matt` skill — use it to navigate to the right flow. Invoke plugin workflow scripts via `.agents/plugins/agy-matt/scripts/agy-matt`.

### Shared topic title synchronization

For topic title synchronization and Telegram topic API handling across commands and intake, use `src.presentation.sync_topic_title` instead of duplicating API calls.

