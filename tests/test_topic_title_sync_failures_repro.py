import pytest
from unittest.mock import AsyncMock, MagicMock
from pathlib import Path
from telegram import Chat, Message, Update, User

from src import config, db
from src.handlers import commands
from src.intake import MessageIntake, PendingActionTracker, PENDING_TITLE_RENAME
from src.presentation import sync_topic_title
from tests.test_commands import make_mock_update


@pytest.mark.asyncio
async def test_new_handler_inline_message_text_fallback_when_args_empty(tmp_db_path, monkeypatch):
    """
    [SYMPTOM 1] When user runs `/new <title>` (e.g. `/new topic-01`) but context.args is empty,
    new_handler should parse the title from update.message.text rather than falling back to default name.
    """
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=0,
        text="/new topic-01",
        args=[],
    )
    mock_topic = MagicMock()
    mock_topic.message_thread_id = 101
    context.bot.create_forum_topic.return_value = mock_topic

    await commands.new_handler(update, context)

    # Currently FAILS: called with name='default (New Session)' because context.args is empty
    context.bot.create_forum_topic.assert_called_once_with(chat_id=777, name="topic-01")
    saved = await db.get_topic(777, 101, db_path=tmp_db_path)
    assert saved is not None
    assert saved["topic_name"] == "topic-01"


@pytest.mark.asyncio
async def test_new_handler_control_character_sanitization(tmp_db_path, monkeypatch):
    """
    [SYMPTOM 1] When user provides a title containing unprintable control characters,
    new_handler must sanitize them with regex (matching title_handler discipline)
    before calling create_forum_topic.
    """
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=0,
        text="/new topic\x00\x1f-01",
        args=["topic\x00\x1f-01"],
    )
    mock_topic = MagicMock()
    mock_topic.message_thread_id = 102
    context.bot.create_forum_topic.return_value = mock_topic

    await commands.new_handler(update, context)

    # Control characters \x00-\x1f should be replaced with space and normalized
    passed_name = context.bot.create_forum_topic.call_args[1]["name"]
    assert "\x00" not in passed_name
    assert "\x1f" not in passed_name
    assert passed_name == "topic -01"


@pytest.mark.asyncio
async def test_sync_topic_title_telegram_edit_false_returns_failure(tmp_db_path, monkeypatch):
    """
    [SYMPTOM 2] When bot.edit_forum_topic returns False (Telegram API failed to rename topic),
    sync_topic_title must NOT return success=True claiming the title was updated.
    """
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    await db.init_db(tmp_db_path)
    await db.save_topic(chat_id=777, thread_id=42, topic_name="Old Title", db_path=tmp_db_path)

    bot = AsyncMock()
    # Telegram API returned False (failed to rename forum topic)
    bot.edit_forum_topic = AsyncMock(return_value=False)

    result = await sync_topic_title(chat_id=777, thread_id=42, title="topic-02", bot=bot, db_path=tmp_db_path)

    # Currently FAILS: sync_topic_title ignores return value of edit_forum_topic and returns True
    assert result.success is False
    assert "failed" in result.message.lower() or "⚠️" in result.message


@pytest.mark.asyncio
async def test_intake_title_rename_reply_swallows_edit_false(tmp_path, monkeypatch):
    """
    [SYMPTOM 2] In handle_message, when user inputs new title in response to PENDING_TITLE_RENAME,
    if Telegram API edit_forum_topic returns False, the bot must NOT reply claiming success.
    """
    tmp_db = tmp_path / "test.db"
    monkeypatch.setattr(config, "DB_PATH", tmp_db)
    await db.init_db(tmp_db)
    await db.save_topic(chat_id=1001, thread_id=42, topic_name="Old Topic", db_path=tmp_db)

    tracker = PendingActionTracker()
    tracker.set_pending(1001, 42, PENDING_TITLE_RENAME)

    uploads_dir = tmp_path / "uploads"
    on_ingested = AsyncMock()
    intake = MessageIntake(
        uploads_dir=uploads_dir,
        on_ingested=on_ingested,
        action_tracker=tracker,
    )

    msg = MagicMock()
    msg.chat_id = 1001
    msg.message_thread_id = 42
    msg.message_id = 501
    msg.text = "topic-02"
    msg.caption = None
    msg.document = None
    msg.photo = None
    msg.voice = None
    msg.media_group_id = None
    msg.reply_text = AsyncMock()

    bot = MagicMock()
    # Telegram edit fails and returns False
    bot.edit_forum_topic = AsyncMock(return_value=False)

    await intake.handle_message(msg, bot=bot)

    # Currently FAILS: replies "🏷️ Topic title updated to topic-02" even though edit_forum_topic failed
    msg.reply_text.assert_awaited_once()
    reply = msg.reply_text.call_args[0][0]
    assert "🏷️ Topic title updated to topic-02" not in reply or "⚠️" in reply


@pytest.mark.asyncio
async def test_bot_post_init_attaches_has_topics_enabled(tmp_path, monkeypatch):
    """
    [SYMPTOM 1 / DM Threaded Mode] In 1-on-1 private chat, post_init must attach
    has_topics_enabled=True to application.bot when get_me() reports it, so new_handler
    recognizes threaded mode instead of falling back to flat DM.
    """
    tmp_db = tmp_path / "test.db"
    monkeypatch.setattr(config, "DB_PATH", tmp_db)
    monkeypatch.setattr(config, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "123456:dummytoken")

    from unittest.mock import patch
    from telegram.ext import ExtBot
    import src.bot

    app = src.bot.build_application("123456:dummytoken")
    bot_user = User(id=999, first_name="Bot", is_bot=True, username="testbot")
    object.__setattr__(bot_user, "has_topics_enabled", True)
    object.__setattr__(bot_user, "allows_users_to_create_topics", True)

    with patch.object(ExtBot, "get_me", new=AsyncMock(return_value=bot_user)), \
         patch.object(ExtBot, "set_my_commands", new=AsyncMock()):
        await src.bot.post_init(app)

    # Currently FAILS: post_init reads me.has_topics_enabled but never attaches it to app.bot
    assert getattr(app.bot, "has_topics_enabled", False) is True

