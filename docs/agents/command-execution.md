# Command Execution and Test Discipline

## Python Environment

The repository uses a virtual environment located at `.venv/`. Always execute Python tools, linters, and test runners using the virtual environment binaries:

- Test Runner: `.venv/bin/pytest`
- Linter / Code Quality: `.venv/bin/ruff`

Do not use system-level `pytest` or `python` directly as they may miss installed dependencies or use an incompatible interpreter.

## Background Command Execution and Reactive Wakeup

When executing commands via background tasks (`run_command` with async delegation):

### 1. The Reactive Wakeup Lifecycle
The platform automatically wakes the agent when a background task completes by delivering a `<SYSTEM_MESSAGE>` with the command's exit code and output. Agents do not need to poll endlessly while a command is actively running.

### 2. Guarding Against Stalled Background Processes
A task only triggers Reactive Wakeup when the process terminates with an exit code. If a subprocess stalls, deadlocks, or hangs before writing output:
- The system will remain in `RUNNING` status indefinitely.
- The automatic wake-up signal will **never fire**, leaving the human user with no response.

### 3. Execution Rules for Fast & Medium Tests (< 60s)
1. **Prefer Synchronous Execution**: For full test runs (which take ~30–45s), set `WaitMsBeforeAsync` large enough (e.g., `45000` to `60000`) or use `-q` flag so the command completes synchronously within the turn whenever possible.
2. **Immediate Health Check on Async Commands**: If a command is sent to the background, verify its log or process status before ending the turn. If the log is 0 bytes and progress shows `never`, the terminal may have stalled—cancel (`kill`) the task and retry immediately.
3. **Use Explicit Shell Timeouts**: For long-running commands, guard with subshell timeouts (e.g., `timeout 90s .venv/bin/pytest -q`) so any unexpected hang terminates cleanly and triggers the wake-up mechanism.

## Host Sandbox & Glob Constraints

On this VPS host environment, standard sandbox mode (`BypassSandbox: false`) fails with:
`sandbox configuration error: readonly /etc/*: globs not supported.`

Agents should execute terminal commands using `BypassSandbox: true` to avoid Turn 1 configuration errors while strictly maintaining atomic execution rules.

