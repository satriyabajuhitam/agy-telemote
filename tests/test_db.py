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
