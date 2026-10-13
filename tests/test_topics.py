from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from telegram import Update, User, Chat, Message

from src import config, db
from src.handlers import topics
from src.tasks import registry as task_registry


def make_mock_topic_update(
    user_id=123,
    chat_id=456,
    thread_id=10,
    created_name=None,
    edited_name=None,
    is_closed=False,
):
    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=user_id)
    update.effective_chat = MagicMock(spec=Chat, id=chat_id)
    message = MagicMock(spec=Message)
    message.message_thread_id = thread_id
    message.text = None

    if created_name is not None:
        created_mock = MagicMock()
        created_mock.name = created_name
        message.forum_topic_created = created_mock
    else:
        message.forum_topic_created = None

    if edited_name is not None:
        edited_mock = MagicMock()
        edited_mock.name = edited_name
        message.forum_topic_edited = edited_mock
    else:
        message.forum_topic_edited = None

    if is_closed:
        message.forum_topic_closed = MagicMock()
    else:
        message.forum_topic_closed = None

    update.message = message

    context = MagicMock()
    context.bot = MagicMock()
    context.bot.send_message = AsyncMock()

    return update, context


@pytest.mark.asyncio
async def test_topic_created_handler_dm_native_button(tmp_db_path, monkeypatch):
    """Verifies that native Telegram 'New Topic' button in 1-on-1 private DM (chat_id > 0) registers topic and emits Target Project terminology."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    dm_chat_id = 98765  # Positive chat_id indicates 1-on-1 DM
    thread_id = 42

    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=dm_chat_id,
        thread_id=thread_id,
        created_name="Refactor Auth Module",
    )

    await topics.topic_created_handler(update, context)

    # Verify registered in SQLite with composite (chat_id, thread_id)
    record = await db.get_topic(dm_chat_id, thread_id, db_path=tmp_db_path)
    assert record is not None
    assert record["topic_name"] == "Refactor Auth Module"
    assert record["workspace_path"] == str(config.PROJECT_DIR)

    # Verify welcome message sent to DM thread
    context.bot.send_message.assert_awaited_once()
    call_kwargs = context.bot.send_message.call_args[1]
    assert call_kwargs["chat_id"] == dm_chat_id
    assert call_kwargs["message_thread_id"] == thread_id
    sent_text = call_kwargs["text"]

    # Verify canonical domain terminology
    assert "• Target Project:" in sent_text
    assert "• Workspace:" not in sent_text
    assert config.PROJECT_DIR.name in sent_text
    assert "• Path:" in sent_text


@pytest.mark.asyncio
async def test_topic_created_handler_supergroup_native_button(tmp_db_path, monkeypatch):
    """Verifies that native Telegram 'New Topic' in Supergroup (chat_id < 0) registers topic and emits Target Project terminology."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    group_chat_id = -1001234567890  # Negative chat_id indicates Supergroup
    thread_id = 88

    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=group_chat_id,
        thread_id=thread_id,
        created_name="Sprint Planning",
    )

    await topics.topic_created_handler(update, context)

    record = await db.get_topic(group_chat_id, thread_id, db_path=tmp_db_path)
    assert record is not None
    assert record["topic_name"] == "Sprint Planning"
    assert record["workspace_path"] == str(config.PROJECT_DIR)

    context.bot.send_message.assert_awaited_once()
    sent_text = context.bot.send_message.call_args[1]["text"]
    assert "• Target Project:" in sent_text
    assert "• Workspace:" not in sent_text


@pytest.mark.asyncio
async def test_topic_created_handler_already_registered_skips(tmp_db_path, monkeypatch):
    """Verifies that if topic already exists in DB (e.g. created via /new), native handler skips redundant greeting."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = 555
    thread_id = 12

    await db.save_topic(
        chat_id=chat_id,
        thread_id=thread_id,
        topic_name="Existing Topic",
        workspace_path=str(config.PROJECT_DIR),
        db_path=tmp_db_path,
    )

    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id,
        created_name="Existing Topic",
    )

    await topics.topic_created_handler(update, context)

    # Should skip sending greeting
    context.bot.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_topic_created_handler_start_command_name_skips_greeting(tmp_db_path, monkeypatch):
    """Verifies that if topic is named '/start', topic is registered but topic greeting is skipped."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = 555
    thread_id = 15

    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id,
        created_name="/start",
    )

    await topics.topic_created_handler(update, context)

    # Saved in DB
    record = await db.get_topic(chat_id, thread_id, db_path=tmp_db_path)
    assert record is not None
    # Greeting not sent so start_handler handles greeting
    context.bot.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_topic_created_handler_default_or_empty_name(tmp_db_path, monkeypatch):
    """Verifies fallback naming when native topic name is empty or 'new topic'."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = 777
    thread_id = 20

    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id,
        created_name="New Topic",
    )

    await topics.topic_created_handler(update, context)

    record = await db.get_topic(chat_id, thread_id, db_path=tmp_db_path)
    assert record is not None
    assert record["topic_name"] == f"{config.PROJECT_DIR.name} (New Session)"
    context.bot.send_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_topic_created_handler_unauthorized(tmp_db_path, monkeypatch):
    """Verifies unauthorized user cannot trigger topic registration."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {999})
    await db.init_db(tmp_db_path)

    update, context = make_mock_topic_update(
        user_id=123,  # Not in allowed users
        chat_id=456,
        thread_id=10,
        created_name="Secret Topic",
    )

    await topics.topic_created_handler(update, context)

    record = await db.get_topic(456, 10, db_path=tmp_db_path)
    assert record is None
    context.bot.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_topic_edited_handler_updates_name(tmp_db_path, monkeypatch):
    """Verifies that native forum topic rename updates SQLite record for (chat_id, thread_id)."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = 888
    thread_id = 30

    await db.save_topic(
        chat_id=chat_id,
        thread_id=thread_id,
        topic_name="Original Name",
        workspace_path=str(config.PROJECT_DIR),
        db_path=tmp_db_path,
    )

    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id,
        edited_name="Renamed Name",
    )

    await topics.topic_edited_handler(update, context)

    record = await db.get_topic(chat_id, thread_id, db_path=tmp_db_path)
    assert record["topic_name"] == "Renamed Name"


@pytest.mark.asyncio
async def test_topic_edited_handler_inserts_if_absent(tmp_db_path, monkeypatch):
    """Verifies that rename event on unrecorded thread registers it in DB bound to PROJECT_DIR."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = 888
    thread_id = 35

    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id,
        edited_name="Brand New Renamed",
    )

    await topics.topic_edited_handler(update, context)

    record = await db.get_topic(chat_id, thread_id, db_path=tmp_db_path)
    assert record is not None
    assert record["topic_name"] == "Brand New Renamed"
    assert record["workspace_path"] == str(config.PROJECT_DIR)


@pytest.mark.asyncio
async def test_topic_created_handler_none_name(tmp_db_path, monkeypatch):
    """Verifies that native topic creation with None name falls back safely without AttributeError."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = 778
    thread_id = 21

    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id,
        created_name=None,
    )
    # Explicitly set forum_topic_created with name = None
    update.message.forum_topic_created = MagicMock()
    update.message.forum_topic_created.name = None

    await topics.topic_created_handler(update, context)

    record = await db.get_topic(chat_id, thread_id, db_path=tmp_db_path)
    assert record is not None
    assert record["topic_name"] == f"{config.PROJECT_DIR.name} (New Session)"
    context.bot.send_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_topic_edited_handler_whitespace_only_ignored(tmp_db_path, monkeypatch):
    """Verifies that whitespace-only rename event is ignored and does not update SQLite."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = 888
    thread_id = 36

    await db.save_topic(
        chat_id=chat_id,
        thread_id=thread_id,
        topic_name="Original Name",
        workspace_path=str(config.PROJECT_DIR),
        db_path=tmp_db_path,
    )

    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id,
        edited_name="    ",
    )

    await topics.topic_edited_handler(update, context)

    record = await db.get_topic(chat_id, thread_id, db_path=tmp_db_path)
    assert record["topic_name"] == "Original Name"


@pytest.mark.asyncio
async def test_topic_closed_handler_cancels_task(monkeypatch):
    """Verifies that native forum topic close event cancels any active agent task and drains queue in that thread when authorized."""
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    thread_id = 99
    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=456,
        thread_id=thread_id,
        is_closed=True,
    )

    with patch.object(task_registry, "drain", new_callable=AsyncMock, return_value=1) as mock_drain:
        await topics.topic_closed_handler(update, context)
        mock_drain.assert_awaited_once_with(thread_id, chat_id=456)


@pytest.mark.asyncio
async def test_topic_closed_handler_unauthorized_ignored(monkeypatch):
    """Verifies that native forum topic close event from unauthorized user is ignored and does not drain queue."""
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {999})
    thread_id = 99
    update, context = make_mock_topic_update(
        user_id=123,  # Unauthorized
        chat_id=456,
        thread_id=thread_id,
        is_closed=True,
    )

    with patch.object(task_registry, "drain", new_callable=AsyncMock, return_value=1) as mock_drain:
        await topics.topic_closed_handler(update, context)
        mock_drain.assert_not_called()


@pytest.mark.asyncio
async def test_topic_created_handler_fallback_to_message_id(tmp_db_path, monkeypatch):
    """Verifies that topic creation resolves thread_id to message_id when message_thread_id is None."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = 1234
    msg_id = 77

    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=None,
        created_name="Fallback Thread Topic",
    )
    update.message.message_thread_id = None
    update.message.message_id = msg_id

    await topics.topic_created_handler(update, context)

    record = await db.get_topic(chat_id, msg_id, db_path=tmp_db_path)
    assert record is not None
    assert record["topic_name"] == "Fallback Thread Topic"


@pytest.mark.asyncio
async def test_topic_created_handler_long_name_truncated(tmp_db_path, monkeypatch):
    """Verifies that native topic title > 128 characters is cleanly truncated to 128 characters."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = 2345
    thread_id = 88
    long_title = "A" * 200

    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id,
        created_name=long_title,
    )

    await topics.topic_created_handler(update, context)

    record = await db.get_topic(chat_id, thread_id, db_path=tmp_db_path)
    assert record is not None
    assert len(record["topic_name"]) == 128
    assert record["topic_name"] == "A" * 128


@pytest.mark.asyncio
async def test_topic_edited_handler_long_name_truncated(tmp_db_path, monkeypatch):
    """Verifies that native topic rename > 128 characters is cleanly truncated to 128 characters."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = 3456
    thread_id = 99
    await db.save_topic(
        chat_id=chat_id,
        thread_id=thread_id,
        topic_name="Initial Name",
        workspace_path=str(config.PROJECT_DIR),
        db_path=tmp_db_path,
    )

    long_title = "B" * 200
    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id,
        edited_name=long_title,
    )

    await topics.topic_edited_handler(update, context)

    record = await db.get_topic(chat_id, thread_id, db_path=tmp_db_path)
    assert record is not None
    assert len(record["topic_name"]) == 128
    assert record["topic_name"] == "B" * 128


def test_truncate_topic_title_utf16_units():
    """Verifies truncate_topic_title correctly bounds titles to 128 UTF-16 code units (<= 256 bytes in utf-16-le)."""
    # 1. Short ASCII stays untouched
    assert topics.truncate_topic_title("Hello World") == "Hello World"

    # 2. 128 ASCII chars stays untouched
    ascii_128 = "A" * 128
    assert topics.truncate_topic_title(ascii_128) == ascii_128

    # 3. 200 ASCII chars truncated to 128
    assert topics.truncate_topic_title("A" * 200) == "A" * 128

    # 4. 65 astral emojis (4 bytes each, 2 UTF-16 code units each = 130 code units)
    # Must cleanly truncate to 64 emojis (128 code units = 256 bytes in utf-16-le)
    emojis_65 = "🎉" * 65
    truncated = topics.truncate_topic_title(emojis_65)
    assert truncated == "🎉" * 64
    assert len(truncated.encode("utf-16-le")) == 256

    # 5. Odd boundary: 63 emojis (252 bytes) + 1 ASCII 'A' (2 bytes) + 1 emoji (4 bytes)
    # High surrogate split would be at byte 254-256; must drop partial surrogate without UnicodeDecodeError
    odd_str = ("🎉" * 63) + "A" + "🚀"
    odd_truncated = topics.truncate_topic_title(odd_str)
    assert odd_truncated == ("🎉" * 63) + "A"
    assert len(odd_truncated.encode("utf-16-le")) <= 256

    # 6. Falsy and None safety
    assert topics.truncate_topic_title("") == ""
    assert topics.truncate_topic_title(None) == ""


@pytest.mark.asyncio
async def test_topic_created_handler_surrogate_emoji_bounding(tmp_db_path, monkeypatch):
    """Verifies that native topic creation with 65+ surrogate-pair emojis truncates to <= 128 UTF-16 code units."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = 4567
    thread_id = 111
    emoji_title = "🎉" * 70

    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id,
        created_name=emoji_title,
    )

    await topics.topic_created_handler(update, context)

    record = await db.get_topic(chat_id, thread_id, db_path=tmp_db_path)
    assert record is not None
    assert record["topic_name"] == "🎉" * 64
    assert len(record["topic_name"].encode("utf-16-le")) <= 256


@pytest.mark.asyncio
async def test_topic_edited_handler_surrogate_emoji_bounding(tmp_db_path, monkeypatch):
    """Verifies that native topic rename with 65+ surrogate-pair emojis truncates to <= 128 UTF-16 code units."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = 5678
    thread_id = 222
    await db.save_topic(
        chat_id=chat_id,
        thread_id=thread_id,
        topic_name="Initial Name",
        workspace_path=str(config.PROJECT_DIR),
        db_path=tmp_db_path,
    )

    emoji_title = "🚀" * 75
    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id,
        edited_name=emoji_title,
    )

    await topics.topic_edited_handler(update, context)

    record = await db.get_topic(chat_id, thread_id, db_path=tmp_db_path)
    assert record is not None
    assert record["topic_name"] == "🚀" * 64
    assert len(record["topic_name"].encode("utf-16-le")) <= 256

