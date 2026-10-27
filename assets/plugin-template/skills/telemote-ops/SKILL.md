---
name: telemote-ops
description: >-
  Operational runbook and diagnostic procedures for inspecting Telegram gateway health,
  tailing bot.log, and querying the background service status in an attached workspace.
  Use when diagnosing gateway connectivity, verifying service status, or inspecting logs.
---

# Telemote Ops: Telegram Gateway Operations & Diagnostics

Executable procedures and diagnostic workflows for Antigravity agents operating in an attached workspace with `agy-telemote`.

This skill provides deterministic commands and inspection patterns to verify gateway health, tail runtime logs, and query service status without hallucinating commands or violating workspace boundaries.

---

## 1. Gateway Background Service Status

To inspect or query the status of the local gateway background service, execute the following commands based on the available tooling:

### Using the Management CLI
From the host or workspace root:
```bash
# Query status of a specific instance slug
./manage.py status <slug>

# Or using the installed console entrypoint
agy-telemote-manage status <slug>
```

### Direct Systemd Service Query
When managing systemd user units directly on the host machine:
```bash
# Query service status and active state
systemctl --user status agy-telemote@<slug>

# Check if active without verbose output (exit code 0 = active)
systemctl --user is-active agy-telemote@<slug>
```

### Non-Systemd / Container Environments
If running standalone or inside a container where systemd is absent:
```bash
# Check running Python gateway processes
pgrep -fl "src.bot" || ps aux | grep "src.bot"
```

---

## 2. Inspect Gateway Health

Verify the end-to-end health of the gateway service by validating process execution, credentials, database accessibility, and connection state.

### Diagnostic Checklist

1. **Service Liveness**:
   - Verify that the gateway process is running and not in a crash loop (`systemctl --user status agy-telemote@<slug>`).
   - Check process restart counters. Rapid restarts indicate invalid configuration or failed initialization.

2. **Configuration & Credentials**:
   - Verify that `.env` exists in the target project root with restricted permissions (`0600`):
     ```bash
     ls -l .env
     ```
   - Ensure `BOT_TOKEN` is set and non-empty.
   - Verify `ALLOWED_USERS` contains the intended numeric Telegram user IDs.

3. **Storage & State Directory Health**:
   - Verify that `.gateway/` directory exists with directory permissions `0700`:
     ```bash
     ls -ld .gateway
     ```
   - Check database accessibility and integrity:
     ```bash
     sqlite3 .gateway/state.db "PRAGMA integrity_check;"
     ```

4. **Telegram Connection State**:
   - Verify the gateway is successfully communicating with Telegram's Bot API (polling updates or processing webhooks) by inspecting startup messages in `bot.log` or systemd journal logs.

---

## 3. Tail Gateway Logs (`bot.log`)

To inspect recent runtime activity, debug error traces, or monitor live events:

### Tailing `bot.log` Directly
If file logging is directed to `bot.log` or `.gateway/bot.log`:
```bash
# Tail the last 100 lines of bot.log
tail -n 100 -f bot.log

# Or check gateway state log if located under .gateway/
tail -n 100 -f .gateway/bot.log
```

### Tailing via Systemd Journalctl
When the gateway runs as a systemd user unit, output is captured by journald:
```bash
# Follow logs in real-time
journalctl --user -u agy-telemote@<slug> -f

# View the last 50 log entries with full timestamps
journalctl --user -u agy-telemote@<slug> -n 50 --no-pager
```

### Tailing via Management CLI
```bash
# Stream logs using manage.py
./manage.py logs <slug>
```

---

## 4. Common Troubleshooting Patterns

### Gateway Crash on Startup: `Unit agy-telemote@<slug>.service entered failed state`
1. Run `journalctl --user -u agy-telemote@<slug> -n 30 --no-pager` or tail `bot.log` to view Python traceback.
2. Check for missing virtualenv dependencies or invalid `.env` syntax.
3. Validate that the Python interpreter path configured in the systemd unit matches the host virtualenv (`.venv/bin/python`).

### Unresponsive Bot in Supergroup / Forum Topic
1. Check `bot.log` for `TelegramNetworkError` or `TimedOut` exceptions.
2. Verify that group privacy mode is configured appropriately in BotFather if the bot needs to receive messages across topics.
3. Check `ALLOWED_USERS` in `.env` to confirm the sender's user ID is authorized.
