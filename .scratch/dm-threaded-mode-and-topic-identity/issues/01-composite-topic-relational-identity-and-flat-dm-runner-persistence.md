# 01: Composite Topic Relational Identity & Flat DM Runner Persistence

## Primary Sources & Contract References
- **Master Specification**: [.scratch/dm-threaded-mode-and-topic-identity/spec.md](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/dm-threaded-mode-and-topic-identity/spec.md)
- **Relevant Research / Docs**: [docs/research/telegram-dm-topics-analysis.md](file:///srv/agy-workspaces/booster/agy-telemote/docs/research/telegram-dm-topics-analysis.md)
- **ADRs**: [docs/adr/0009-adaptive-dm-threaded-mode-and-composite-topic-identity.md](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0009-adaptive-dm-threaded-mode-and-composite-topic-identity.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (`State Database`, `Topic`, `Session`, `Turn`)

## Target Layout & Architectural Constraints
- **Target Files / Directory**:
  - `migrations/003_composite_topic_pk.sql` (transactional DDL migration)
  - `src/db.py` (`save_topic`, `get_topic`, `delete_topic`, `update_last_synced_step`, `update_conversation_id`, `update_topic_model`, `update_topic_name`)
  - `src/turn_runner.py` (persistence alignment for `thread_id = 0`)
  - `tests/test_db.py` (composite PK migration and multi-user isolation tests)
  - `tests/test_turn_runner.py` (persistence tests for flat DM sessions)
- **Prohibitions (What NOT to do)**:
  - DO NOT execute non-atomic DDL; wrap `003_composite_topic_pk.sql` in `BEGIN TRANSACTION;` and `COMMIT;`.
  - DO NOT treat `sess.thread_id` as falsy in Python (`bool(0) == False`); use `if sess.thread_id is not None:`.
  - DO NOT run single-key `UPDATE topics WHERE thread_id = ?` queries that accidentally mutate multiple users' flat sessions on `thread_id = 0`.
  - DO NOT drop existing topics records during table migration; transfer all columns using `COALESCE` defaults.

## Execution Context & Model Recommendation
- **Capability Tier**: `Tier 2: Deep Reasoning` (`pro` class)
- **Recommended Model**: `Gemini 3.8 Pro` (active runtime equivalent)
- **Model Rationale & Fallback**: Transactional SQLite schema migration, multi-tenant relational isolation, and asynchronous turn persistence synchronization across zero-falsy edge cases.

## What to build
Upgrade State Database relational identity to composite coordinates `(chat_id, thread_id)` and guarantee reliable session persistence for flat DM runners:
1. Create `migrations/003_composite_topic_pk.sql`:
   - Wrapped in a transaction block (`BEGIN TRANSACTION; ... COMMIT;`).
   - Create `topics_new` with `PRIMARY KEY (chat_id, thread_id)`.
   - Copy existing records from `topics` to `topics_new`, preserving `chat_id`, `thread_id`, `topic_name`, `workspace_path`, `conversation_id`, `model`, `last_synced_step_index`, `created_at`, `updated_at`.
   - Drop old `topics` table and rename `topics_new` to `topics`.
   - Recreate index `idx_topics_chat_id ON topics(chat_id)`.
2. In `src/db.py`:
   - Update `save_topic` to use `ON CONFLICT(chat_id, thread_id) DO UPDATE SET ...`.
   - Update `get_topic`, `delete_topic`, `update_last_synced_step`, `update_conversation_id`, `update_topic_model`, and `update_topic_name` to accept both `chat_id: int` and `thread_id: int`, targeting `WHERE chat_id = ? AND thread_id = ?`.
3. In `src/turn_runner.py`:
   - Replace all instances of `if sess.thread_id:` with `if sess.thread_id is not None:`.
   - Pass `sess.chat_id` into all `db.update_*` calls alongside `sess.thread_id`.
4. Tests:
   - In `tests/test_db.py`: Add unit tests for `003_composite_topic_pk.sql` migration idempotency, and assert that User 1 (`chat_id=101, thread_id=0`) and User 2 (`chat_id=202, thread_id=0`) maintain isolated topics without collisions.
   - In `tests/test_turn_runner.py`: Assert that when `thread_id = 0`, `conversation_id` and `last_synced_step_index` are successfully written to SQLite.

**Blocked by:** None (can start immediately — Frontier)

**Status:** done

## Acceptance Criteria
- [x] Migration `003_composite_topic_pk.sql` executes atomically and idempotently inside a transaction block.
- [x] Existing `state.db` data is preserved with zero loss during migration.
- [x] `topics` table enforces composite `PRIMARY KEY (chat_id, thread_id)`.
- [x] `src/db.py` mutation routines require `(chat_id, thread_id)` and update records with strict multi-user isolation.
- [x] Multiple users can have independent `thread_id = 0` topics simultaneously without overwriting each other.
- [x] `src/turn_runner.py` persists `conversation_id` and step index when `thread_id = 0` without falsiness drop.
- [x] All unit tests in `tests/test_db.py` and `tests/test_turn_runner.py` pass cleanly.
- [x] `.venv/bin/pytest` and `.venv/bin/ruff check .` pass with zero regressions.
