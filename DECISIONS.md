# Architecture Decision Records (ADR) - `tele-gateway`

This document records the architectural decisions made in `tele-gateway`.

---

## ADR-001: Standalone CLI Streaming Decoupling (Replacing Language Server Remote Control Polling)

### Context
Historically, the gateway attempted to connect to Antigravity via an internal Language Server HTTP/2 daemon by scanning `/proc` and logs for CSRF tokens and ephemeral ports. This introduced several production vulnerabilities:
- High fragility: Ephemeral port shifts and missing `/proc` access in containerized environments broke communication.
- Self-mutating `.env`: Writing discovered CSRF tokens back into `.env` created race conditions and file system mutation hazards.
- Daemon collisions: Direct RPC interaction could collide with active IDE sessions.

### Decision
Decouple completely from internal Language Server HTTP/2 polling. Spawns isolated `agy` CLI subprocesses (`agy -p ... --output-format stream-json --dangerously-skip-permissions`) with Linux process isolation (`PR_SET_PDEATHSIG` process group termination).

### Consequences
- **Positive:** Zero port collisions, robust process lifecycle, runs reliably inside or outside containers.
- **Positive:** Removed `src/discovery.py` and self-mutating `.env` logic.
- **Negative:** Interactive multi-choice questions are auto-skipped via `--dangerously-skip-permissions` instead of bi-directional RPC prompts.

---

## ADR-002: Modular Testing Suite & CI Packaging Standard

### Context
All previous verifications were standalone scripts placed in `scratch/` which was gitignored. New contributors had zero tracked tests, no linting standards, and no CI pipeline on GitHub.

### Decision
1. Standardize on `pytest` and `pytest-asyncio` located in `tests/`.
2. Adopt `ruff` for code quality checks.
3. Add `pyproject.toml` with `setuptools` build system and standard dependency metadata.
4. Establish GitHub Actions CI matrix (`.github/workflows/ci.yml`) for Python 3.10, 3.11, and 3.12.
5. Provide multi-stage `Dockerfile` and `docker-compose.yml` for containerized deployments.

### Consequences
- Continuous verification on every pull request.
- Seamless onboarding for external contributors receiving access to the GitHub repository.
