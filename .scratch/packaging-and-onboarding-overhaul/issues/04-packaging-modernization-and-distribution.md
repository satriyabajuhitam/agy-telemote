# 04: Packaging Modernization & Lightweight Distribution

## Primary Sources & Contract References
- **Master Specification**: [.scratch/packaging-and-onboarding-overhaul/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/packaging-and-onboarding-overhaul/spec.md)
- **Governing ADRs**: [ADR-002 in DECISIONS.md](file:///srv/agy-workspaces/booster/agy-telemote/DECISIONS.md#L25), [ADR-003 in DECISIONS.md](file:///srv/agy-workspaces/booster/agy-telemote/DECISIONS.md#L43), [ADR-005 in DECISIONS.md](file:///srv/agy-workspaces/booster/agy-telemote/DECISIONS.md#L90)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (`Gateway`, `Target Project`, `State Database`, `Voice Transcriber`)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `pyproject.toml` (package metadata, dependencies, scripts, package-data)
  - `requirements.txt` (core lightweight dependencies)
  - `docker-compose.yml` (cleaned volume mounts)
  - `.env.example` (STT watchdog TTL sync)
  - `tests/test_packaging.py` (packaging verification tests)
- **Prohibitions (What NOT to do)**:
  - DO NOT rename or refactor `src/` to `src/agy_telemote/` in this milestone, preserving all 342 existing test import paths (`from src import ...`).
  - DO NOT retain `faster-whisper` as a mandatory dependency in `dependencies` or `requirements.txt`; it MUST be an optional extra `[project.optional-dependencies] voice = ["faster-whisper>=1.0.0"]`.
  - DO NOT omit `migrations/*.sql` or `systemd/*.service` from package data.
  - DO NOT mount `./gateway.db` in `docker-compose.yml`; database state resides encapsulated in `${PROJECT_DIR}/.gateway/state.db`.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 1: Fast / Standard` (`flash` class)
- **Recommended Model**: `Gemini 3.8 Flash (High)` (active runtime equivalent)
- **Model Rationale & Fallback**: Setuptools packaging configuration, Docker Compose alignment, and package verification assertions.

## What to build
Modernized setuptools packaging and lightweight distribution configuration:
1. Update `pyproject.toml`:
   - `[tool.setuptools] py-modules = ["manage"]`
   - `[tool.setuptools.packages.find] where = ["."] include = ["src*", "migrations*"]`
   - `[tool.setuptools.package-data] migrations = ["*.sql"] src = ["../systemd/*.service"]`
   - Separate `faster-whisper>=1.0.0` into `[project.optional-dependencies] voice = ["faster-whisper>=1.0.0"]`.
   - Register console script entry points: `agy-telemote = "src.bot:main"` and `agy-telemote-manage = "manage:main"`.
2. Update `requirements.txt` to keep core installation lightweight (<30MB) and safe from VPS OOM kills, documenting `pip install -e .[voice]` for optional speech-to-text.
3. Clean `docker-compose.yml`: remove obsolete `./gateway.db` and `./uploads` volume mounts, ensuring `${PROJECT_DIR}:${PROJECT_DIR}` is mounted canonically.
4. Synchronize `.env.example`: ensure `STT_IDLE_TTL=300`.
5. Add `tests/test_packaging.py` verifying package discovery and migration inclusion.

**Blocked by:** Ticket 02, Ticket 03

**Status:** closed

## Acceptance Criteria
- [x] `pyproject.toml` defines `[project.scripts]` mapping `agy-telemote` and `agy-telemote-manage`.
- [x] Core dependencies in `pyproject.toml` and `requirements.txt` do not include `faster-whisper`.
- [x] Optional dependency `[project.optional-dependencies] voice` is defined for `faster-whisper>=1.0.0`.
- [x] Package data includes `migrations/*.sql` and `systemd/*.service`.
- [x] `docker-compose.yml` mounts `${PROJECT_DIR}:${PROJECT_DIR}` and removes obsolete `gateway.db` binds.
- [x] `.env.example` lists `STT_IDLE_TTL=300`.
- [x] `tests/test_packaging.py` asserts that `setuptools` discovers `src` and bundles SQL migrations in distribution archives.
- [x] Full pytest suite passes (`.venv/bin/pytest`).
