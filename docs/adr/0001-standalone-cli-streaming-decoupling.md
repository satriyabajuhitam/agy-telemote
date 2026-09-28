# 0001: Standalone CLI Streaming Decoupling

Historically, the gateway attempted to connect to Antigravity via an internal Language Server HTTP/2 daemon by scanning `/proc` and logs for CSRF tokens and ephemeral ports. This introduced fragility, race conditions in `.env`, and collisions with IDE sessions.

We decoupled completely from Language Server HTTP/2 polling by spawning isolated `agy` CLI subprocesses (`agy -p ... --output-format stream-json --dangerously-skip-permissions`) with Linux process group isolation (`PR_SET_PDEATHSIG`).

## Consequences

- **Positive:** Zero port collisions, robust process lifecycle, runs reliably inside or outside containers.
- **Positive:** Removed `src/discovery.py` and self-mutating `.env` logic.
- **Negative:** Interactive multi-choice questions are auto-skipped via `--dangerously-skip-permissions` instead of bi-directional RPC prompts.
