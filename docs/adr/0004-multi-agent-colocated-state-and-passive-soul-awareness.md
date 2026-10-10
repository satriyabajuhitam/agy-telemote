# 0004: Multi-Agent Isolation Architecture (Dedicated Gateways, Colocated State, and Passive Soul-Awareness)

To support arbitrary teams of specialized agents with distinct personas and project scopes without multi-tenant crosstalk or rate-limit contention, we structure `agy-telemote` as a generic, parameterized multi-instance gateway platform.

Each agent runs as an isolated Gateway instance (`agy-telemote@<agent>.service`) bound to a dedicated Telegram Bot token and an arbitrary Target Project (`PROJECT_DIR`). All runtime state is encapsulated inside `PROJECT_DIR/.gateway/` (database at `state.db`, uploads at `uploads/`), automatically protected via `.gitignore`. The Gateway passively inspects agent identity metadata (`SOUL.md` / `AGENTS.md`) for Telegram UI presentation while maintaining complete architectural decoupling from external memory engines.

## Consequences

- **Positive:** Full isolation per agent — zero cross-agent token collisions, independent process memory, and dedicated Telegram rate limits.
- **Positive:** Self-contained Target Projects — each directory encapsulates its own `.gateway/state.db` and uploaded artifacts.
- **Positive:** Zero prompt mutation — relies entirely on native Antigravity CLI workspace discovery.
- **Positive:** Generic and unconstrained — users can spin up any custom agent role or workspace dynamically.
- **Negative:** Multiple running agents require provisioning distinct Telegram Bot tokens and running separate systemd user services.
