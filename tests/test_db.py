import pytest
from src import db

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
    await db.update_topic_model(thread_id=101, model="pro", db_path=tmp_db_path)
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
    await db.delete_topic(thread_id=101, db_path=tmp_db_path)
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
async def test_sync_all_topics_workspace(tmp_db_path):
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
async def test_sync_all_topics_workspace_default_fallback(tmp_db_path):
    await db.init_db(db_path=tmp_db_path)
    from src import config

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
    await db.update_workspace_path(thread_id=320, workspace_path="/another/path", db_path=tmp_db_path)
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
async def test_sync_all_topics_workspace_with_path_object(tmp_db_path):
    from pathlib import Path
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
