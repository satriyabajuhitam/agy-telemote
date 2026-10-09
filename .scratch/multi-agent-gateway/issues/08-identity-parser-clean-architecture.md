# 08: Identity Parser Clean Architecture & Primitive Obsession Refactor

## Primary Sources & Contract References
- **Master Specification**: [.scratch/multi-agent-gateway/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/multi-agent-gateway/spec.md)
- **Governing ADRs**:
  - [ADR-0004: Multi-Agent Isolation Architecture](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0004-multi-agent-colocated-state-and-passive-soul-awareness.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md)
- **Originating Code Review**: [Issue 02 Standards Review & Fowler Smell Audit](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/multi-agent-gateway/issues/02-passive-soul-awareness-engine.md)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `src/identity.py`
  - `tests/test_identity.py`
- **Prohibitions (What NOT to do)**:
  - Do NOT break or change the public contract `parse_agent_profile(target_project: Path | str) -> AgentProfile`.
  - Do NOT import third-party packages or runtime dependencies; maintain pure Python standard library parsing.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 1: Fast / Standard` (`flash` class)
- **Recommended Model**: `Gemini Flash` (active generation: e.g. `Gemini 3.8 Flash (High)`)
- **Model Rationale & Fallback**: Internal module refactoring guarded by existing comprehensive test suites.

## What to build
Refactor `src/identity.py` to eliminate Martin Fowler code smells (*Primitive Obsession*, *Data Clumps*, and *Divergent Change / Long Method*):
1. Eliminate *Primitive Obsession* / *Data Clumps*:
   - Replace internal 3-tuple return types `tuple[Optional[str], Optional[str], Optional[str]]` with a typed dataclass:
     ```python
     @dataclass(frozen=True)
     class _ParsedIdentity:
         name: Optional[str] = None
         archetype: Optional[str] = None
         description: Optional[str] = None
     ```
2. Decompose *Long Method* (`_parse_soul_markdown`):
   - Break down the >100 line method into modular, single-responsibility helper functions:
     - `_parse_frontmatter_identity(content: str) -> Optional[_ParsedIdentity]`
     - `_parse_section_identity(content: str) -> Optional[_ParsedIdentity]`
     - `_parse_delimiter_pattern(line: str) -> Optional[_ParsedIdentity]` (handling Patterns A, B, C, D)
3. Ensure 100% backward compatibility with all test cases in `tests/test_identity.py`.

**Blocked by:** None (can start immediately — Frontier)

**Status:** resolved

## Acceptance Criteria
- [x] Internal parser functions in `src/identity.py` return typed `_ParsedIdentity` objects instead of raw tuples.
- [x] `_parse_soul_markdown()` is decomposed into small, single-responsibility sub-parsers.
- [x] The public API contract `parse_agent_profile()` retains identical behavior and return type (`AgentProfile`).
- [x] 100% of unit tests in `tests/test_identity.py` pass without regression.
