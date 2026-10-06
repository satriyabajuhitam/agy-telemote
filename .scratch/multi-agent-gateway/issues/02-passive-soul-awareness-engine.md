# 02: Passive Soul-Awareness Engine & Identity Presentation

## Primary Sources & Contract References
- **Master Specification**: [.scratch/multi-agent-gateway/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/multi-agent-gateway/spec.md)
- **Governing ADRs**:
  - [ADR-0004: Multi-Agent Isolation Architecture](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0004-multi-agent-colocated-state-and-passive-soul-awareness.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `src/identity.py` (new parser module)
  - `src/handlers/commands.py` (`start_handler`, `status_handler`)
  - `tests/test_identity.py` (new unit test suite)
  - `tests/test_commands.py`
- **Prohibitions (What NOT to do)**:
  - Do NOT import or depend on the `agy-memory` package or runtime.
  - Do NOT mutate, prefix, or alter user prompts sent to the Subprocess Runner (`agy`).
  - Do NOT raise uncaught exceptions during profile parsing; MUST always return a valid `AgentProfile`.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 1: Fast / Standard` (`flash` class)
- **Recommended Model**: `Gemini Flash` (active generation: e.g. `Gemini 3.8 Flash (High)`)
- **Model Rationale & Fallback**: Pure text parsing, dataclass modeling, and string template updates. Highly bounded and straightforward.

## What to build
Build the passive identity extraction engine and present agent persona in Telegram:
1. Create `src/identity.py`:
   - Define `AgentProfile` dataclass: `name: str`, `archetype: Optional[str]`, `source: str`, `description: Optional[str]`.
   - Implement `parse_agent_profile(target_project: Path | str) -> AgentProfile`.
   - Hierarchy:
     - 1. Look for `PROJECT_DIR/.agents/identity/SOUL.md`: extract `# Identity & Archetype` / title / persona.
     - 2. Fallback to `PROJECT_DIR/AGENTS.md`: extract main H1 title and introductory line.
     - 3. Fallback to Target Project directory basename (title-cased).
2. Wire identity presentation into `src/handlers/commands.py`:
   - In `start_handler`: display agent name and archetype in the greeting banner.
   - In `status_handler`: include active Agent Profile and identity source in the status dashboard.
3. Add comprehensive tests in `tests/test_identity.py` covering SOUL.md, AGENTS.md, bare directory, empty files, malformed markdown, and unicode characters.

**Blocked by:** None (can start immediately — Frontier)

**Status:** resolved

## Acceptance Criteria
- [x] `parse_agent_profile()` correctly extracts name and archetype from `.agents/identity/SOUL.md`.
- [x] `parse_agent_profile()` falls back to `AGENTS.md` when `SOUL.md` is absent.
- [x] `parse_agent_profile()` falls back to directory basename when no markdown identity files exist.
- [x] Parser handles empty, malformed, or missing files gracefully without throwing exceptions.
- [x] `/start` message renders agent name and archetype.
- [x] `/status` message renders agent profile details.
- [x] Subprocess Runner prompt invocations remain 100% unaltered.
- [x] Unit tests in `tests/test_identity.py` and `tests/test_commands.py` pass cleanly.
