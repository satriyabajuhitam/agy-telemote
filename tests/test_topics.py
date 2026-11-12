from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from telegram import Chat, ForceReply, Message, Update, User
from telegram.error import NetworkError, TelegramError, TimedOut

from src import config, db
from src.handlers import topics
from src.intake import PendingActionTracker, PENDING_TITLE_RENAME
from src.tasks import topic_queue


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
async def test_topic_closed_handler_cancels_task(monkeypatch, caplog):
    """Verifies that native forum topic close event cancels any active Turn and drains queue in that thread when authorized."""
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    thread_id = 99
    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=456,
        thread_id=thread_id,
        is_closed=True,
    )

    with patch.object(topic_queue, "drain", new_callable=AsyncMock, return_value=1) as mock_drain:
        with caplog.at_level("INFO"):
            await topics.topic_closed_handler(update, context)
        mock_drain.assert_awaited_once_with(thread_id, chat_id=456)
        assert (
            "Topic 99 in chat 456 closed by user. Active Turn cancelled and 1 queued turns drained."
            in caplog.text
        )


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

    with patch.object(topic_queue, "drain", new_callable=AsyncMock, return_value=1) as mock_drain:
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


@pytest.mark.asyncio
async def test_topic_created_handler_GREET_01_regular_title(tmp_db_path, monkeypatch):
    """[GREET-01] Verifies that creating a regular topic delivers template greeting and saves topic."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = -1009988776655
    thread_id = 456
    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id,
        created_name="Refactor Auth Service",
    )

    await topics.topic_created_handler(update, context)

    record = await db.get_topic(chat_id, thread_id, db_path=tmp_db_path)
    assert record is not None
    assert record["topic_name"] == "Refactor Auth Service"
    assert record["workspace_path"] == str(config.PROJECT_DIR)

    context.bot.send_message.assert_awaited_once()
    sent_text = context.bot.send_message.call_args[1]["text"]
    assert "• Target Project:" in sent_text
    assert "• Path:" in sent_text
    assert "• Model:" in sent_text
    assert "• Status: 🟢 Ready" in sent_text
    assert "Refactor Auth Service" in sent_text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cmd_name",
    [
        "/stop",
        "stop",
        "/new",
        "new",
        "/clear",
        "clear",
        "/help",
        "help",
        "/status",
        "status",
        "/effort",
        "effort",
        "/quota",
        "quota",
        "/switch",
        "switch",
        "/model",
        "model",
        "/delete",
        "delete",
        "/title",
        "title",
        "/plan",
        "plan",
        "/boost",
        "boost",
        "/goal",
        "goal",
        "/grill_me",
        "grill_me",
        "/grill-me",
        "grill-me",
        "/teamwork",
        "teamwork",
        "/learn",
        "learn",
    ],
)
async def test_topic_created_handler_GREET_02_slash_command_suppression(
    tmp_db_path, monkeypatch, cmd_name
):
    """[GREET-02] Verifies that creating a topic with slash command or alias suppresses template greeting."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = -1009988776655
    thread_id = 789
    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id,
        created_name=cmd_name,
    )

    await topics.topic_created_handler(update, context)

    record = await db.get_topic(chat_id, thread_id, db_path=tmp_db_path)
    assert record is not None
    assert record["topic_name"] == cmd_name

    context.bot.send_message.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cmd_name,expected_sanitized",
    [
        ("   /help   ", "/help"),
        ("   /stop   ", "/stop"),
        ("\t/new\t", "/new"),
        (" \n /status ", "/status"),
    ],
)
async def test_topic_created_handler_EDGE_GREET_01_leading_whitespace(
    tmp_db_path, monkeypatch, cmd_name, expected_sanitized
):
    """[EDGE-GREET-01] Verifies that topic title with leading whitespace before slash command is sanitized and suppressed."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = -1009988776655
    thread_id = 790
    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id,
        created_name=cmd_name,
    )

    await topics.topic_created_handler(update, context)

    record = await db.get_topic(chat_id, thread_id, db_path=tmp_db_path)
    assert record is not None
    assert record["topic_name"] == expected_sanitized

    context.bot.send_message.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("empty_name", ["", "   ", "\t  \n  ", " \t "])
async def test_topic_created_handler_EDGE_GREET_02_empty_or_whitespace(
    tmp_db_path, monkeypatch, empty_name
):
    """[EDGE-GREET-02] Verifies that empty or whitespace-only topic name defaults to Target Project session title."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = -1009988776655
    thread_id = 792
    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id,
        created_name=empty_name,
    )

    await topics.topic_created_handler(update, context)

    expected_fallback = f"{config.PROJECT_DIR.name} (New Session)"
    record = await db.get_topic(chat_id, thread_id, db_path=tmp_db_path)
    assert record is not None
    assert record["topic_name"] == expected_fallback
    assert record["workspace_path"] == str(config.PROJECT_DIR)

    context.bot.send_message.assert_awaited_once()
    sent_text = context.bot.send_message.call_args[1]["text"]
    assert expected_fallback in sent_text
    assert "• Target Project:" in sent_text
    assert "• Status: 🟢 Ready" in sent_text


@pytest.mark.asyncio
async def test_topic_created_handler_EDGE_GREET_02_none_name(tmp_db_path, monkeypatch):
    """[EDGE-GREET-02] Verifies that when forum_topic_created.name is None, topic_name falls back to default title."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = -1009988776655
    thread_id = 793
    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id,
        created_name="",
    )
    update.message.forum_topic_created.name = None

    await topics.topic_created_handler(update, context)

    expected_fallback = f"{config.PROJECT_DIR.name} (New Session)"
    record = await db.get_topic(chat_id, thread_id, db_path=tmp_db_path)
    assert record is not None
    assert record["topic_name"] == expected_fallback
    assert record["workspace_path"] == str(config.PROJECT_DIR)

    context.bot.send_message.assert_awaited_once()
    sent_text = context.bot.send_message.call_args[1]["text"]
    assert expected_fallback in sent_text
    assert "• Target Project:" in sent_text
    assert "• Status: 🟢 Ready" in sent_text


@pytest.mark.asyncio
async def test_topic_created_handler_ERR_GREET_01_network_error_resilience(
    tmp_db_path, monkeypatch, caplog
):
    """[ERR-GREET-01] Verifies delivery failure logs warning without crashing the handler."""
    from telegram.error import NetworkError

    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = -1009988776655
    thread_id = 791
    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id,
        created_name="Data Migration",
    )

    with patch("src.handlers.topics.deliver_text", new_callable=AsyncMock) as mock_deliver:
        mock_deliver.side_effect = NetworkError("Connection timed out")

        with caplog.at_level("WARNING"):
            await topics.topic_created_handler(update, context)

    record = await db.get_topic(chat_id, thread_id, db_path=tmp_db_path)
    assert record is not None
    assert "Failed to deliver welcome message" in caplog.text


@pytest.mark.asyncio
async def test_topic_created_handler_ERR_GREET_01_unexpected_error_propagates(
    tmp_db_path, monkeypatch
):
    """[ERR-GREET-01] Verifies non-network unexpected exceptions propagate to global error handler."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = -1009988776655
    thread_id = 792
    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id,
        created_name="Data Migration",
    )

    with patch("src.handlers.topics.deliver_text", new_callable=AsyncMock) as mock_deliver:
        mock_deliver.side_effect = RuntimeError("Fatal DB or driver corruption")

        with pytest.raises(RuntimeError, match="Fatal DB or driver corruption"):
            await topics.topic_created_handler(update, context)


@pytest.mark.asyncio
async def test_topic_created_handler_ERR_GREET_02_unauthorized(tmp_db_path, monkeypatch):
    """[ERR-GREET-02] Unauthorized user creating forum topic in supergroup is ignored."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {12345})
    await db.init_db(tmp_db_path)

    chat_id = -1001234567890
    thread_id = 88
    update, context = make_mock_topic_update(
        user_id=99999,
        chat_id=chat_id,
        thread_id=thread_id,
        created_name="Secret Topic",
    )

    with (
        patch("src.handlers.topics.check_auth", wraps=topics.check_auth) as spy_check_auth,
        patch("src.handlers.topics.db.save_topic", wraps=db.save_topic) as spy_save_topic,
        patch("src.handlers.topics.deliver_text", new_callable=AsyncMock) as mock_deliver,
    ):
        await topics.topic_created_handler(update, context)

        # THEN check_auth(update) MUST return False
        spy_check_auth.assert_called_once_with(update)
        assert topics.check_auth(update) is False

        # AND the handler MUST return immediately without registering the topic in db.save_topic
        spy_save_topic.assert_not_called()
        record = await db.get_topic(chat_id, thread_id, db_path=tmp_db_path)
        assert record is None

        # AND deliver_text MUST NOT be called
        mock_deliver.assert_not_called()
        context.bot.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_topic_created_handler_EDGE_GREET_03_duplicate_suppression_preregistered(
    tmp_db_path, monkeypatch
):
    """[EDGE-GREET-03] Duplicate forum_topic_created event for pre-registered topic suppresses duplicate greeting."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = -1001234567890
    thread_id = 77

    # GIVEN a topic with thread_id = 77 already registered in db.save_topic (e.g. by /new command)
    await db.save_topic(
        chat_id=chat_id,
        thread_id=thread_id,
        topic_name="Existing Topic",
        workspace_path=str(config.PROJECT_DIR),
        db_path=tmp_db_path,
    )

    # AND a duplicate FORUM_TOPIC_CREATED update arrives for thread_id = 77 with name = "Auth Service"
    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id,
        created_name="Auth Service",
    )

    with patch("src.handlers.topics.deliver_text", new_callable=AsyncMock) as mock_deliver:
        # WHEN topic_created_handler(update, context) executes
        await topics.topic_created_handler(update, context)

        # THEN db.get_topic(chat_id, 77) MUST detect the existing topic
        record = await db.get_topic(chat_id, 77, db_path=tmp_db_path)
        assert record is not None
        assert record["topic_name"] == "Existing Topic"

        # AND the handler MUST return immediately without calling deliver_text
        mock_deliver.assert_not_called()

        # AND no duplicate welcome message MUST be sent to the thread.
        context.bot.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_topic_created_handler_EDGE_GREET_03_consecutive_duplicate_event_suppression(
    tmp_db_path, monkeypatch
):
    """[EDGE-GREET-03] Consecutive duplicate forum_topic_created event suppresses duplicate greeting."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = -1001234567890
    thread_id = 77

    update1, context1 = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id,
        created_name="Auth Service",
    )

    # First event: registers topic and sends initial welcome message
    await topics.topic_created_handler(update1, context1)

    record1 = await db.get_topic(chat_id, 77, db_path=tmp_db_path)
    assert record1 is not None
    assert record1["topic_name"] == "Auth Service"
    context1.bot.send_message.assert_awaited_once()

    # Second event: duplicate arrives for same thread_id = 77
    update2, context2 = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id,
        created_name="Auth Service",
    )

    with patch("src.handlers.topics.deliver_text", new_callable=AsyncMock) as mock_deliver:
        await topics.topic_created_handler(update2, context2)

        # THEN db.get_topic(chat_id, 77) MUST detect the existing topic
        record2 = await db.get_topic(chat_id, 77, db_path=tmp_db_path)
        assert record2 is not None
        assert record2["topic_name"] == "Auth Service"

        # AND deliver_text MUST NOT be called again
        mock_deliver.assert_not_called()
        context2.bot.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_topic_created_handler_EDGE_GREET_03_duplicate_suppression_metadata_preservation(
    tmp_db_path, monkeypatch
):
    """[EDGE-GREET-03] Duplicate event with fallback message_id preserves custom session metadata without overwriting."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = -1001234567890
    thread_id = 77

    await db.save_topic(
        chat_id=chat_id,
        thread_id=thread_id,
        topic_name="Original Session",
        workspace_path=str(config.PROJECT_DIR),
        conversation_id="conv-preserved-777",
        model="custom-high-effort",
        last_synced_step_index=42,
        db_path=tmp_db_path,
    )

    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=None,
        created_name="Overwriting Attempt",
    )
    update.message.message_thread_id = None
    update.message.message_id = thread_id

    with patch("src.handlers.topics.deliver_text", new_callable=AsyncMock) as mock_deliver:
        await topics.topic_created_handler(update, context)

        record = await db.get_topic(chat_id, thread_id, db_path=tmp_db_path)
        assert record is not None
        assert record["topic_name"] == "Original Session"
        assert record["conversation_id"] == "conv-preserved-777"
        assert record["model"] == "custom-high-effort"
        assert record["last_synced_step_index"] == 42

        mock_deliver.assert_not_called()
        context.bot.send_message.assert_not_called()


@pytest.mark.asyncio
@getattr(pytest.mark, "RECON-01")
async def test_topic_created_handler_RECON_01_placeholder_reconciled(tmp_db_path, monkeypatch):
    """[RECON-01] Late-arriving forum_topic_created updates placeholder Topic-<id> to authentic title."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = -1001234567890
    thread_id = 88

    # GIVEN an out-of-order message auto-registered thread_id = 88 with placeholder "Topic-88"
    await db.save_topic(
        chat_id=chat_id,
        thread_id=thread_id,
        topic_name=f"Topic-{thread_id}",
        workspace_path=str(config.PROJECT_DIR),
        db_path=tmp_db_path,
    )

    # AND the subsequent FORUM_TOPIC_CREATED update arrives with authentic title
    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id,
        created_name="Database Migration Engine",
    )

    with patch("src.handlers.topics.deliver_text", new_callable=AsyncMock) as mock_deliver:
        # WHEN topic_created_handler(update, context) executes
        await topics.topic_created_handler(update, context)

        # THEN db.get_topic(chat_id, 88) detects placeholder and updates to authentic title
        record = await db.get_topic(chat_id, thread_id, db_path=tmp_db_path)
        assert record is not None
        assert record["topic_name"] == "Database Migration Engine"

        # AND deliver_text MUST NOT send a duplicate welcome greeting
        mock_deliver.assert_not_called()
        context.bot.send_message.assert_not_called()


@pytest.mark.asyncio
@getattr(pytest.mark, "RECON-01")
async def test_topic_created_handler_RECON_01_general_placeholder_reconciled(tmp_db_path, monkeypatch):
    """[RECON-01] Late-arriving forum_topic_created updates placeholder 'General' to authentic title."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = -1001234567890
    thread_id = 88

    # GIVEN an out-of-order message auto-registered thread_id = 88 with placeholder "General"
    await db.save_topic(
        chat_id=chat_id,
        thread_id=thread_id,
        topic_name="General",
        workspace_path=str(config.PROJECT_DIR),
        db_path=tmp_db_path,
    )

    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id,
        created_name="Database Migration Engine",
    )

    with patch("src.handlers.topics.deliver_text", new_callable=AsyncMock) as mock_deliver:
        await topics.topic_created_handler(update, context)

        record = await db.get_topic(chat_id, thread_id, db_path=tmp_db_path)
        assert record is not None
        assert record["topic_name"] == "Database Migration Engine"

        mock_deliver.assert_not_called()
        context.bot.send_message.assert_not_called()


@pytest.mark.asyncio
@getattr(pytest.mark, "RECON-02")
async def test_topic_created_handler_RECON_02_authentic_title_preserved(tmp_db_path, monkeypatch):
    """[RECON-02] Duplicate forum_topic_created for already-named topic is skipped without altering title."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = -1001234567890
    thread_id = 88

    # GIVEN a topic with thread_id = 88 already registered in SQLite with authentic title "Authentication Service"
    await db.save_topic(
        chat_id=chat_id,
        thread_id=thread_id,
        topic_name="Authentication Service",
        workspace_path=str(config.PROJECT_DIR),
        db_path=tmp_db_path,
    )

    # AND a duplicate FORUM_TOPIC_CREATED update arrives with name "Authentication Service"
    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id,
        created_name="Authentication Service",
    )

    with patch("src.handlers.topics.deliver_text", new_callable=AsyncMock) as mock_deliver, \
         patch("src.db.update_topic_name", new_callable=AsyncMock) as mock_update_name:
        # WHEN topic_created_handler(update, context) executes
        await topics.topic_created_handler(update, context)

        # THEN db.get_topic detects authentic title, returns immediately without updating db
        record = await db.get_topic(chat_id, thread_id, db_path=tmp_db_path)
        assert record is not None
        assert record["topic_name"] == "Authentication Service"
        mock_update_name.assert_not_called()

        # AND no duplicate greeting message MUST be sent
        mock_deliver.assert_not_called()
        context.bot.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_topic_created_handler_RECON_non_authentic_raw_name_ignored(tmp_db_path, monkeypatch):
    """[RECON-01] Non-authentic raw_name (bot command, New Topic, Topik Baru) does not overwrite placeholder."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = -1001234567890
    thread_id = 88

    for invalid_name in ["/stop", "stop", "New Topic", "Topik Baru", ""]:
        await db.save_topic(
            chat_id=chat_id,
            thread_id=thread_id,
            topic_name=f"Topic-{thread_id}",
            workspace_path=str(config.PROJECT_DIR),
            db_path=tmp_db_path,
        )

        update, context = make_mock_topic_update(
            user_id=123,
            chat_id=chat_id,
            thread_id=thread_id,
            created_name=invalid_name,
        )

        with patch("src.handlers.topics.deliver_text", new_callable=AsyncMock) as mock_deliver:
            await topics.topic_created_handler(update, context)

            record = await db.get_topic(chat_id, thread_id, db_path=tmp_db_path)
            assert record is not None
            assert record["topic_name"] == f"Topic-{thread_id}"
            mock_deliver.assert_not_called()
            context.bot.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_topic_created_handler_RECON_invalid_thread_id(tmp_db_path, monkeypatch):
    """[RECON] Invalid thread_id (<= 0) returns immediately without modifying database."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = -1001234567890
    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=0,
        created_name="Some Title",
    )
    update.message.message_thread_id = 0
    update.message.message_id = 0

    with patch("src.db.get_topic", new_callable=AsyncMock) as mock_get:
        await topics.topic_created_handler(update, context)
        mock_get.assert_not_called()


@pytest.mark.asyncio
@getattr(pytest.mark, "ERR-RECON-01")
async def test_topic_created_handler_ERR_RECON_01_db_exception_resilience(
    tmp_db_path, monkeypatch, caplog
):
    """[ERR-RECON-01] Database error during placeholder reconciliation logs error without crashing handler."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = -1001234567890
    thread_id = 88

    await db.save_topic(
        chat_id=chat_id,
        thread_id=thread_id,
        topic_name=f"Topic-{thread_id}",
        workspace_path=str(config.PROJECT_DIR),
        db_path=tmp_db_path,
    )

    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id,
        created_name="Search Indexing",
    )

    with patch("src.db.update_topic_name", side_effect=RuntimeError("SQLite write failure")) as mock_update, \
         patch("src.handlers.topics.deliver_text", new_callable=AsyncMock) as mock_deliver, \
         caplog.at_level("ERROR"):
        # Handler MUST NOT crash
        await topics.topic_created_handler(update, context)
        mock_update.assert_awaited_once()
        mock_deliver.assert_not_called()
        assert "Failed to reconcile placeholder topic name" in caplog.text
        assert "SQLite write failure" in caplog.text


@pytest.mark.asyncio
@getattr(pytest.mark, "ERR-RECON-01")
async def test_topic_created_handler_ERR_RECON_01_get_topic_exception_resilience(
    tmp_db_path, monkeypatch, caplog
):
    """[ERR-RECON-01] Unexpected exception during get_topic lookup logs error without crashing handler."""
    import sqlite3

    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = -1001234567890
    thread_id = 88

    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id,
        created_name="Search Indexing",
    )

    with patch("src.db.get_topic", side_effect=sqlite3.OperationalError("database is locked")) as mock_get, \
         patch("src.handlers.topics.deliver_text", new_callable=AsyncMock) as mock_deliver, \
         caplog.at_level("ERROR"):
        # Handler MUST NOT crash
        await topics.topic_created_handler(update, context)
        mock_get.assert_awaited_once()
        mock_deliver.assert_not_called()
        assert "database is locked" in caplog.text


@pytest.mark.asyncio
@getattr(pytest.mark, "EDGE-RECON-01")
@pytest.mark.parametrize(
    "incoming_name",
    ["/stop", "New Topic", "stop", "Topik Baru", "  /stop  ", "new topic"],
)
async def test_topic_created_handler_EDGE_RECON_01_command_or_desktop_placeholder(
    tmp_db_path, monkeypatch, incoming_name
):
    """[EDGE-RECON-01] Late-arriving forum_topic_created with slash command or default desktop title does not overwrite placeholder."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = -1001234567890
    thread_id = 92

    # GIVEN thread_id = 92 auto-registered in SQLite with placeholder name "Topic-92"
    await db.save_topic(
        chat_id=chat_id,
        thread_id=thread_id,
        topic_name=f"Topic-{thread_id}",
        workspace_path=str(config.PROJECT_DIR),
        db_path=tmp_db_path,
    )

    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id,
        created_name=incoming_name,
    )

    with patch("src.db.update_topic_name", wraps=db.update_topic_name) as spy_update, \
         patch("src.db.save_topic", wraps=db.save_topic) as spy_save, \
         patch("src.handlers.topics.deliver_text", new_callable=AsyncMock) as mock_deliver:
        # WHEN topic_created_handler executes
        await topics.topic_created_handler(update, context)

        # THEN update_topic_name and save_topic MUST NOT be called to overwrite the topic name
        spy_update.assert_not_called()
        spy_save.assert_not_called()

        # AND the database record must remain untouched as "Topic-92"
        record = await db.get_topic(chat_id, thread_id, db_path=tmp_db_path)
        assert record is not None
        assert record["topic_name"] == f"Topic-{thread_id}"

        # AND template welcome greetings MUST remain suppressed
        mock_deliver.assert_not_called()
        context.bot.send_message.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw_name",
    ["New Topic", "Topik Baru", "", "   ", "new topic", "topik baru"],
)
async def test_topic_created_handler_DESKTOP_01_proactive_rename_and_forcereply(
    tmp_db_path, monkeypatch, raw_name
):
    """[DESKTOP-01] Native topic created with default name is proactively renamed in Telegram and triggers ForceReply."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = -1001234567890
    thread_id = 55
    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id,
        created_name=raw_name,
    )
    context.bot.edit_forum_topic = AsyncMock()

    PendingActionTracker.reset_default()

    await topics.topic_created_handler(update, context)

    expected_name = f"{config.PROJECT_DIR.name} (New Session)"

    # THEN db.save_topic MUST be invoked with topic_name = f"{config.PROJECT_DIR.name} (New Session)"
    record = await db.get_topic(chat_id, thread_id, db_path=tmp_db_path)
    assert record is not None
    assert record["topic_name"] == expected_name

    # AND context.bot.edit_forum_topic MUST be called to proactively update the Telegram visual forum tab
    context.bot.edit_forum_topic.assert_awaited_once_with(chat_id, thread_id, name=expected_name)

    # AND PendingActionTracker.set_pending MUST register PENDING_TITLE_RENAME for (chat_id, 55)
    assert PendingActionTracker.get_pending(chat_id, 55) == PENDING_TITLE_RENAME

    # AND deliver_text MUST deliver a welcome greeting with a ForceReply(selective=True) prompt
    context.bot.send_message.assert_awaited_once()
    call_kwargs = context.bot.send_message.call_args[1]
    assert call_kwargs["chat_id"] == chat_id
    assert call_kwargs["message_thread_id"] == thread_id
    assert "🏷️ Topik baru terdeteksi dengan judul default. Balas pesan ini untuk memberikan judul khusus untuk sesi topik ini." in call_kwargs["text"]
    assert isinstance(call_kwargs.get("reply_markup"), ForceReply)
    assert call_kwargs["reply_markup"].selective is True


@pytest.mark.asyncio
async def test_topic_created_handler_DESKTOP_01_authentic_name_not_interfered(
    tmp_db_path, monkeypatch
):
    """[DESKTOP-01] Authentic topic name does not trigger proactive rename or ForceReply."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = -1001234567890
    thread_id = 55
    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id,
        created_name="Authentication Service",
    )
    context.bot.edit_forum_topic = AsyncMock()

    PendingActionTracker.reset_default()

    await topics.topic_created_handler(update, context)

    # Database has authentic name
    record = await db.get_topic(chat_id, thread_id, db_path=tmp_db_path)
    assert record is not None
    assert record["topic_name"] == "Authentication Service"

    # edit_forum_topic NOT called
    context.bot.edit_forum_topic.assert_not_called()

    # No pending title rename registered
    assert PendingActionTracker.get_pending(chat_id, 55) is None

    # Normal greeting delivered without ForceReply
    context.bot.send_message.assert_awaited_once()
    call_kwargs = context.bot.send_message.call_args[1]
    assert "🏷️ Topik baru terdeteksi" not in call_kwargs["text"]
    assert call_kwargs.get("reply_markup") is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "api_error",
    [
        TelegramError("Bot lacks can_manage_topics"),
        TimedOut("Request timed out after 10s"),
        NetworkError("Failed to reach Telegram servers"),
    ],
)
async def test_topic_created_handler_ERR_DESKTOP_01_edit_forum_topic_exception_resilience(
    tmp_db_path, monkeypatch, caplog: pytest.LogCaptureFixture, api_error: Exception
):
    """[ERR-DESKTOP-01] Telegram API error during proactive edit_forum_topic is handled gracefully with error log without crashing."""
    import logging

    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = -1001234567890
    thread_id = 55
    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id,
        created_name="New Topic",
    )
    context.bot.edit_forum_topic = AsyncMock(side_effect=api_error)

    PendingActionTracker.reset_default()

    with caplog.at_level(logging.WARNING):
        # Handler MUST NOT crash
        await topics.topic_created_handler(update, context)

    expected_name = f"{config.PROJECT_DIR.name} (New Session)"
    record = await db.get_topic(chat_id, thread_id, db_path=tmp_db_path)
    assert record is not None
    assert record["topic_name"] == expected_name
    assert PendingActionTracker.get_pending(chat_id, 55) == PENDING_TITLE_RENAME
    context.bot.send_message.assert_awaited_once()
    send_kwargs = context.bot.send_message.call_args[1]
    assert isinstance(send_kwargs.get("reply_markup"), ForceReply)

    # A warning or error log MUST be recorded with failure details
    assert any(
        record.name == "agy-telemote.topics"
        and record.levelno >= logging.WARNING
        and "proactive desktop topic rename failed" in record.message.lower()
        and str(thread_id) in record.message
        for record in caplog.records
    )


setattr(test_topic_created_handler_DESKTOP_01_proactive_rename_and_forcereply, "DESKTOP-01", True)
setattr(test_topic_created_handler_DESKTOP_01_authentic_name_not_interfered, "DESKTOP-01", True)
setattr(test_topic_created_handler_ERR_DESKTOP_01_edit_forum_topic_exception_resilience, "DESKTOP-01", True)
setattr(test_topic_created_handler_ERR_DESKTOP_01_edit_forum_topic_exception_resilience, "ERR-DESKTOP-01", True)


@pytest.mark.parametrize(
    ("thread_id_val", "message_id_val"),
    [
        (None, 0),
        (None, -1),
        (None, None),
        (None, "invalid"),
        (None, True),
        (None, 12.34),
        (0, 0),
        (0, 100),
        (-1, 100),
        (True, 100),
    ],
)
@pytest.mark.asyncio
async def test_topic_created_handler_EDGE_RECON_02_invalid_thread_identifier_defense(
    thread_id_val, message_id_val, tmp_db_path, monkeypatch
):
    """[EDGE-RECON-02] Invalid or missing thread identifier is dropped immediately without DB queries or messages."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = -1001234567890
    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id_val,
        created_name="Test Topic",
    )
    update.message.message_thread_id = thread_id_val
    update.message.message_id = message_id_val

    with (
        patch("src.db.get_topic", new_callable=AsyncMock) as mock_get,
        patch("src.db.save_topic", new_callable=AsyncMock) as mock_save,
        patch("src.db.update_topic_name", new_callable=AsyncMock) as mock_update,
        patch("src.handlers.topics.deliver_text", new_callable=AsyncMock) as mock_deliver,
    ):
        await topics.topic_created_handler(update, context)

        mock_get.assert_not_called()
        mock_save.assert_not_called()
        mock_update.assert_not_called()
        mock_deliver.assert_not_called()
        context.bot.send_message.assert_not_called()
        context.bot.edit_forum_topic.assert_not_called()


setattr(
    test_topic_created_handler_EDGE_RECON_02_invalid_thread_identifier_defense,
    "EDGE-RECON-02",
    True,
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw_name",
    ["   ", "Topik Baru", "   \t\n  ", "  Topik Baru  "],
)
async def test_topic_created_handler_EDGE_DESKTOP_01_empty_or_whitespace_remediation(
    tmp_db_path, monkeypatch, raw_name
):
    """[EDGE-DESKTOP-01] Topic created with empty or whitespace title triggers remediation."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = -1001234567890
    thread_id = 55
    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id,
        created_name=raw_name,
    )
    context.bot.edit_forum_topic = AsyncMock()

    PendingActionTracker.reset_default()

    await topics.topic_created_handler(update, context)

    expected_name = f"{config.PROJECT_DIR.name} (New Session)"

    # THEN db.save_topic MUST be invoked with topic_name = f"{config.PROJECT_DIR.name} (New Session)"
    record = await db.get_topic(chat_id, thread_id, db_path=tmp_db_path)
    assert record is not None
    assert record["topic_name"] == expected_name

    # AND context.bot.edit_forum_topic MUST be called to synchronize the Telegram visual tab
    context.bot.edit_forum_topic.assert_awaited_once_with(chat_id, thread_id, name=expected_name)

    # AND PendingActionTracker.set_pending MUST register PENDING_TITLE_RENAME for the thread
    assert PendingActionTracker.get_pending(chat_id, thread_id) == PENDING_TITLE_RENAME

    # AND deliver_text MUST send the welcome greeting with ForceReply prompt
    context.bot.send_message.assert_awaited_once()
    call_kwargs = context.bot.send_message.call_args[1]
    assert call_kwargs["chat_id"] == chat_id
    assert call_kwargs["message_thread_id"] == thread_id
    assert "🏷️ Topik baru terdeteksi dengan judul default. Balas pesan ini untuk memberikan judul khusus untuk sesi topik ini." in call_kwargs["text"]
    assert isinstance(call_kwargs.get("reply_markup"), ForceReply)
    assert call_kwargs["reply_markup"].selective is True


setattr(
    test_topic_created_handler_EDGE_DESKTOP_01_empty_or_whitespace_remediation,
    "EDGE-DESKTOP-01",
    True,
)


@pytest.mark.asyncio
async def test_topic_created_handler_EDGE_NEWDIR_02_preserves_custom_workspace_path(
    tmp_db_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[EDGE-NEWDIR-02] Late-arriving forum_topic_created preserves custom workspace_path under Opportunistic Placeholder Reconciliation."""
    user_home = tmp_path / "home"
    ws_root = user_home / "agy-workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)
    backend_dir = ws_root / "backend"
    backend_dir.mkdir(parents=True, exist_ok=True)

    home_anchor = tmp_path / "default_anchor"
    home_anchor.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_anchor)
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    await db.init_db(tmp_db_path)

    chat_id = -1001234567890
    thread_id = 77

    # Part A: Pre-existing topic with authentic title registered via /new Feature X --dir backend
    await db.save_topic(
        chat_id=chat_id,
        thread_id=thread_id,
        topic_name="Feature X",
        workspace_path=str(backend_dir.resolve()),
        conversation_id=None,
        model=config.DEFAULT_MODEL,
        last_synced_step_index=0,
        db_path=tmp_db_path,
    )

    update, context = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id,
        created_name="Feature X",
    )

    with patch("src.handlers.topics.deliver_text", new_callable=AsyncMock) as mock_deliver:
        await topics.topic_created_handler(update, context)

        record = await db.get_topic(chat_id, thread_id, db_path=tmp_db_path)
        assert record is not None
        assert record["workspace_path"] == str(backend_dir.resolve())
        assert record["workspace_path"] != str(home_anchor.resolve())
        assert record["topic_name"] == "Feature X"
        assert record["conversation_id"] is None
        assert record["last_synced_step_index"] == 0

        mock_deliver.assert_not_called()
        context.bot.send_message.assert_not_called()

    # Part B: Opportunistic placeholder reconciliation preserves custom workspace_path
    thread_id_placeholder = 78
    await db.save_topic(
        chat_id=chat_id,
        thread_id=thread_id_placeholder,
        topic_name=f"Topic-{thread_id_placeholder}",
        workspace_path=str(backend_dir.resolve()),
        conversation_id=None,
        model=config.DEFAULT_MODEL,
        last_synced_step_index=0,
        db_path=tmp_db_path,
    )

    update_placeholder, context_placeholder = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id_placeholder,
        created_name="Feature Reconciled",
    )

    with patch("src.handlers.topics.deliver_text", new_callable=AsyncMock) as mock_deliver_placeholder:
        await topics.topic_created_handler(update_placeholder, context_placeholder)

        record = await db.get_topic(chat_id, thread_id_placeholder, db_path=tmp_db_path)
        assert record is not None
        assert record["topic_name"] == "Feature Reconciled"
        assert record["workspace_path"] == str(backend_dir.resolve())
        assert record["workspace_path"] != str(home_anchor.resolve())
        assert record["conversation_id"] is None
        assert record["last_synced_step_index"] == 0
        mock_deliver_placeholder.assert_not_called()
        context_placeholder.bot.send_message.assert_not_called()

    # Part C: Non-authentic name in forum_topic_created preserves placeholder and custom workspace_path
    thread_id_non_authentic = 79
    await db.save_topic(
        chat_id=chat_id,
        thread_id=thread_id_non_authentic,
        topic_name=f"Topic-{thread_id_non_authentic}",
        workspace_path=str(backend_dir.resolve()),
        conversation_id=None,
        model=config.DEFAULT_MODEL,
        last_synced_step_index=0,
        db_path=tmp_db_path,
    )

    update_non_authentic, context_non_authentic = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id_non_authentic,
        created_name="New Topic",
    )

    with patch("src.handlers.topics.deliver_text", new_callable=AsyncMock) as mock_deliver_na:
        await topics.topic_created_handler(update_non_authentic, context_non_authentic)

        record = await db.get_topic(chat_id, thread_id_non_authentic, db_path=tmp_db_path)
        assert record is not None
        assert record["topic_name"] == f"Topic-{thread_id_non_authentic}"
        assert record["workspace_path"] == str(backend_dir.resolve())
        assert record["workspace_path"] != str(home_anchor.resolve())
        mock_deliver_na.assert_not_called()
        context_non_authentic.bot.send_message.assert_not_called()

    # Part D: Default session name preserved alongside custom workspace_path
    thread_id_default_session = 80
    default_session_name = f"{backend_dir.name} (New Session)"
    await db.save_topic(
        chat_id=chat_id,
        thread_id=thread_id_default_session,
        topic_name=default_session_name,
        workspace_path=str(backend_dir.resolve()),
        conversation_id=None,
        model=config.DEFAULT_MODEL,
        last_synced_step_index=0,
        db_path=tmp_db_path,
    )

    update_ds, context_ds = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id_default_session,
        created_name=default_session_name,
    )

    with patch("src.handlers.topics.deliver_text", new_callable=AsyncMock) as mock_deliver_ds:
        await topics.topic_created_handler(update_ds, context_ds)

        record = await db.get_topic(chat_id, thread_id_default_session, db_path=tmp_db_path)
        assert record is not None
        assert record["topic_name"] == default_session_name
        assert record["workspace_path"] == str(backend_dir.resolve())
        assert record["workspace_path"] != str(home_anchor.resolve())
        mock_deliver_ds.assert_not_called()
        context_ds.bot.send_message.assert_not_called()

    # Part E: Existing conversation_id and step index preserved when forum_topic_created arrives late
    thread_id_active = 81
    await db.save_topic(
        chat_id=chat_id,
        thread_id=thread_id_active,
        topic_name="Active Custom Task",
        workspace_path=str(backend_dir.resolve()),
        conversation_id="conv-late-keep",
        model="gemini-2.5-pro",
        last_synced_step_index=9,
        db_path=tmp_db_path,
    )

    update_active, context_active = make_mock_topic_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=thread_id_active,
        created_name="Active Custom Task",
    )

    with patch("src.handlers.topics.deliver_text", new_callable=AsyncMock) as mock_deliver_active:
        await topics.topic_created_handler(update_active, context_active)

        record = await db.get_topic(chat_id, thread_id_active, db_path=tmp_db_path)
        assert record is not None
        assert record["topic_name"] == "Active Custom Task"
        assert record["workspace_path"] == str(backend_dir.resolve())
        assert record["conversation_id"] == "conv-late-keep"
        assert record["last_synced_step_index"] == 9
        mock_deliver_active.assert_not_called()
        context_active.bot.send_message.assert_not_called()


setattr(
    test_topic_created_handler_EDGE_NEWDIR_02_preserves_custom_workspace_path,
    "EDGE-NEWDIR-02",
    True,
)
setattr(
    test_topic_created_handler_EDGE_NEWDIR_02_preserves_custom_workspace_path,
    "EDGE_NEWDIR_02",
    True,
)

