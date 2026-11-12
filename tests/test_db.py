from pathlib import Path
import pytest
from src import config, db

@pytest.mark.asyncio
async def test_init_db_and_migrations(tmp_db_path):
    # Running init_db creates tables and applies migrations
    await db.init_db(db_path=tmp_db_path)

    # Verify migration table exists
    async with db.get_db_connection(tmp_db_path) as conn:
        async with conn.execute("SELECT MAX(version) as v FROM schema_migrations") as cursor:
            row = await cursor.fetchone()
            assert row is not None
            assert row["v"] >= 1

@pytest.mark.asyncio
async def test_topic_crud_lifecycle(tmp_db_path):
    await db.init_db(db_path=tmp_db_path)

    # 1. Save topic
    await db.save_topic(
        thread_id=101,
        chat_id=5555,
        topic_name="Feature-Auth",
        workspace_path="/srv/workspaces/auth",
        conversation_id="conv-12345",
        model="flash",
        db_path=tmp_db_path
    )

    # 2. Get topic
    topic = await db.get_topic(chat_id=5555, thread_id=101, db_path=tmp_db_path)
    assert topic is not None
    assert topic["thread_id"] == 101
    assert topic["topic_name"] == "Feature-Auth"
    assert topic["model"] == "flash"
    assert topic["conversation_id"] == "conv-12345"

    # 3. Update model
    await db.update_topic_model(chat_id=5555, thread_id=101, model="pro", db_path=tmp_db_path)
    updated = await db.get_topic(chat_id=5555, thread_id=101, db_path=tmp_db_path)
    assert updated["model"] == "pro"

    # 4. Get by conversation ID
    by_conv = await db.get_topic_by_conversation_id("conv-12345", db_path=tmp_db_path)
    assert by_conv is not None
    assert by_conv["thread_id"] == 101

    # 5. List topics
    all_topics = await db.list_topics(chat_id=5555, db_path=tmp_db_path)
    assert len(all_topics) == 1

    # 6. Delete topic
    await db.delete_topic(chat_id=5555, thread_id=101, db_path=tmp_db_path)
    deleted = await db.get_topic(chat_id=5555, thread_id=101, db_path=tmp_db_path)
    assert deleted is None


@pytest.mark.asyncio
async def test_save_topic_default_workspace(tmp_db_path):
    await db.init_db(db_path=tmp_db_path)
    from src import config

    # 1. Without workspace_path argument
    await db.save_topic(
        thread_id=201,
        chat_id=123,
        topic_name="Topic-Default",
        db_path=tmp_db_path
    )
    topic1 = await db.get_topic(chat_id=123, thread_id=201, db_path=tmp_db_path)
    assert topic1 is not None
    assert topic1["workspace_path"] == str(config.PROJECT_DIR)

    # 2. With workspace_path=None
    await db.save_topic(
        thread_id=202,
        chat_id=123,
        topic_name="Topic-None",
        workspace_path=None,
        db_path=tmp_db_path
    )
    topic2 = await db.get_topic(chat_id=123, thread_id=202, db_path=tmp_db_path)
    assert topic2["workspace_path"] == str(config.PROJECT_DIR)

    # 3. With whitespace workspace_path
    await db.save_topic(
        thread_id=203,
        chat_id=123,
        topic_name="Topic-Empty",
        workspace_path="   ",
        db_path=tmp_db_path
    )
    topic3 = await db.get_topic(chat_id=123, thread_id=203, db_path=tmp_db_path)
    assert topic3["workspace_path"] == str(config.PROJECT_DIR)

    # 4. With explicit workspace_path
    await db.save_topic(
        thread_id=204,
        chat_id=123,
        topic_name="Topic-Explicit",
        workspace_path="/explicit/path",
        db_path=tmp_db_path
    )
    topic4 = await db.get_topic(chat_id=123, thread_id=204, db_path=tmp_db_path)
    assert topic4["workspace_path"] == "/explicit/path"

    # 5. With Path("") and Path(".")
    from pathlib import Path
    await db.save_topic(
        thread_id=205,
        chat_id=123,
        topic_name="Topic-PathEmpty",
        workspace_path=Path(""),
        db_path=tmp_db_path
    )
    topic5 = await db.get_topic(chat_id=123, thread_id=205, db_path=tmp_db_path)
    assert topic5["workspace_path"] == str(config.PROJECT_DIR)

    # 6. With trailing slash in explicit path
    await db.save_topic(
        thread_id=206,
        chat_id=123,
        topic_name="Topic-TrailingSlash",
        workspace_path="/explicit/path/",
        db_path=tmp_db_path
    )
    topic6 = await db.get_topic(chat_id=123, thread_id=206, db_path=tmp_db_path)
    assert topic6["workspace_path"] == "/explicit/path"


@pytest.mark.asyncio
async def test_sync_all_topics_workspace(tmp_db_path, monkeypatch):
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", True)
    await db.init_db(db_path=tmp_db_path)
    target_ws = "/srv/agy-workspaces/tele-space"

    # Topic 1: Different workspace -> resets conversation_id and last_synced_step_index
    await db.save_topic(
        thread_id=301,
        chat_id=999,
        topic_name="Topic-Old-WS",
        workspace_path="/srv/agy-workspaces/old-repo",
        conversation_id="conv-old-301",
        last_synced_step_index=8,
        db_path=tmp_db_path
    )

    # Topic 2: Already on target workspace -> PRESERVES conversation_id and last_synced_step_index
    await db.save_topic(
        thread_id=302,
        chat_id=999,
        topic_name="Topic-Current-WS",
        workspace_path=target_ws,
        conversation_id="conv-current-302",
        last_synced_step_index=15,
        db_path=tmp_db_path
    )

    # Topic 3: Empty workspace_path in DB -> resets conversation_id and last_synced_step_index
    async with db.get_db_connection(tmp_db_path) as conn:
        await conn.execute("""
            INSERT INTO topics (thread_id, chat_id, topic_name, workspace_path, conversation_id, last_synced_step_index)
            VALUES (303, 999, 'Topic-Empty-WS', '', 'conv-empty-303', 4)
        """)
        await conn.commit()

    # Capture Topic 2 state before sync
    t2_before = await db.get_topic(chat_id=999, thread_id=302, db_path=tmp_db_path)

    # Perform synchronization
    await db.sync_all_topics_workspace(target_ws, db_path=tmp_db_path)

    # Verify Topic 1: workspace updated, conversation_id reset, step reset
    t1 = await db.get_topic(chat_id=999, thread_id=301, db_path=tmp_db_path)
    assert t1["workspace_path"] == target_ws
    assert t1["conversation_id"] is None
    assert t1["last_synced_step_index"] == 0

    # Verify Topic 2: workspace intact, conversation_id and step PRESERVED, updated_at PRESERVED
    t2 = await db.get_topic(chat_id=999, thread_id=302, db_path=tmp_db_path)
    assert t2["workspace_path"] == target_ws
    assert t2["conversation_id"] == "conv-current-302"
    assert t2["last_synced_step_index"] == 15
    assert t2["updated_at"] == t2_before["updated_at"]

    # Verify Topic 3: workspace updated, conversation_id reset, step reset
    t3 = await db.get_topic(chat_id=999, thread_id=303, db_path=tmp_db_path)
    assert t3["workspace_path"] == target_ws
    assert t3["conversation_id"] is None
    assert t3["last_synced_step_index"] == 0


@pytest.mark.asyncio
async def test_sync_all_topics_workspace_trailing_slashes(tmp_db_path):
    await db.init_db(db_path=tmp_db_path)

    # 1. DB has trailing slash, sync called without trailing slash
    await db.save_topic(
        thread_id=310,
        chat_id=777,
        topic_name="Topic-SlashInDB",
        workspace_path="/srv/agy-workspaces/tele-space/",
        conversation_id="conv-slash-310",
        last_synced_step_index=7,
        db_path=tmp_db_path
    )
    await db.sync_all_topics_workspace("/srv/agy-workspaces/tele-space", db_path=tmp_db_path)
    t = await db.get_topic(chat_id=777, thread_id=310, db_path=tmp_db_path)
    assert t["workspace_path"] == "/srv/agy-workspaces/tele-space"
    assert t["conversation_id"] == "conv-slash-310"
    assert t["last_synced_step_index"] == 7

    # 2. DB has no trailing slash, sync called WITH trailing slash
    await db.sync_all_topics_workspace("/srv/agy-workspaces/tele-space/", db_path=tmp_db_path)
    t_after = await db.get_topic(chat_id=777, thread_id=310, db_path=tmp_db_path)
    assert t_after["workspace_path"] == "/srv/agy-workspaces/tele-space"
    assert t_after["conversation_id"] == "conv-slash-310"
    assert t_after["last_synced_step_index"] == 7


@pytest.mark.asyncio
async def test_sync_all_topics_workspace_default_fallback(tmp_db_path, monkeypatch):
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", True)
    await db.init_db(db_path=tmp_db_path)

    await db.save_topic(
        thread_id=320,
        chat_id=888,
        topic_name="Topic-SyncDefault",
        workspace_path="/old/path",
        conversation_id="conv-320",
        last_synced_step_index=2,
        db_path=tmp_db_path
    )

    # Sync with None -> defaults to config.PROJECT_DIR
    await db.sync_all_topics_workspace(None, db_path=tmp_db_path)
    t = await db.get_topic(chat_id=888, thread_id=320, db_path=tmp_db_path)
    assert t["workspace_path"] == str(config.PROJECT_DIR)
    assert t["conversation_id"] is None
    assert t["last_synced_step_index"] == 0

    # Save again with explicit path, then sync with empty string -> defaults to config.PROJECT_DIR
    await db.update_workspace_path(chat_id=888, thread_id=320, workspace_path="/another/path", db_path=tmp_db_path)
    await db.sync_all_topics_workspace("", db_path=tmp_db_path)
    t2 = await db.get_topic(chat_id=888, thread_id=320, db_path=tmp_db_path)
    assert t2["workspace_path"] == str(config.PROJECT_DIR)


@pytest.mark.asyncio
async def test_sync_all_topics_workspace_empty_db(tmp_db_path):
    await db.init_db(db_path=tmp_db_path)
    # Calling on empty table should not raise any errors
    await db.sync_all_topics_workspace("/srv/agy-workspaces/tele-space", db_path=tmp_db_path)
    topics = await db.list_topics(chat_id=123, db_path=tmp_db_path)
    assert len(topics) == 0


@pytest.mark.asyncio
async def test_sync_all_topics_workspace_with_path_object(tmp_db_path, monkeypatch):
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", True)
    await db.init_db(db_path=tmp_db_path)
    target_path = Path("/srv/agy-workspaces/tele-space")

    await db.save_topic(
        thread_id=401,
        chat_id=888,
        topic_name="Topic-PathObj",
        workspace_path="/old/path",
        conversation_id="conv-401",
        last_synced_step_index=3,
        db_path=tmp_db_path
    )

    await db.sync_all_topics_workspace(target_path, db_path=tmp_db_path)

    t = await db.get_topic(chat_id=888, thread_id=401, db_path=tmp_db_path)
    assert t["workspace_path"] == str(target_path)
    assert t["conversation_id"] is None
    assert t["last_synced_step_index"] == 0


@pytest.mark.asyncio
async def test_sync_all_topics_workspace_with_nullable_null(tmp_path):
    # Test on a db table where workspace_path is NULL to explicitly verify NULL handling
    db_file = tmp_path / "test_nullable.db"
    async with db.get_db_connection(db_file) as conn:
        await conn.execute("""
            CREATE TABLE topics (
                thread_id INTEGER PRIMARY KEY,
                chat_id INTEGER,
                topic_name TEXT,
                workspace_path TEXT,
                conversation_id TEXT,
                last_synced_step_index INTEGER,
                updated_at TIMESTAMP
            )
        """)
        await conn.execute("""
            INSERT INTO topics (thread_id, chat_id, topic_name, workspace_path, conversation_id, last_synced_step_index)
            VALUES (501, 777, 'Topic-Null', NULL, 'conv-null-501', 9)
        """)
        await conn.commit()

    await db.sync_all_topics_workspace("/srv/agy-workspaces/tele-space", db_path=db_file)

    async with db.get_db_connection(db_file) as conn:
        async with conn.execute("SELECT * FROM topics WHERE thread_id = 501") as cursor:
            row = await cursor.fetchone()
            assert row["workspace_path"] == "/srv/agy-workspaces/tele-space"
            assert row["conversation_id"] is None
            assert row["last_synced_step_index"] == 0


@pytest.mark.asyncio
async def test_migration_003_composite_primary_key_and_preservation(tmp_db_path):
    # 1. Setup DB with migrations 1 & 2 applied manually to simulate legacy schema
    async with db.get_db_connection(tmp_db_path) as conn:
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
        )
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS topics (
                thread_id INTEGER PRIMARY KEY,
                chat_id INTEGER NOT NULL,
                topic_name TEXT,
                workspace_path TEXT,
                conversation_id TEXT,
                model TEXT,
                created_at TIMESTAMP,
                updated_at TIMESTAMP,
                last_synced_step_index INTEGER
            )
        """)
        await conn.execute("INSERT INTO schema_migrations (version) VALUES (1), (2)")
        # Insert legacy topics with old single PK (thread_id)
        await conn.execute("""
            INSERT INTO topics (thread_id, chat_id, topic_name, workspace_path, conversation_id, model, last_synced_step_index)
            VALUES (10, 1001, 'Legacy Topic 1', '/srv/ws1', 'conv-legacy-1', 'flash', 3)
        """)
        await conn.execute("""
            INSERT INTO topics (thread_id, chat_id, topic_name, workspace_path, conversation_id, model, last_synced_step_index)
            VALUES (20, 1002, 'Legacy Topic 2', '/srv/ws2', 'conv-legacy-2', 'pro', 8)
        """)
        # Insert legacy topic with NULL values in nullable columns to verify COALESCE defaults
        await conn.execute("""
            INSERT INTO topics (thread_id, chat_id, topic_name, workspace_path, conversation_id, model, last_synced_step_index)
            VALUES (30, 1003, NULL, NULL, 'conv-legacy-3', NULL, NULL)
        """)
        await conn.commit()

    # 2. Run apply_migrations to execute 003_composite_topic_pk.sql
    await db.apply_migrations(db_path=tmp_db_path)

    # 3. Verify schema: PRIMARY KEY is now composite (chat_id, thread_id)
    async with db.get_db_connection(tmp_db_path) as conn:
        async with conn.execute("PRAGMA table_info(topics)") as cursor:
            cols = await cursor.fetchall()
            pk_cols = {r["name"]: r["pk"] for r in cols if r["pk"] > 0}
            assert "chat_id" in pk_cols and pk_cols["chat_id"] > 0
            assert "thread_id" in pk_cols and pk_cols["thread_id"] > 0
            assert len(pk_cols) == 2

    # 4. Verify data preservation
    t1 = await db.get_topic(chat_id=1001, thread_id=10, db_path=tmp_db_path)
    assert t1 is not None
    assert t1["topic_name"] == "Legacy Topic 1"
    assert t1["workspace_path"] == "/srv/ws1"
    assert t1["conversation_id"] == "conv-legacy-1"
    assert t1["model"] == "flash"
    assert t1["last_synced_step_index"] == 3

    t2 = await db.get_topic(chat_id=1002, thread_id=20, db_path=tmp_db_path)
    assert t2 is not None
    assert t2["topic_name"] == "Legacy Topic 2"
    assert t2["model"] == "pro"
    assert t2["last_synced_step_index"] == 8

    # Verify NULL columns received proper COALESCE defaults
    t3 = await db.get_topic(chat_id=1003, thread_id=30, db_path=tmp_db_path)
    assert t3 is not None
    assert t3["topic_name"] == "General"
    assert t3["workspace_path"] == ""
    assert t3["conversation_id"] == "conv-legacy-3"
    assert t3["model"] == "flash"
    assert t3["last_synced_step_index"] == 0

    # 5. Verify migration idempotency: re-running apply_migrations is a safe no-op
    await db.apply_migrations(db_path=tmp_db_path)

    # 6. Verify raw DDL script idempotency: re-executing 003_composite_topic_pk.sql directly preserves records
    migration_sql = (config.BASE_DIR / "migrations" / "003_composite_topic_pk.sql").read_text(encoding="utf-8")
    async with db.get_db_connection(tmp_db_path) as conn:
        await conn.executescript(migration_sql)

    t1_after = await db.get_topic(chat_id=1001, thread_id=10, db_path=tmp_db_path)
    assert t1_after is not None
    assert t1_after["topic_name"] == "Legacy Topic 1"
    assert t1_after["conversation_id"] == "conv-legacy-1"


@pytest.mark.asyncio
async def test_multi_user_flat_dm_thread_zero_isolation(tmp_db_path):
    await db.init_db(db_path=tmp_db_path)

    # User 1 and User 2 both create flat DM sessions (thread_id = 0)
    await db.save_topic(
        chat_id=101,
        thread_id=0,
        topic_name="User 1 DM",
        workspace_path="/ws/user1",
        conversation_id="conv-u1",
        model="flash",
        last_synced_step_index=0,
        db_path=tmp_db_path,
    )
    await db.save_topic(
        chat_id=202,
        thread_id=0,
        topic_name="User 2 DM",
        workspace_path="/ws/user2",
        conversation_id="conv-u2",
        model="pro",
        last_synced_step_index=0,
        db_path=tmp_db_path,
    )

    # Verify both exist independently
    u1 = await db.get_topic(chat_id=101, thread_id=0, db_path=tmp_db_path)
    u2 = await db.get_topic(chat_id=202, thread_id=0, db_path=tmp_db_path)
    assert u1 is not None and u2 is not None
    assert u1["chat_id"] == 101 and u1["thread_id"] == 0
    assert u2["chat_id"] == 202 and u2["thread_id"] == 0
    assert u1["conversation_id"] == "conv-u1"
    assert u2["conversation_id"] == "conv-u2"

    # Mutate User 1 fields and verify User 2 remains completely untouched
    await db.update_conversation_id(chat_id=101, thread_id=0, conversation_id="conv-u1-updated", db_path=tmp_db_path)
    await db.update_last_synced_step(chat_id=101, thread_id=0, step_index=12, db_path=tmp_db_path)
    await db.update_topic_model(chat_id=101, thread_id=0, model="opus", db_path=tmp_db_path)
    await db.update_topic_name(chat_id=101, thread_id=0, topic_name="User 1 Renamed", db_path=tmp_db_path)
    await db.update_workspace_path(chat_id=101, thread_id=0, workspace_path="/ws/user1-new", db_path=tmp_db_path)

    u1_after = await db.get_topic(chat_id=101, thread_id=0, db_path=tmp_db_path)
    u2_after = await db.get_topic(chat_id=202, thread_id=0, db_path=tmp_db_path)

    assert u1_after["conversation_id"] == "conv-u1-updated"
    assert u1_after["last_synced_step_index"] == 12
    assert u1_after["model"] == "opus"
    assert u1_after["topic_name"] == "User 1 Renamed"
    assert u1_after["workspace_path"] == "/ws/user1-new"

    # User 2 must NOT have been changed
    assert u2_after["conversation_id"] == "conv-u2"
    assert u2_after["last_synced_step_index"] == 0
    assert u2_after["model"] == "pro"
    assert u2_after["topic_name"] == "User 2 DM"
    assert u2_after["workspace_path"] == "/ws/user2"

    # Delete User 1 flat DM, User 2 must persist
    await db.delete_topic(chat_id=101, thread_id=0, db_path=tmp_db_path)
    assert await db.get_topic(chat_id=101, thread_id=0, db_path=tmp_db_path) is None
    assert await db.get_topic(chat_id=202, thread_id=0, db_path=tmp_db_path) is not None


@pytest.mark.asyncio
async def test_edge_eff_fallback_default_effort(tmp_db_path):
    """[EDGE-EFF-FALLBACK-DEFAULT] Unmigrated or Null Effort Column Defaults Safely to Medium."""
    await db.init_db(db_path=tmp_db_path)

    async with db.get_db_connection(tmp_db_path) as conn:
        await conn.execute("""
            INSERT INTO topics (chat_id, thread_id, topic_name, workspace_path, conversation_id, model, last_synced_step_index)
            VALUES (1234, 1, 'Legacy Topic', '/ws/legacy', 'conv-legacy', 'flash', 0)
        """)
        await conn.commit()

    topic = await db.get_topic(chat_id=1234, thread_id=1, db_path=tmp_db_path)
    assert topic is not None
    assert topic["effort"] == "medium"

    topics_list = await db.list_topics(chat_id=1234, db_path=tmp_db_path)
    assert len(topics_list) == 1
    assert topics_list[0]["effort"] == "medium"

    by_conv = await db.get_topic_by_conversation_id("conv-legacy", db_path=tmp_db_path)
    assert by_conv is not None
    assert by_conv["effort"] == "medium"


@pytest.mark.asyncio
async def test_edge_eff_fallback_whitespace_and_invalid_values(tmp_db_path):
    """[EDGE-EFF-FALLBACK-DEFAULT] Whitespace, empty, and invalid effort strings coalesce safely to medium."""
    await db.init_db(db_path=tmp_db_path)

    async with db.get_db_connection(tmp_db_path) as conn:
        await conn.execute("""
            INSERT INTO topics (chat_id, thread_id, topic_name, workspace_path, conversation_id, effort)
            VALUES (100, 1, 'Whitespace Effort', '/ws', 'conv-ws', '   ')
        """)
        await conn.execute("""
            INSERT INTO topics (chat_id, thread_id, topic_name, workspace_path, conversation_id, effort)
            VALUES (100, 2, 'Invalid Effort', '/ws', 'conv-inv', 'ultra')
        """)
        await conn.execute("""
            INSERT INTO topics (chat_id, thread_id, topic_name, workspace_path, conversation_id, effort)
            VALUES (100, 3, 'Empty Effort', '/ws', 'conv-empty', '')
        """)
        await conn.commit()

    for thread_id, conv_id in [(1, 'conv-ws'), (2, 'conv-inv'), (3, 'conv-empty')]:
        topic = await db.get_topic(chat_id=100, thread_id=thread_id, db_path=tmp_db_path)
        assert topic is not None
        assert topic["effort"] == "medium"

        by_conv = await db.get_topic_by_conversation_id(conv_id, db_path=tmp_db_path)
        assert by_conv is not None
        assert by_conv["effort"] == "medium"

    topics_list = await db.list_topics(chat_id=100, db_path=tmp_db_path)
    assert len(topics_list) == 3
    for t in topics_list:
        assert t["effort"] == "medium"


@pytest.mark.asyncio
async def test_eff_02_save_and_update_topic_effort(tmp_db_path):
    """[EFF-02] Persisting effort updates State Database and returns persisted level."""
    await db.init_db(db_path=tmp_db_path)

    await db.save_topic(
        chat_id=9876,
        thread_id=42,
        topic_name="Reasoning Topic",
        effort="high",
        db_path=tmp_db_path,
    )
    topic = await db.get_topic(chat_id=9876, thread_id=42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["effort"] == "high"

    await db.update_topic_effort(chat_id=9876, thread_id=42, effort="low", db_path=tmp_db_path)
    updated = await db.get_topic(chat_id=9876, thread_id=42, db_path=tmp_db_path)
    assert updated is not None
    assert updated["effort"] == "low"

    await db.save_topic(
        chat_id=9876,
        thread_id=42,
        topic_name="Renamed Reasoning Topic",
        db_path=tmp_db_path,
    )
    preserved = await db.get_topic(chat_id=9876, thread_id=42, db_path=tmp_db_path)
    assert preserved is not None
    assert preserved["topic_name"] == "Renamed Reasoning Topic"
    assert preserved["effort"] == "low"


@pytest.mark.asyncio
async def test_eff_02_normalization_and_case_insensitivity(tmp_db_path):
    """[EFF-02] Normalizes whitespace and uppercase input when saving or updating effort."""
    await db.init_db(db_path=tmp_db_path)

    await db.save_topic(
        chat_id=555,
        thread_id=1,
        topic_name="Uppercase Topic",
        effort="  HIGH  ",
        db_path=tmp_db_path,
    )
    topic = await db.get_topic(chat_id=555, thread_id=1, db_path=tmp_db_path)
    assert topic is not None
    assert topic["effort"] == "high"

    await db.update_topic_effort(chat_id=555, thread_id=1, effort="  LOW  ", db_path=tmp_db_path)
    updated = await db.get_topic(chat_id=555, thread_id=1, db_path=tmp_db_path)
    assert updated is not None
    assert updated["effort"] == "low"


@pytest.mark.asyncio
async def test_dynamic_migration_inspection_adds_effort_column(tmp_db_path):
    """Verifies apply_migrations inspects schema and dynamically adds effort column if missing."""
    async with db.get_db_connection(tmp_db_path) as conn:
        await conn.execute("""
            CREATE TABLE topics (
                chat_id INTEGER NOT NULL,
                thread_id INTEGER NOT NULL,
                topic_name TEXT NOT NULL,
                workspace_path TEXT NOT NULL,
                conversation_id TEXT,
                model TEXT DEFAULT 'flash',
                last_synced_step_index INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (chat_id, thread_id)
            )
        """)
        await conn.execute("""
            CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)
        """)
        await conn.execute("INSERT INTO schema_migrations (version) VALUES (999)")
        await conn.commit()

    await db.apply_migrations(db_path=tmp_db_path)

    async with db.get_db_connection(tmp_db_path) as conn:
        async with conn.execute("PRAGMA table_info(topics)") as cursor:
            columns = [r["name"] for r in await cursor.fetchall()]
    assert "effort" in columns


@pytest.mark.asyncio
async def test_apply_migrations_idempotency_when_effort_column_preexists(tmp_db_path):
    """Verifies apply_migrations handles existing effort column idempotently without duplicate column errors."""
    async with db.get_db_connection(tmp_db_path) as conn:
        await conn.execute("""
            CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)
        """)
        await conn.execute("INSERT INTO schema_migrations (version) VALUES (3)")
        await conn.execute("""
            CREATE TABLE topics (
                chat_id INTEGER NOT NULL,
                thread_id INTEGER NOT NULL,
                topic_name TEXT NOT NULL,
                workspace_path TEXT NOT NULL,
                conversation_id TEXT,
                model TEXT DEFAULT 'flash',
                last_synced_step_index INTEGER DEFAULT 0,
                effort TEXT DEFAULT 'medium',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (chat_id, thread_id)
            )
        """)
        await conn.commit()

    # Migration 004 attempts ALTER TABLE topics ADD COLUMN effort ...
    # This must not fail with duplicate column name: effort
    await db.apply_migrations(db_path=tmp_db_path)

    async with db.get_db_connection(tmp_db_path) as conn:
        async with conn.execute("SELECT MAX(version) as v FROM schema_migrations") as cursor:
            row = await cursor.fetchone()
            assert row is not None
            assert row["v"] >= 4


@pytest.mark.asyncio
async def test_scenario_boot_02_sync_all_topics_workspace_backfills_unbound_topics(tmp_db_path, monkeypatch):
    """Scenario [BOOT-02]: Boot-time synchronization backfills unbound or NULL topics to PROJECT_DIR without overwriting bound topics.

    GIVEN a State Database containing:
      - bound Topic (chat_id=-1001, thread_id=10) with workspace_path="/srv/ws/backend" and conversation_id="conv-10"
      - legacy/unbound Topic (chat_id=-1001, thread_id=11) with workspace_path=""
      - legacy/unbound Topic (chat_id=-1001, thread_id=12) with workspace_path=NULL and conversation_id="stale-12"
      - legacy/unbound Topic (chat_id=-1001, thread_id=13) with workspace_path="   "
    AND config.LOCK_SINGLE_PROJECT is False
    WHEN db.sync_all_topics_workspace(str(config.PROJECT_DIR)) executes at boot
    THEN Topic 10 MUST retain its workspace_path, conversation_id="conv-10", and last_synced_step_index unmodified
    AND Topics 11, 12, and 13 MUST be backfilled to workspace_path=str(config.PROJECT_DIR) with conversation_id=None and last_synced_step_index=0.
    """
    async with db.get_db_connection(tmp_db_path) as conn:
        await conn.execute("""
            CREATE TABLE topics (
                chat_id INTEGER NOT NULL,
                thread_id INTEGER NOT NULL,
                topic_name TEXT NOT NULL,
                workspace_path TEXT,
                conversation_id TEXT,
                model TEXT DEFAULT 'flash',
                last_synced_step_index INTEGER DEFAULT 0,
                effort TEXT DEFAULT 'medium',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (chat_id, thread_id)
            )
        """)
        await conn.execute("""
            INSERT INTO topics (chat_id, thread_id, topic_name, workspace_path, conversation_id, last_synced_step_index)
            VALUES (-1001, 10, 'Backend Topic', '/srv/ws/backend', 'conv-10', 4),
                   (-1001, 11, 'Topic-Empty', '', 'stale-11', 2),
                   (-1001, 12, 'Topic-Null', NULL, 'stale-12', 3),
                   (-1001, 13, 'Topic-Whitespace', '   ', 'stale-13', 5)
        """)
        await conn.commit()

    project_dir = "/srv/anchors/default"
    monkeypatch.setattr(config, "PROJECT_DIR", Path(project_dir))
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)

    t10_before = await db.get_topic(chat_id=-1001, thread_id=10, db_path=tmp_db_path)
    assert t10_before is not None

    await db.sync_all_topics_workspace(str(config.PROJECT_DIR), db_path=tmp_db_path)

    t10 = await db.get_topic(chat_id=-1001, thread_id=10, db_path=tmp_db_path)
    assert t10 is not None
    assert t10["workspace_path"] == "/srv/ws/backend"
    assert t10["conversation_id"] == "conv-10"
    assert t10["last_synced_step_index"] == 4
    assert t10["updated_at"] == t10_before["updated_at"]

    for thread_id in (11, 12, 13):
        t = await db.get_topic(chat_id=-1001, thread_id=thread_id, db_path=tmp_db_path)
        assert t is not None
        assert t["workspace_path"] == project_dir
        assert t["conversation_id"] is None
        assert t["last_synced_step_index"] == 0


setattr(
    test_scenario_boot_02_sync_all_topics_workspace_backfills_unbound_topics,
    "BOOT-02",
    True,
)


@pytest.mark.asyncio
async def test_scenario_edge_boot_01_trailing_slash_normalization_and_idempotency(tmp_db_path, monkeypatch):
    """Scenario [EDGE-BOOT-01]: Trailing-slash normalization and repeated boot syncs remain idempotent.

    GIVEN a Topic bound to "/srv/ws/marketing/" (with trailing slash) and config.LOCK_SINGLE_PROJECT set to True
          with PROJECT_DIR="/srv/ws/marketing",
      OR a Topic bound to "/srv/ws/other" with config.LOCK_SINGLE_PROJECT set to False
    WHEN db.sync_all_topics_workspace(config.PROJECT_DIR) runs twice in succession
    THEN trailing slashes MUST normalize identically without resetting conversation_id, last_synced_step_index,
         or mutating updated_at unnecessarily.
    """
    await db.init_db(db_path=tmp_db_path)

    # 1. LOCK_SINGLE_PROJECT = True: topic with trailing slash matching PROJECT_DIR
    async with db.get_db_connection(tmp_db_path) as conn:
        await conn.execute("""
            INSERT INTO topics (chat_id, thread_id, topic_name, workspace_path, conversation_id, last_synced_step_index)
            VALUES (-1001, 101, 'Marketing Slash', '/srv/ws/marketing/', 'conv-mkt', 5)
        """)
        await conn.commit()

    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", True)
    monkeypatch.setattr(config, "PROJECT_DIR", Path("/srv/ws/marketing"))

    # First sync
    await db.sync_all_topics_workspace(config.PROJECT_DIR, db_path=tmp_db_path)
    t101_run1 = await db.get_topic(chat_id=-1001, thread_id=101, db_path=tmp_db_path)
    assert t101_run1 is not None
    assert t101_run1["workspace_path"] == "/srv/ws/marketing"
    assert t101_run1["conversation_id"] == "conv-mkt"
    assert t101_run1["last_synced_step_index"] == 5
    run1_updated_at = t101_run1["updated_at"]

    # Second sync (idempotency check)
    await db.sync_all_topics_workspace(config.PROJECT_DIR, db_path=tmp_db_path)
    t101_run2 = await db.get_topic(chat_id=-1001, thread_id=101, db_path=tmp_db_path)
    assert t101_run2 is not None
    assert t101_run2["workspace_path"] == "/srv/ws/marketing"
    assert t101_run2["conversation_id"] == "conv-mkt"
    assert t101_run2["last_synced_step_index"] == 5
    assert t101_run2["updated_at"] == run1_updated_at

    # 2. LOCK_SINGLE_PROJECT = False: topic bound to "/srv/ws/other" and topic with trailing slash "/srv/ws/other-slash/"
    async with db.get_db_connection(tmp_db_path) as conn:
        await conn.execute("""
            INSERT INTO topics (chat_id, thread_id, topic_name, workspace_path, conversation_id, last_synced_step_index)
            VALUES (-1001, 201, 'Other Topic', '/srv/ws/other', 'conv-other', 7),
                   (-1001, 202, 'Other Slash', '/srv/ws/other-slash/', 'conv-other-slash', 9)
        """)
        await conn.commit()

    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    monkeypatch.setattr(config, "PROJECT_DIR", Path("/srv/ws/default"))

    t201_before = await db.get_topic(chat_id=-1001, thread_id=201, db_path=tmp_db_path)
    assert t201_before is not None

    # First sync
    await db.sync_all_topics_workspace(config.PROJECT_DIR, db_path=tmp_db_path)

    t201_run1 = await db.get_topic(chat_id=-1001, thread_id=201, db_path=tmp_db_path)
    assert t201_run1 is not None
    assert t201_run1["workspace_path"] == "/srv/ws/other"
    assert t201_run1["conversation_id"] == "conv-other"
    assert t201_run1["last_synced_step_index"] == 7
    assert t201_run1["updated_at"] == t201_before["updated_at"]

    t202_run1 = await db.get_topic(chat_id=-1001, thread_id=202, db_path=tmp_db_path)
    assert t202_run1 is not None
    assert t202_run1["workspace_path"] == "/srv/ws/other-slash"
    assert t202_run1["conversation_id"] == "conv-other-slash"
    assert t202_run1["last_synced_step_index"] == 9
    t202_updated_at_run1 = t202_run1["updated_at"]

    # Second sync
    await db.sync_all_topics_workspace(config.PROJECT_DIR, db_path=tmp_db_path)

    t201_run2 = await db.get_topic(chat_id=-1001, thread_id=201, db_path=tmp_db_path)
    assert t201_run2 is not None
    assert t201_run2["updated_at"] == t201_before["updated_at"]

    t202_run2 = await db.get_topic(chat_id=-1001, thread_id=202, db_path=tmp_db_path)
    assert t202_run2 is not None
    assert t202_run2["workspace_path"] == "/srv/ws/other-slash"
    assert t202_run2["conversation_id"] == "conv-other-slash"
    assert t202_run2["last_synced_step_index"] == 9
    assert t202_run2["updated_at"] == t202_updated_at_run1


setattr(
    test_scenario_edge_boot_01_trailing_slash_normalization_and_idempotency,
    "EDGE-BOOT-01",
    True,
)


@pytest.mark.asyncio
async def test_scenario_bind_02_bind_topic_workspace_db_contract(tmp_db_path, monkeypatch):
    """[BIND-02] bind_topic_workspace updates workspace_path and atomically resets conversation_id and last_synced_step_index."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "DEFAULT_MODEL", "gemini-3.8-flash")
    monkeypatch.setattr(config, "DEFAULT_EFFORT", "medium")
    await db.init_db(tmp_db_path)

    # 1. Existing topic: verify workspace update and atomic session reset while preserving metadata
    await db.save_topic(
        chat_id=-1001,
        thread_id=50,
        topic_name="Feature-Backend",
        workspace_path="/old/workspace/path",
        conversation_id="conv-old",
        model="claude-sonnet-4-6",
        last_synced_step_index=5,
        effort="high",
        db_path=tmp_db_path,
    )

    await db.bind_topic_workspace(
        chat_id=-1001,
        thread_id=50,
        workspace_path="/new/resolved/backend/",
        db_path=tmp_db_path,
    )

    t50 = await db.get_topic(chat_id=-1001, thread_id=50, db_path=tmp_db_path)
    assert t50 is not None
    assert t50["workspace_path"] == "/new/resolved/backend"  # trailing slash normalized
    assert t50["conversation_id"] is None
    assert t50["last_synced_step_index"] == 0
    assert t50["topic_name"] == "Feature-Backend"
    assert t50["model"] == "claude-sonnet-4-6"
    assert t50["effort"] == "high"

    # 2. Non-existent topic: verify insert with default names, model, effort, and workspace
    # thread_id == 0 -> "General"
    await db.bind_topic_workspace(
        chat_id=500,
        thread_id=0,
        workspace_path="/ws/flat-dm",
        db_path=tmp_db_path,
    )
    t0 = await db.get_topic(chat_id=500, thread_id=0, db_path=tmp_db_path)
    assert t0 is not None
    assert t0["topic_name"] == "General"
    assert t0["workspace_path"] == "/ws/flat-dm"
    assert t0["conversation_id"] is None
    assert t0["last_synced_step_index"] == 0
    assert t0["model"] == "gemini-3.8-flash"
    assert t0["effort"] == "medium"

    # thread_id > 0 -> "Topic-{thread_id}"
    await db.bind_topic_workspace(
        chat_id=-1001,
        thread_id=77,
        workspace_path="/ws/topic-77",
        db_path=tmp_db_path,
    )
    t77 = await db.get_topic(chat_id=-1001, thread_id=77, db_path=tmp_db_path)
    assert t77 is not None
    assert t77["topic_name"] == "Topic-77"
    assert t77["workspace_path"] == "/ws/topic-77"
    assert t77["conversation_id"] is None
    assert t77["last_synced_step_index"] == 0
    assert t77["model"] == "gemini-3.8-flash"
    assert t77["effort"] == "medium"


setattr(test_scenario_bind_02_bind_topic_workspace_db_contract, "BIND-02", True)


