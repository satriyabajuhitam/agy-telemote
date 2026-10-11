# 08: Enforce Project Boundary, Bounded Teardown & Queue Hygiene

## Primary Sources & Contract References
- **Master Specification**: [.scratch/encapsulate-topic-queue/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/encapsulate-topic-queue/spec.md) (Section 5: Security & Validation Rules; Section 2.A US 19)
- **ADRs**:
  - [ADR-0008: Encapsulate Concurrency Control and Dispatch Lifecycle into Topic Queue](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0008-encapsulate-concurrency-control-in-topic-queue.md)
  - [ADR-0003: Single-Project Gateway Directory Isolation](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0003-single-project-gateway-directory-isolation.md)
- **Code Review Findings**:
  - `[SPEC-DIV-02]`: Target Project Boundary Check Incomplete.
  - `[SPEC-DIV-03]`: Unbounded Teardown Execution in `cancel_all`.
  - `[WARN-01]`: Inappropriate Intimacy (`list(q._queue)`).
  - `[HYG-01]`: Monkey-Patching Undeclared Attribute onto `QueuedTurn`.
  - `[HYG-02]`: Duplicated Status String Construction.
  - `[HYG-03]`: Side-Effect Ternary Expression for Logging.

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `src/tasks.py` (`_execute_turn`, `cancel_all`, `QueuedTurn`, `TelegramQueueNotifier`)
  - `tests/test_tasks.py` (Boundary containment & timeout tests)
- **Prohibitions (What NOT to do)**:
  - Do NOT allow any workspace directory outside `config.PROJECT_DIR` boundary to be used for agent execution.
  - Do NOT allow `cancel_all` to hang indefinitely if a drain operation stalls.
  - Do NOT access private `_queue` attribute of `asyncio.Queue`.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 1: Fast / Standard` (`flash` class)
- **Recommended Model**: `Gemini 3.8 Flash (High)`
- **Model Rationale & Fallback**: Concrete validation guards, timeout wrapping, dataclass type hygiene, and code smell refactoring.

## What to build
1. **Target Project Boundary Containment**:
   - In `TopicQueue._execute_turn()`, validate `raw_ws` using `pathlib.Path`: verify that `Path(raw_ws).resolve() == Path(config.PROJECT_DIR).resolve()` or `Path(raw_ws).resolve().is_relative_to(Path(config.PROJECT_DIR).resolve())`. If invalid, non-existent, or outside `config.PROJECT_DIR`, fall back strictly to `str(config.PROJECT_DIR)`.
2. **Bounded Teardown in `cancel_all`**:
   - Wrap the entire `cancel_all()` sequence (including the `for thread_id in all_threads: await self.drain(thread_id)` loop) in `asyncio.wait_for(..., timeout=timeout)` with `contextlib.suppress(asyncio.TimeoutError)`.
3. **Queue Encapsulation & Code Hygiene Refactoring**:
   - In `QueuedTurn` dataclass, add explicit field `legacy_execute_fn: Optional[Callable[[], Any]] = None`.
   - In `TopicQueue`, eliminate private `list(q._queue)` access; inspect pending turns through an encapsulated buffer or safe inspection method.
   - In `TelegramQueueNotifier`, extract the duplicated status message rendering logic into a private helper function `_render_status_text(position: int) -> str`.
   - In `_execute_turn`, replace the ternary logging one-liner with standard `if is_cancel: logger.info(...) else: logger.exception(...)`.
4. **Deterministic Verification Tests**:
   - Add unit tests in `tests/test_tasks.py` verifying that topic configurations pointing to external directories (`/tmp`, `/etc`) fall back strictly to `config.PROJECT_DIR`.
   - Add unit tests verifying `cancel_all()` respects `timeout`.

**Blocked by:** 07

**Status:** resolved

## Acceptance Criteria
- [x] `TopicQueue._execute_turn()` strictly validates `workspace_path` containment within `config.PROJECT_DIR`.
- [x] `cancel_all(timeout=...)` guards the entire draining and teardown process within the specified timeout.
- [x] Private `q._queue` access is eliminated from `src/tasks.py`.
- [x] `QueuedTurn` defines `legacy_execute_fn: Optional[Callable[[], Any]] = None` directly in its dataclass schema.
- [x] Status message rendering in `TelegramQueueNotifier` is deduplicated via a helper method.
- [x] Ternary logging expression in `_execute_turn` is refactored to standard `if/else`.
- [x] All tests in `tests/test_tasks.py` pass and `.venv/bin/ruff check .` succeeds.
