import asyncio
from datetime import datetime, timedelta, timezone
import httpx
import logging
from pathlib import Path
import sys
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from telegram import Chat, InlineKeyboardMarkup, Message, Update, User
from telegram.constants import ParseMode
from telegram.error import (
    BadRequest,
    Forbidden,
    NetworkError,
    RetryAfter,
    TelegramError,
    TimedOut,
)

from src import config, db, projects
from src.handlers import commands


def make_mock_update(user_id=123, chat_id=456, thread_id=0, text="/cmd", args=None):
    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=user_id)
    update.effective_chat = MagicMock(spec=Chat, id=chat_id)
    message = MagicMock(spec=Message)
    message.message_thread_id = thread_id
    message.text = text
    message.reply_text = AsyncMock()
    message.forum_topic_created = None
    message.forum_topic_edited = None
    message.forum_topic_closed = None
    message.reply_to_message = None
    update.message = message

    context = MagicMock()
    context.args = args or []
    context.bot = MagicMock()
    context.bot.send_message = AsyncMock()
    context.bot.create_forum_topic = AsyncMock()
    context.bot.edit_forum_topic = AsyncMock()
    context.bot.delete_forum_topic = AsyncMock()

    return update, context


@pytest.mark.asyncio
async def test_stub_create_handler(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    update, context = make_mock_update(user_id=123, text="/create my-proj", args=["my-proj"])
    await commands.create_handler(update, context)
    update.message.reply_text.assert_called_once()
    reply_text = update.message.reply_text.call_args[0][0]
    assert config.PROJECT_DIR.name in reply_text
    assert "Single-Project" in reply_text
    assert "/create" in reply_text


@pytest.mark.asyncio
async def test_stub_bind_handler(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", True)
    update, context = make_mock_update(user_id=123, text="/bind my-folder", args=["my-folder"])
    await commands.bind_handler(update, context)
    update.message.reply_text.assert_called_once()
    reply_text = update.message.reply_text.call_args[0][0]
    assert config.PROJECT_DIR.name in reply_text
    assert "Single-Project" in reply_text
    assert "/bind" in reply_text


@pytest.mark.asyncio
async def test_stub_list_handler(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    update, context = make_mock_update(user_id=123, text="/list")
    await commands.list_handler(update, context)
    update.message.reply_text.assert_called_once()
    reply_text = update.message.reply_text.call_args[0][0]
    assert config.PROJECT_DIR.name in reply_text
    assert "/status" in reply_text


@pytest.mark.asyncio
async def test_new_handler_custom_title(tmp_db_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123, chat_id=777, thread_id=0, text="/new Auth Feature", args=["Auth", "Feature"]
    )
    mock_topic = MagicMock()
    mock_topic.message_thread_id = 88
    context.bot.create_forum_topic.return_value = mock_topic

    await commands.new_handler(update, context)

    context.bot.create_forum_topic.assert_called_once_with(chat_id=777, name="Auth Feature")
    saved = await db.get_topic(777, 88, db_path=tmp_db_path)
    assert saved is not None
    assert saved["topic_name"] == "Auth Feature"
    assert saved["workspace_path"] == str(config.PROJECT_DIR)


@pytest.mark.asyncio
async def test_new_handler_default_title(tmp_db_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(user_id=123, chat_id=777, thread_id=0, text="/new", args=[])
    mock_topic = MagicMock()
    mock_topic.message_thread_id = 99
    context.bot.create_forum_topic.return_value = mock_topic

    await commands.new_handler(update, context)

    expected_title = f"{config.PROJECT_DIR.name} (New Session)"
    context.bot.create_forum_topic.assert_called_once_with(chat_id=777, name=expected_title)
    saved = await db.get_topic(777, 99, db_path=tmp_db_path)
    assert saved is not None
    assert saved["topic_name"] == expected_title
    assert saved["workspace_path"] == str(config.PROJECT_DIR)


@pytest.mark.asyncio
async def test_new_handler_fallback_on_create_failure(tmp_db_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(user_id=123, chat_id=777, thread_id=5, text="/new", args=[])
    context.bot.create_forum_topic.side_effect = Exception("Telegram API error")

    await commands.new_handler(update, context)

    saved = await db.get_topic(777, 5, db_path=tmp_db_path)
    assert saved is not None
    assert saved["workspace_path"] == str(config.PROJECT_DIR)
    update.message.reply_text.assert_called_once()


@pytest.mark.asyncio
async def test_new_handler_retry_after(tmp_db_path, monkeypatch):
    from datetime import timedelta
    from telegram.error import RetryAfter

    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(user_id=123, chat_id=777, thread_id=5, text="/new", args=[])
    context.bot.create_forum_topic.side_effect = RetryAfter(7)

    await commands.new_handler(update, context)

    update.message.reply_text.assert_called_once()
    reply = update.message.reply_text.call_args[0][0]
    assert "retry in 7s" in reply

    # Test RetryAfter with timedelta object via presentation.get_retry_delay
    update2, context2 = make_mock_update(
        user_id=123, chat_id=777, thread_id=5, text="/new", args=[]
    )
    context2.bot.create_forum_topic.side_effect = RetryAfter(timedelta(seconds=14))

    await commands.new_handler(update2, context2)

    update2.message.reply_text.assert_called_once()
    reply2 = update2.message.reply_text.call_args[0][0]
    assert "retry in 14s" in reply2


@pytest.mark.asyncio
async def test_status_handler(tmp_db_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        thread_id=42,
        chat_id=777,
        topic_name="Test-Topic",
        workspace_path=str(config.PROJECT_DIR),
        conversation_id="conv-abc-123",
        model="pro",
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(user_id=123, chat_id=777, thread_id=42, text="/status")
    await commands.status_handler(update, context)

    update.message.reply_text.assert_called_once()
    reply_text = update.message.reply_text.call_args[0][0]
    assert config.PROJECT_DIR.name in reply_text
    assert str(config.PROJECT_DIR) in reply_text
    assert "Topic ID: `42`" in reply_text
    assert "conv-abc-123" in reply_text
    assert "CPU Usage:" in reply_text
    assert "Memory:" in reply_text
    assert "Active Turns:" in reply_text
    assert "Queued Turns:" in reply_text
    assert "Topic Queue:" in reply_text
    assert "Active Agent Tasks:" not in reply_text
    assert "Queued Tasks:" not in reply_text
    assert "VPS & Voice Transcriber Status:" in reply_text
    assert "Voice Transcriber:" in reply_text
    assert "Whisper STT:" not in reply_text
    assert "STT Status" not in reply_text


@pytest.mark.asyncio
async def test_status_handler_markdown_bad_request_fallback(tmp_db_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(user_id=123, chat_id=777, thread_id=0, text="/status")
    update.message.reply_text.side_effect = [BadRequest("Can't parse entities"), AsyncMock()]

    await commands.status_handler(update, context)
    assert update.message.reply_text.call_count == 2


@pytest.mark.asyncio
async def test_clear_handler_auto_registers_project_dir(tmp_db_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(user_id=123, chat_id=777, thread_id=300, text="/clear")
    await commands.clear_handler(update, context)

    saved = await db.get_topic(777, 300, db_path=tmp_db_path)
    assert saved is not None
    assert saved["workspace_path"] == str(config.PROJECT_DIR)
    assert saved["conversation_id"] is None
    update.message.reply_text.assert_called_once()
    assert "Cleared" in update.message.reply_text.call_args[0][0]


@pytest.mark.asyncio
async def test_start_and_help_handlers(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    update, context = make_mock_update(user_id=123, text="/start")
    await commands.start_handler(update, context)
    start_reply = update.message.reply_text.call_args[0][0]
    assert config.PROJECT_DIR.name in start_reply
    assert "scratch" not in start_reply.lower()

    update2, context2 = make_mock_update(user_id=123, text="/help")
    await commands.help_handler(update2, context2)
    help_reply = update2.message.reply_text.call_args[0][0]
    assert config.PROJECT_DIR.name in help_reply
    assert "Single-Project" in help_reply
    assert "/create" not in help_reply
    assert "/bind" not in help_reply
    assert "/list" not in help_reply


@pytest.mark.asyncio
async def test_native_topic_created_handler(tmp_db_path, monkeypatch):
    from src.handlers import topics

    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    message = MagicMock(spec=Message)
    message.message_thread_id = 500
    forum_topic = MagicMock()
    forum_topic.name = "My Topic"
    message.forum_topic_created = forum_topic
    message.forum_topic_edited = None
    message.forum_topic_closed = None
    update.message = message

    context = MagicMock()
    context.bot.send_message = AsyncMock()

    await topics.topic_created_handler(update, context)

    saved = await db.get_topic(777, 500, db_path=tmp_db_path)
    assert saved is not None
    assert saved["topic_name"] == "My Topic"
    assert saved["workspace_path"] == str(config.PROJECT_DIR)
    context.bot.send_message.assert_called_once()


@pytest.mark.asyncio
async def test_message_router_fallback_topic_creation(tmp_db_path, monkeypatch):
    from src.handlers import messages

    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    message = MagicMock(spec=Message)
    message.message_thread_id = 600
    message.forum_topic_created = None
    message.forum_topic_edited = None
    message.forum_topic_closed = None
    message.voice = None
    message.text = "Hello world"
    message.document = None
    message.photo = None
    update.message = message

    context = MagicMock()
    context.bot.send_message = AsyncMock()

    with patch("src.tasks.topic_queue.dispatch", new=AsyncMock()):
        await messages.message_router(update, context)

    saved = await db.get_topic(777, 600, db_path=tmp_db_path)
    assert saved is not None
    assert saved["workspace_path"] == str(config.PROJECT_DIR)


@pytest.mark.asyncio
async def test_message_router_uploads_gitignore(tmp_db_path, tmp_path, monkeypatch):
    from src.handlers import messages

    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "test_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    message = MagicMock(spec=Message)
    message.message_thread_id = 700
    message.forum_topic_created = None
    message.forum_topic_edited = None
    message.forum_topic_closed = None
    message.voice = None
    message.text = None
    doc = MagicMock()
    doc.file_id = "doc123"
    doc.file_name = "test.txt"
    message.document = doc
    message.photo = None
    message.caption = "my caption"
    update.message = message

    mock_tg_file = MagicMock()
    mock_tg_file.download_to_drive = AsyncMock()
    context = MagicMock()
    context.bot.get_file = AsyncMock(return_value=mock_tg_file)
    context.bot.send_message = AsyncMock()

    with patch("src.tasks.topic_queue.dispatch", new=AsyncMock()):
        await messages.message_router(update, context)

    uploads_dir = config.UPLOADS_DIR
    assert uploads_dir.exists()
    gitignore_file = uploads_dir / ".gitignore"
    assert gitignore_file.exists()
    assert "*\n!.gitignore" in gitignore_file.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_new_handler_underscores_markdown_safety(tmp_db_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=0,
        text="/new feat_auth_oauth2",
        args=["feat_auth_oauth2"],
    )
    mock_topic = MagicMock()
    mock_topic.message_thread_id = 101
    context.bot.create_forum_topic.return_value = mock_topic

    await commands.new_handler(update, context)

    context.bot.send_message.assert_called_once()
    sent_text = context.bot.send_message.call_args[1]["text"]
    assert "<code>feat_auth_oauth2</code>" in sent_text
    assert f"<code>{config.PROJECT_DIR.name}</code>" in sent_text
    assert context.bot.send_message.call_args[1]["parse_mode"] == ParseMode.HTML


@pytest.mark.asyncio
async def test_status_handler_resilience_to_errors(tmp_db_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    monkeypatch.setattr(
        projects, "get_or_create_project_id", MagicMock(side_effect=RuntimeError("Disk failure"))
    )
    monkeypatch.setattr("psutil.disk_usage", MagicMock(side_effect=OSError("Drive unmounted")))

    update, context = make_mock_update(user_id=123, chat_id=777, thread_id=0, text="/status")
    await commands.status_handler(update, context)

    update.message.reply_text.assert_called_once()
    reply_text = update.message.reply_text.call_args[0][0]
    assert "unknown" in reply_text
    assert "0GB" in reply_text


@pytest.mark.asyncio
async def test_model_handler_unregistered_topic(tmp_db_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123, chat_id=777, thread_id=202, text="/model pro", args=["pro"]
    )
    await commands.model_handler(update, context)

    saved = await db.get_topic(777, 202, db_path=tmp_db_path)
    assert saved is not None
    assert saved["model"] == "gemini-3.8-flash"
    assert saved["workspace_path"] == str(config.PROJECT_DIR)


@pytest.mark.asyncio
async def test_model_callback_handler_unregistered_topic(tmp_db_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = "model_select:claude-sonnet-4-6"
    query.message = MagicMock(spec=Message)
    query.message.message_thread_id = 303
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock()
    update.callback_query = query
    context = MagicMock()

    await commands.model_callback_handler(update, context)

    saved = await db.get_topic(777, 303, db_path=tmp_db_path)
    assert saved is not None
    assert saved["model"] == "claude-sonnet-4-6"
    assert saved["workspace_path"] == str(config.PROJECT_DIR)


@pytest.mark.asyncio
async def test_delete_handler_with_underscores(tmp_db_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        thread_id=404,
        chat_id=777,
        topic_name="feat_payment_gateway",
        workspace_path=str(config.PROJECT_DIR),
        conversation_id=None,
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(user_id=123, chat_id=777, thread_id=404, text="/delete")
    await commands.delete_handler(update, context)

    # Confirmation prompt presented, topic not deleted yet
    saved = await db.get_topic(777, 404, db_path=tmp_db_path)
    assert saved is not None

    cb_update = MagicMock(spec=Update)
    cb_update.effective_user = MagicMock(spec=User, id=123)
    cb_update.effective_chat = MagicMock(spec=Chat, id=777)
    cb_query = MagicMock()
    cb_query.data = "delete_confirm:404"
    cb_query.message = MagicMock(spec=Message)
    cb_query.message.message_thread_id = 404
    cb_query.answer = AsyncMock()
    cb_update.callback_query = cb_query

    await commands.delete_callback_handler(cb_update, context)

    saved = await db.get_topic(777, 404, db_path=tmp_db_path)
    assert saved is None
    context.bot.send_message.assert_called_once()
    msg_text = context.bot.send_message.call_args[1]["text"]
    assert "<code>feat_payment_gateway</code>" in msg_text
    assert context.bot.send_message.call_args[1]["parse_mode"] == ParseMode.HTML


@pytest.mark.asyncio
async def test_message_router_voice_note_with_underscores(tmp_db_path, tmp_path, monkeypatch):
    from src.handlers import messages
    from src import stt

    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "voice_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    message = MagicMock(spec=Message)
    message.message_thread_id = 505
    message.forum_topic_created = None
    message.forum_topic_edited = None
    message.forum_topic_closed = None
    message.text = None
    message.document = None
    message.photo = None

    voice = MagicMock()
    voice.file_id = "vn123"
    message.voice = voice

    status_msg = MagicMock()
    status_msg.edit_text = AsyncMock(side_effect=[BadRequest("Can't parse entities"), AsyncMock()])
    message.reply_text = AsyncMock(return_value=status_msg)
    update.message = message

    mock_tg_file = MagicMock()
    mock_tg_file.download_to_drive = AsyncMock()
    context = MagicMock()
    context.bot.get_file = AsyncMock(return_value=mock_tg_file)
    context.bot.send_message = AsyncMock()

    monkeypatch.setattr(
        stt, "transcribe_audio", AsyncMock(return_value="check_file_syntax and test_run")
    )

    with patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await messages.message_router(update, context)
        mock_dispatch.assert_called_once()


@pytest.mark.asyncio
async def test_message_router_upload_path_traversal_blocked(tmp_db_path, tmp_path, monkeypatch):
    from src.handlers import messages

    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "traversal_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    message = MagicMock(spec=Message)
    message.message_thread_id = 606
    message.forum_topic_created = None
    message.forum_topic_edited = None
    message.forum_topic_closed = None
    message.text = None
    message.voice = None
    message.photo = None
    message.reply_text = AsyncMock()

    doc = MagicMock()
    doc.file_id = "doc_evil"
    doc.file_name = "../../../evil.sh"
    message.document = doc
    update.message = message

    # Note: Path("../../../evil.sh").name is "evil.sh", so to test target_path traversal:
    # We patch Path.resolve or uploads_dir to verify traversal check:
    mock_tg_file = MagicMock()
    context = MagicMock()
    context.bot.get_file = AsyncMock(return_value=mock_tg_file)

    with patch.object(Path, "is_relative_to", return_value=False):
        with patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
            await messages.message_router(update, context)
            mock_dispatch.assert_not_called()
            message.reply_text.assert_called_once_with("⚠️ Nama file tidak valid.")


def test_bot_setup_and_handlers():
    import src.bot

    app = src.bot.build_application("123456:dummytoken")
    assert len(app.handlers[0]) >= 8

    # Ensure create, bind, list are explicitly registered with correct handlers
    command_callbacks = {
        cmd: handler.callback
        for handler in app.handlers[0]
        if isinstance(handler, src.bot.CommandHandler)
        for cmd in handler.commands
    }
    assert {"create", "bind", "list"}.issubset(command_callbacks.keys())
    assert command_callbacks["create"] == commands.create_handler
    assert command_callbacks["bind"] == commands.bind_handler
    assert command_callbacks["list"] == commands.list_handler


@pytest.mark.asyncio
async def test_start_handler_displays_agent_identity(tmp_path, monkeypatch):
    """Verifies that start_handler renders agent name and archetype from SOUL.md."""
    soul_dir = tmp_path / ".agents" / "identity"
    soul_dir.mkdir(parents=True, exist_ok=True)
    (soul_dir / "SOUL.md").write_text(
        "# Identity & Archetype\nArchitecture Lead - Systems Specialist\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})

    update, context = make_mock_update(user_id=123, text="/start")
    await commands.start_handler(update, context)

    update.message.reply_text.assert_called_once()
    reply = update.message.reply_text.call_args[0][0]
    assert "Architecture Lead" in reply
    assert "Systems Specialist" in reply
    assert tmp_path.name in reply


@pytest.mark.asyncio
async def test_status_handler_displays_agent_profile_details(tmp_path, tmp_db_path, monkeypatch):
    """Verifies that status_handler includes Agent Profile and identity source."""
    soul_dir = tmp_path / ".agents" / "identity"
    soul_dir.mkdir(parents=True, exist_ok=True)
    (soul_dir / "SOUL.md").write_text(
        "# Identity & Archetype\nSecurity Auditor - Pentest Specialist\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(user_id=123, chat_id=777, thread_id=0, text="/status")
    await commands.status_handler(update, context)

    update.message.reply_text.assert_called_once()
    reply = update.message.reply_text.call_args[0][0]
    assert "Agent Profile:" in reply
    assert "Security Auditor" in reply
    assert "Pentest Specialist" in reply
    assert "soul" in reply


@pytest.mark.asyncio
async def test_model_handler_menu_keyboard_preservation(tmp_db_path, monkeypatch):
    """Verifies that model_handler passes reply_markup when opening the model menu."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123, chat_id=777, thread_id=10, text="/model", args=[]
    )
    await commands.model_handler(update, context)

    update.message.reply_text.assert_called_once()
    kwargs = update.message.reply_text.call_args[1]
    assert "reply_markup" in kwargs
    reply_markup = kwargs["reply_markup"]
    assert reply_markup is not None
    button_callbacks = [btn.callback_data for row in reply_markup.inline_keyboard for btn in row]
    assert "model_select:gemini-3.8-flash" in button_callbacks
    assert "model_select:claude-sonnet-4-6" in button_callbacks
    assert "model_select:claude-opus-4-6-thinking" in button_callbacks
    assert "model_select:gpt-oss-120b-medium" in button_callbacks


@pytest.mark.asyncio
async def test_model_handler_menu_keyboard_preservation_on_fallback(tmp_db_path, monkeypatch):
    """Verifies that safe_reply preserves reply_markup when falling back from Markdown to plain text."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123, chat_id=777, thread_id=10, text="/model", args=[]
    )
    update.message.reply_text.side_effect = [
        BadRequest("Can't parse entities in markdown"),
        AsyncMock(),
    ]

    await commands.model_handler(update, context)

    assert update.message.reply_text.call_count == 2
    first_call_kwargs = update.message.reply_text.call_args_list[0][1]
    second_call_kwargs = update.message.reply_text.call_args_list[1][1]

    assert first_call_kwargs.get("reply_markup") is not None
    assert second_call_kwargs.get("reply_markup") is not None
    assert second_call_kwargs.get("parse_mode") is None
    # Ensure same keyboard was preserved on fallback
    assert (
        first_call_kwargs["reply_markup"].inline_keyboard
        == second_call_kwargs["reply_markup"].inline_keyboard
    )


@pytest.mark.asyncio
async def test_model_handler_invalid_arg_displays_error(tmp_db_path, monkeypatch):
    """Verifies that an invalid model argument sends an error message listing valid options."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=10,
        text="/model invalid-model-name",
        args=["invalid-model-name"],
    )
    await commands.model_handler(update, context)

    update.message.reply_text.assert_called_once()
    reply_text = update.message.reply_text.call_args[0][0]
    assert "⚠️ Model `invalid-model-name` tidak valid" in reply_text
    assert "gemini-3.8-flash" in reply_text
    assert "claude-sonnet-4-6" in reply_text


@pytest.mark.asyncio
async def test_model_handler_arg_aliases(tmp_db_path, monkeypatch):
    """Verifies that model aliases (sonnet, opus, gpt, flash) correctly resolve to canonical models."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    cases = [
        ("sonnet", "claude-sonnet-4-6"),
        ("opus", "claude-opus-4-6-thinking"),
        ("gpt", "gpt-oss-120b-medium"),
        ("flash", "gemini-3.8-flash"),
    ]
    for idx, (alias, expected_canonical) in enumerate(cases, start=100):
        update, context = make_mock_update(
            user_id=123, chat_id=777, thread_id=idx, text=f"/model {alias}", args=[alias]
        )
        await commands.model_handler(update, context)
        saved = await db.get_topic(777, idx, db_path=tmp_db_path)
        assert saved is not None
        assert saved["model"] == expected_canonical


def test_no_redundant_badrequest_reply_wrappers_in_commands():
    """Audits src/handlers/commands.py AST to guarantee zero BadRequest wrappers or direct reply_text calls."""
    import ast

    commands_file = Path("src/handlers/commands.py")
    if not commands_file.is_file():
        commands_file = Path(__file__).resolve().parent.parent / "src" / "handlers" / "commands.py"
    tree = ast.parse(commands_file.read_text(encoding="utf-8"))

    # Assert no BadRequest imports
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                assert alias.name != "BadRequest", (
                    "BadRequest should not be imported in commands.py"
                )

    # Assert no try ... except BadRequest blocks
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler):
            if isinstance(node.type, ast.Name):
                assert node.type.id != "BadRequest", "try ... except BadRequest must be eliminated"

    # Assert no direct update.message.reply_text calls (all should use safe_reply)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "reply_text":
                pytest.fail(
                    "Direct message.reply_text call found in commands.py; must use safe_reply instead"
                )


@pytest.mark.asyncio
async def test_stop_handler_active_and_drained(monkeypatch):
    """Verifies stop_handler replies properly when both active Turn and queued Turn(s) are cancelled."""
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    update, context = make_mock_update(user_id=123, chat_id=777, thread_id=10, text="/stop")

    with (
        patch("src.tasks.topic_queue.is_active", return_value=True) as mock_is_active,
        patch("src.tasks.topic_queue.drain", new=AsyncMock(return_value=2)) as mock_drain,
    ):
        await commands.stop_handler(update, context)
        mock_is_active.assert_called_once_with(10, chat_id=777)
        mock_drain.assert_awaited_once_with(10, chat_id=777)
        reply = update.message.reply_text.call_args[0][0]
        assert "Active Turn and 2 queued Turn(s) cancelled!" in reply


@pytest.mark.asyncio
async def test_stop_handler_only_drained(monkeypatch):
    """Verifies stop_handler replies properly when only queued Turn(s) were drained."""
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    update, context = make_mock_update(user_id=123, chat_id=777, thread_id=10, text="/stop")

    with (
        patch("src.tasks.topic_queue.is_active", return_value=False) as mock_is_active,
        patch("src.tasks.topic_queue.drain", new=AsyncMock(return_value=3)) as mock_drain,
    ):
        await commands.stop_handler(update, context)
        mock_is_active.assert_called_once_with(10, chat_id=777)
        mock_drain.assert_awaited_once_with(10, chat_id=777)
        reply = update.message.reply_text.call_args[0][0]
        assert "3 queued Turn(s) cancelled." in reply


@pytest.mark.asyncio
async def test_stop_handler_only_active(monkeypatch):
    """Verifies stop_handler replies properly when an active Turn was stopped and queue was empty."""
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    update, context = make_mock_update(user_id=123, chat_id=777, thread_id=10, text="/stop")

    with (
        patch("src.tasks.topic_queue.is_active", return_value=True) as mock_is_active,
        patch("src.tasks.topic_queue.drain", new=AsyncMock(return_value=0)) as mock_drain,
    ):
        await commands.stop_handler(update, context)
        mock_is_active.assert_called_once_with(10, chat_id=777)
        mock_drain.assert_awaited_once_with(10, chat_id=777)
        reply = update.message.reply_text.call_args[0][0]
        assert "Active Turn stopped!" in reply


@pytest.mark.asyncio
async def test_stop_handler_idle(monkeypatch):
    """Verifies stop_handler replies properly when no active or queued Turn is found."""
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    update, context = make_mock_update(user_id=123, chat_id=777, thread_id=10, text="/stop")

    with (
        patch("src.tasks.topic_queue.is_active", return_value=False) as mock_is_active,
        patch("src.tasks.topic_queue.drain", new=AsyncMock(return_value=0)) as mock_drain,
    ):
        await commands.stop_handler(update, context)
        mock_is_active.assert_called_once_with(10, chat_id=777)
        mock_drain.assert_awaited_once_with(10, chat_id=777)
        reply = update.message.reply_text.call_args[0][0]
        assert "No active Turn is currently running." in reply


@pytest.mark.asyncio
async def test_clear_handler_awaits_drain(tmp_db_path, monkeypatch):
    """Verifies clear_handler awaits topic_queue.drain with chat_id."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(user_id=123, chat_id=777, thread_id=20, text="/clear")

    with patch("src.tasks.topic_queue.drain", new=AsyncMock(return_value=1)) as mock_drain:
        await commands.clear_handler(update, context)
        mock_drain.assert_awaited_once_with(20, chat_id=777)


@pytest.mark.asyncio
async def test_new_handler_retry_after_preserves_session(tmp_db_path, monkeypatch):
    """Verifies RetryAfter rate limiting notifies user and preserves active session without DB modifications."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    # Establish an active session in thread 12
    await db.save_topic(
        chat_id=777,
        thread_id=12,
        topic_name="Active Task",
        workspace_path=str(config.PROJECT_DIR),
        conversation_id="conv-preserved-retry",
        model="pro",
        last_synced_step_index=5,
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(
        user_id=123, chat_id=777, thread_id=12, text="/new Next Feature", args=["Next", "Feature"]
    )
    context.bot.create_forum_topic.side_effect = RetryAfter(5)

    await commands.new_handler(update, context)

    # User should be notified with rate limit message containing retry time
    update.message.reply_text.assert_called_once()
    reply = update.message.reply_text.call_args[0][0]
    assert "Telegram rate limit reached" in reply
    assert "5s" in reply

    # Existing session must be completely preserved
    saved = await db.get_topic(777, 12, db_path=tmp_db_path)
    assert saved is not None
    assert saved["conversation_id"] == "conv-preserved-retry"
    assert saved["last_synced_step_index"] == 5
    assert saved["topic_name"] == "Active Task"


@pytest.mark.asyncio
async def test_new_handler_timed_out_preserves_session(tmp_db_path, monkeypatch):
    """Verifies TimedOut network error notifies user and preserves active session."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=15,
        topic_name="Timeout Task",
        workspace_path=str(config.PROJECT_DIR),
        conversation_id="conv-preserved-timeout",
        model="flash",
        last_synced_step_index=3,
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(
        user_id=123, chat_id=777, thread_id=15, text="/new Timeout Test", args=["Timeout", "Test"]
    )
    context.bot.create_forum_topic.side_effect = TimedOut("Telegram timed out")

    await commands.new_handler(update, context)

    update.message.reply_text.assert_called_once()
    reply = update.message.reply_text.call_args[0][0]
    assert "Network timeout communicating with Telegram" in reply
    assert "Active Session preserved" in reply

    saved = await db.get_topic(777, 15, db_path=tmp_db_path)
    assert saved is not None
    assert saved["conversation_id"] == "conv-preserved-timeout"
    assert saved["last_synced_step_index"] == 3


@pytest.mark.asyncio
async def test_new_handler_network_error_preserves_session(tmp_db_path, monkeypatch):
    """Verifies NetworkError notifies user and preserves active session."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=16,
        topic_name="Net Task",
        workspace_path=str(config.PROJECT_DIR),
        conversation_id="conv-preserved-net",
        model="flash_lite",
        last_synced_step_index=1,
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(
        user_id=123, chat_id=777, thread_id=16, text="/new Net Test", args=["Net", "Test"]
    )
    context.bot.create_forum_topic.side_effect = NetworkError("Connection reset")

    await commands.new_handler(update, context)

    update.message.reply_text.assert_called_once()
    reply = update.message.reply_text.call_args[0][0]
    assert "Network timeout communicating with Telegram" in reply
    assert "Active Session preserved" in reply

    saved = await db.get_topic(777, 16, db_path=tmp_db_path)
    assert saved is not None
    assert saved["conversation_id"] == "conv-preserved-net"


@pytest.mark.asyncio
async def test_new_handler_title_sanitization_and_truncation(tmp_db_path, monkeypatch):
    """Verifies that multi-line titles and titles > 128 chars are cleaned and truncated."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    long_title = "Feature\nwith\nnewlines " + ("A" * 150)
    args = long_title.split()
    update, context = make_mock_update(
        user_id=123, chat_id=777, thread_id=0, text=f"/new {long_title}", args=args
    )
    mock_topic = MagicMock()
    mock_topic.message_thread_id = 999
    context.bot.create_forum_topic.return_value = mock_topic

    await commands.new_handler(update, context)

    context.bot.create_forum_topic.assert_called_once()
    passed_name = context.bot.create_forum_topic.call_args[1]["name"]
    assert len(passed_name) <= 128
    assert "\n" not in passed_name
    assert passed_name.startswith("Feature with newlines")


@pytest.mark.asyncio
async def test_new_handler_empty_whitespace_title_fallback(tmp_db_path, monkeypatch):
    """Verifies that empty or all-whitespace titles fallback to default project title."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123, chat_id=777, thread_id=0, text="/new    ", args=["   \n   "]
    )
    mock_topic = MagicMock()
    mock_topic.message_thread_id = 998
    context.bot.create_forum_topic.return_value = mock_topic

    await commands.new_handler(update, context)

    expected_default = f"{config.PROJECT_DIR.name} (New Session)"[:128]
    context.bot.create_forum_topic.assert_called_once_with(chat_id=777, name=expected_default)


@pytest.mark.asyncio
async def test_new_handler_flat_fallback_cancels_task_and_shows_botfather_tip(
    tmp_db_path, monkeypatch
):
    """Verifies that flat fallback drains active/queued Turns for (chat_id, origin_thread) and appends BotFather tip in private DM."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    # In private DM (chat_id > 0)
    update, context = make_mock_update(user_id=123, chat_id=888, thread_id=0, text="/new", args=[])
    context.bot.create_forum_topic.side_effect = BadRequest("Chat is not a forum")

    with patch("src.tasks.topic_queue.drain", new=AsyncMock(return_value=0)) as mock_drain:
        await commands.new_handler(update, context)
        mock_drain.assert_awaited_once_with(0, chat_id=888)

    # Session is reset in database
    saved = await db.get_topic(888, 0, db_path=tmp_db_path)
    assert saved is not None
    assert saved["conversation_id"] is None
    assert saved["last_synced_step_index"] == 0

    # Reply contains canonical Target Project and BotFather onboarding tip
    update.message.reply_text.assert_called_once()
    reply = update.message.reply_text.call_args[0][0]
    assert "Target Project" in reply
    assert "workspace" not in reply.lower()
    assert "@BotFather" in reply
    assert "Threaded Mode" in reply


@pytest.mark.asyncio
async def test_new_handler_flat_fallback_supergroup_omits_botfather_tip(tmp_db_path, monkeypatch):
    """Verifies that flat fallback in supergroup (chat_id < 0) drains Turn with chat_id but omits BotFather tip."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    # In supergroup (chat_id < 0)
    update, context = make_mock_update(
        user_id=123, chat_id=-1009876543, thread_id=0, text="/new", args=[]
    )
    context.bot.create_forum_topic.side_effect = Forbidden("Bot lacks rights")

    with patch("src.tasks.topic_queue.drain", new=AsyncMock(return_value=0)) as mock_drain:
        await commands.new_handler(update, context)
        mock_drain.assert_awaited_once_with(0, chat_id=-1009876543)

    update.message.reply_text.assert_called_once()
    reply = update.message.reply_text.call_args[0][0]
    assert "Target Project" in reply
    assert "@BotFather" not in reply


@pytest.mark.asyncio
async def test_delete_handler_thread_zero_private_dm(monkeypatch):
    """Verifies delete_handler on thread_id = 0 in private DM directs user to /clear and BotFather."""
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    update, context = make_mock_update(user_id=123, chat_id=777, thread_id=0, text="/delete")

    await commands.delete_handler(update, context)

    update.message.reply_text.assert_called_once()
    reply = update.message.reply_text.call_args[0][0]
    assert "Flat DM Session cannot be deleted" in reply
    assert "Use /clear to reset active Session trajectory" in reply
    assert "enable Threaded Mode in @BotFather" in reply


@pytest.mark.asyncio
async def test_delete_handler_thread_zero_supergroup(monkeypatch):
    """Verifies delete_handler on thread_id = 0 in supergroup directs user that General thread cannot be deleted."""
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    update, context = make_mock_update(
        user_id=123, chat_id=-1001234567, thread_id=0, text="/delete"
    )

    await commands.delete_handler(update, context)

    update.message.reply_text.assert_called_once()
    reply = update.message.reply_text.call_args[0][0]
    assert "General thread cannot be deleted" in reply


@pytest.mark.asyncio
async def test_new_handler_inherits_model_from_origin_thread_zero(tmp_db_path, monkeypatch):
    """Verifies /new executed from flat DM (thread_id=0) inherits custom configured model."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    # Save a custom model in thread 0
    await db.save_topic(
        chat_id=777,
        thread_id=0,
        topic_name="General",
        workspace_path=str(config.PROJECT_DIR),
        conversation_id="conv-flat-orig",
        model="pro",
        last_synced_step_index=2,
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(
        user_id=123, chat_id=777, thread_id=0, text="/new Inherit Test", args=["Inherit", "Test"]
    )
    mock_topic = MagicMock()
    mock_topic.message_thread_id = 77
    context.bot.create_forum_topic.return_value = mock_topic

    await commands.new_handler(update, context)

    # Saved topic must inherit 'pro' model, not default 'flash'
    saved = await db.get_topic(777, 77, db_path=tmp_db_path)
    assert saved is not None
    assert saved["model"] == "pro"


@pytest.mark.asyncio
async def test_new_handler_flat_fallback_cleans_old_conversation_and_preserves_model(
    tmp_db_path, monkeypatch
):
    """Verifies flat fallback /new cleans up old conversation and preserves custom model."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    # Save custom model and active conversation in thread 0
    await db.save_topic(
        chat_id=888,
        thread_id=0,
        topic_name="General",
        workspace_path=str(config.PROJECT_DIR),
        conversation_id="conv-to-delete",
        model="flash_lite",
        last_synced_step_index=4,
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(user_id=123, chat_id=888, thread_id=0, text="/new", args=[])
    context.bot.create_forum_topic.side_effect = BadRequest("Chat is not a forum")

    with (
        patch("src.agentapi.delete_conversation", new=AsyncMock()) as mock_del_conv,
        patch("src.tasks.topic_queue.drain", new=AsyncMock(return_value=0)) as mock_drain,
    ):
        await commands.new_handler(update, context)
        mock_del_conv.assert_awaited_once_with("conv-to-delete")
        mock_drain.assert_awaited_once_with(0, chat_id=888)

    saved = await db.get_topic(888, 0, db_path=tmp_db_path)
    assert saved is not None
    assert saved["conversation_id"] is None
    assert saved["last_synced_step_index"] == 0
    assert saved["model"] == "flash_lite"


@pytest.mark.asyncio
async def test_delete_handler_cancels_and_drains_tasks(tmp_db_path, monkeypatch):
    """Verifies /delete confirmation on thread_id > 0 drains active and pending Turns with chat_id."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=50,
        topic_name="Task to Delete",
        workspace_path=str(config.PROJECT_DIR),
        conversation_id="conv-to-del",
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(user_id=123, chat_id=777, thread_id=50, text="/delete")

    cb_update = MagicMock(spec=Update)
    cb_update.effective_user = MagicMock(spec=User, id=123)
    cb_update.effective_chat = MagicMock(spec=Chat, id=777)
    cb_query = MagicMock()
    cb_query.data = "delete_confirm:50"
    cb_query.message = MagicMock(spec=Message)
    cb_query.message.message_thread_id = 50
    cb_query.answer = AsyncMock()
    cb_update.callback_query = cb_query

    with (
        patch("src.tasks.topic_queue.drain", new=AsyncMock(return_value=2)) as mock_drain,
        patch("src.agentapi.delete_conversation", new=AsyncMock()) as mock_del,
    ):
        await commands.delete_handler(update, context)
        mock_drain.assert_not_called()
        mock_del.assert_not_called()

        await commands.delete_callback_handler(cb_update, context)
        mock_drain.assert_awaited_once_with(50, chat_id=777)
        mock_del.assert_awaited_once_with("conv-to-del")


@pytest.mark.asyncio
async def test_new_handler_retry_after_zero_or_float_rounds_safely(tmp_db_path, monkeypatch):
    """Verifies RetryAfter with small float interval renders safe >= 1s message."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(user_id=123, chat_id=777, thread_id=0, text="/new")
    context.bot.create_forum_topic.side_effect = RetryAfter(0.2)

    await commands.new_handler(update, context)

    update.message.reply_text.assert_called_once()
    reply = update.message.reply_text.call_args[0][0]
    assert "Telegram rate limit reached" in reply
    assert "1s" in reply


@pytest.mark.asyncio
async def test_status_handler_queries_topic_queue_counts(tmp_db_path, monkeypatch):
    """Verifies status_handler queries active and queued Turn counts from topic_queue."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(user_id=123, chat_id=777, thread_id=42, text="/status")
    with (
        patch("src.tasks.topic_queue.count", return_value=3) as mock_count,
        patch("src.tasks.topic_queue.queued_count", return_value=5) as mock_queued_count,
    ):
        await commands.status_handler(update, context)
        mock_count.assert_called_once()
        mock_queued_count.assert_called_once()
        reply = update.message.reply_text.call_args[0][0]
        assert "• Active Turns: `3` active" in reply
        assert "• Queued Turns: `5` waiting" in reply


def test_no_triplicated_isawaitable_cancel_boilerplate_in_commands():
    """Verifies inspect.isawaitable cancellation boilerplate is completely removed from src/handlers/commands.py."""
    commands_file = Path("src/handlers/commands.py")
    if not commands_file.is_file():
        commands_file = Path(__file__).resolve().parent.parent / "src" / "handlers" / "commands.py"
    src_text = commands_file.read_text(encoding="utf-8")
    assert "isawaitable" not in src_text
    assert "task_registry" not in src_text


@pytest.mark.asyncio
async def test_multi_user_flat_dm_commands_do_not_cross_cancel_or_drain(tmp_db_path, monkeypatch):
    """Verifies User A's /stop, /clear, and flat-fallback /new in flat DM (thread_id=0)
    do not cancel or drain User B's active or queued turns on thread_id=0.
    """
    import asyncio
    from src.intake import IngestedPrompt
    from src.tasks import TopicQueue
    from src.turn_runner import InMemoryProgressSink, TurnResult

    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {101, 202})
    await db.init_db(tmp_db_path)

    u1_started = asyncio.Event()
    u2_started = asyncio.Event()
    u2_release = asyncio.Event()

    class IsolationRunner:
        async def run_turn(self, prompt, session, sink, cwd, model):
            if session.chat_id == 101:
                u1_started.set()
                await asyncio.Event().wait()
            elif session.chat_id == 202:
                u2_started.set()
                await u2_release.wait()
            return TurnResult("c1", "ok", [], 1, False)

    isolated_registry = TopicQueue(
        max_concurrent=2,
        turn_runner=IsolationRunner(),
        sink_factory=lambda p, s, sm: InMemoryProgressSink(),
    )
    monkeypatch.setattr(commands, "topic_queue", isolated_registry)

    try:
        # User B (chat_id=202, thread_id=0) has 1 active turn and 1 queued turn
        await isolated_registry.dispatch(
            IngestedPrompt(chat_id=202, thread_id=0, user_message_id=21, prompt="u2-act", files=())
        )
        await asyncio.wait_for(u2_started.wait(), timeout=2.0)
        await isolated_registry.dispatch(
            IngestedPrompt(chat_id=202, thread_id=0, user_message_id=22, prompt="u2-q", files=())
        )

        # User A (chat_id=101, thread_id=0) has 1 active turn and 1 queued turn
        await isolated_registry.dispatch(
            IngestedPrompt(chat_id=101, thread_id=0, user_message_id=11, prompt="u1-act", files=())
        )
        await asyncio.wait_for(u1_started.wait(), timeout=2.0)
        await isolated_registry.dispatch(
            IngestedPrompt(chat_id=101, thread_id=0, user_message_id=12, prompt="u1-q", files=())
        )

        # 1. User A invokes /stop in flat DM (thread_id=0)
        upd_stop, ctx_stop = make_mock_update(user_id=101, chat_id=101, thread_id=0, text="/stop")
        await commands.stop_handler(upd_stop, ctx_stop)

        assert isolated_registry.is_active(0, chat_id=101) is False
        assert isolated_registry.queue_size(0, chat_id=101) == 0
        assert isolated_registry.is_active(0, chat_id=202) is True
        assert isolated_registry.queue_size(0, chat_id=202) == 1

        # 2. User A invokes /clear in flat DM (thread_id=0)
        upd_clear, ctx_clear = make_mock_update(
            user_id=101, chat_id=101, thread_id=0, text="/clear"
        )
        await commands.clear_handler(upd_clear, ctx_clear)

        assert isolated_registry.is_active(0, chat_id=202) is True
        assert isolated_registry.queue_size(0, chat_id=202) == 1

        # 3. User A invokes flat-fallback /new in flat DM (thread_id=0)
        upd_new, ctx_new = make_mock_update(user_id=101, chat_id=101, thread_id=0, text="/new")
        ctx_new.bot.create_forum_topic.side_effect = BadRequest("Not a forum")
        await commands.new_handler(upd_new, ctx_new)

        assert isolated_registry.is_active(0, chat_id=202) is True
        assert isolated_registry.queue_size(0, chat_id=202) == 1

        u2_release.set()
        await asyncio.wait_for(isolated_registry.join(0, chat_id=202), timeout=2.0)
    finally:
        await isolated_registry.cancel_all(timeout=1.0)


@pytest.mark.asyncio
async def test_new_handler_utf16_surrogate_emoji_bounding(tmp_db_path, monkeypatch):
    """Verifies that /new with 65+ surrogate-pair emojis truncates to 128 UTF-16 code units (64 emojis) without UnicodeDecodeError."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    emojis_65 = "🎉" * 65
    update, context = make_mock_update(
        user_id=123, chat_id=777, thread_id=0, text=f"/new {emojis_65}", args=[emojis_65]
    )
    mock_topic = MagicMock()
    mock_topic.message_thread_id = 99
    context.bot.create_forum_topic.return_value = mock_topic

    await commands.new_handler(update, context)

    context.bot.create_forum_topic.assert_called_once()
    passed_name = context.bot.create_forum_topic.call_args[1]["name"]
    assert passed_name == "🎉" * 64
    assert len(passed_name.encode("utf-16-le")) <= 256


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error_text",
    [
        "Topic_title_too_long",
        "Topic_name_invalid",
        "name is empty",
        "title is too long",
        "Topic title too long",
        "Topic title is invalid",
        "Topic name invalid",
        "Topic name is invalid",
        "Invalid topic title",
        "Invalid topic name",
        "Title is invalid",
        "Name is invalid",
        "Name is too long",
        "Title too long",
        "Topic_title_empty",
        "Topic name is empty",
        "NAME_INVALID",
        "NAME_EMPTY",
        "TITLE_INVALID",
        "TITLE_EMPTY",
        "Name invalid",
        "Name empty",
        "Name too long",
        "Title too long",
    ],
)
async def test_new_handler_badrequest_payload_error_preserves_session(
    tmp_db_path, monkeypatch, error_text
):
    """Verifies that BadRequest payload errors (title too long / invalid) preserve active Session in SQLite,
    notify user, and do not drain Turns or delete conversation.
    """
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    # Pre-populate active Session in thread 0
    await db.save_topic(
        chat_id=777,
        thread_id=0,
        topic_name="General",
        workspace_path=str(config.PROJECT_DIR),
        conversation_id="conv-preserved-777",
        model="flash",
        last_synced_step_index=5,
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(
        user_id=123, chat_id=777, thread_id=0, text="/new Bad Title", args=["Bad", "Title"]
    )
    context.bot.create_forum_topic.side_effect = BadRequest(error_text)

    with (
        patch("src.tasks.topic_queue.drain", new=AsyncMock()) as mock_drain,
        patch("src.agentapi.delete_conversation", new=AsyncMock()) as mock_del,
    ):
        await commands.new_handler(update, context)

        mock_drain.assert_not_called()
        mock_del.assert_not_called()

    # Verify user notified
    update.message.reply_text.assert_called_once()
    reply = update.message.reply_text.call_args[0][0]
    assert (
        "⚠️ Invalid topic title. Active Session preserved; please retry with a valid title." in reply
    )

    # Verify active Session preserved in SQLite
    topic_in_db = await db.get_topic(777, 0, db_path=tmp_db_path)
    assert topic_in_db is not None
    assert topic_in_db["conversation_id"] == "conv-preserved-777"
    assert topic_in_db["last_synced_step_index"] == 5


@pytest.mark.asyncio
async def test_new_handler_badrequest_capability_error_falls_back_to_flat_dm(
    tmp_db_path, monkeypatch
):
    """Verifies that BadRequest capability errors ('chat is not a forum', 'forum_closed') trigger flat DM fallback."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=0,
        topic_name="General",
        workspace_path=str(config.PROJECT_DIR),
        conversation_id="conv-old-777",
        model="flash",
        last_synced_step_index=5,
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(
        user_id=123, chat_id=777, thread_id=0, text="/new Fallback", args=["Fallback"]
    )
    context.bot.create_forum_topic.side_effect = BadRequest("Chat is not a forum")

    with (
        patch("src.tasks.topic_queue.drain", new=AsyncMock(return_value=0)) as mock_drain,
        patch("src.agentapi.delete_conversation", new=AsyncMock()) as mock_del,
    ):
        await commands.new_handler(update, context)

        mock_drain.assert_called_once()
        mock_del.assert_called_once_with("conv-old-777")

    # Verify flat session was reset (conversation_id cleared)
    topic_in_db = await db.get_topic(777, 0, db_path=tmp_db_path)
    assert topic_in_db is not None
    assert topic_in_db["conversation_id"] is None


@pytest.mark.asyncio
async def test_commands_canonical_terminology_in_replies(tmp_db_path, monkeypatch):
    """Verifies user-facing replies strictly use 'Session' and 'Voice Transcriber', never 'conversation history'."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    # 1. /help
    upd_help, ctx_help = make_mock_update(user_id=123, text="/help")
    await commands.help_handler(upd_help, ctx_help)
    help_text = upd_help.message.reply_text.call_args[0][0]
    assert "All Sessions here operate directly" in help_text
    assert "• `/clear` — Reset active Session trajectory in this topic (fresh start)" in help_text
    assert "All conversations" not in help_text
    assert "conversation history" not in help_text

    # 2. /clear
    upd_clear, ctx_clear = make_mock_update(user_id=123, chat_id=777, thread_id=10, text="/clear")
    await commands.clear_handler(upd_clear, ctx_clear)
    clear_text = upd_clear.message.reply_text.call_args[0][0]
    assert (
        "🧹 Cleared! Active Session trajectory in this topic has been reset. Ready for a fresh Session!"
        in clear_text
    )
    assert "conversation history" not in clear_text.lower()


@pytest.mark.asyncio
async def test_delete_handler_delivers_confirmation_via_deliver_text(tmp_db_path, monkeypatch):
    """Verifies that deletion delivers its summary message via deliver_text to thread_id=0."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        thread_id=404,
        chat_id=777,
        topic_name="feat_cleanup",
        workspace_path=str(config.PROJECT_DIR),
        conversation_id=None,
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(user_id=123, chat_id=777, thread_id=404, text="/delete")

    cb_update = MagicMock(spec=Update)
    cb_update.effective_user = MagicMock(spec=User, id=123)
    cb_update.effective_chat = MagicMock(spec=Chat, id=777)
    cb_query = MagicMock()
    cb_query.data = "delete_confirm:404"
    cb_query.message = MagicMock(spec=Message)
    cb_query.message.message_thread_id = 404
    cb_query.answer = AsyncMock()
    cb_update.callback_query = cb_query

    with patch("src.handlers.commands.deliver_text", new=AsyncMock()) as mock_deliver:
        await commands.delete_handler(update, context)
        mock_deliver.assert_not_called()

        await commands.delete_callback_handler(cb_update, context)
        mock_deliver.assert_awaited_once()
        call_args = mock_deliver.call_args[0]
        assert call_args[0] == context.bot
        assert call_args[1] == 777
        assert call_args[2] == 0
        assert "feat_cleanup" in call_args[3]
        assert "permanently deleted" in call_args[3]
        assert "active Session trajectory" in call_args[3]


def test_get_project_display_info(monkeypatch, tmp_path):
    """Verifies _get_project_display_info strips backticks from PROJECT_DIR name and path."""
    mock_dir = tmp_path / "project`test`"
    mock_dir.mkdir()
    monkeypatch.setattr(config, "PROJECT_DIR", mock_dir)
    name, path_str = commands._get_project_display_info()
    assert "`" not in name
    assert "`" not in path_str
    assert name == "projecttest"
    assert path_str == str(mock_dir).replace("`", "")


@pytest.mark.asyncio
async def test_status_handler_topic_queue_metrics_variations(tmp_db_path, monkeypatch):
    """Verifies status_handler surfaces topic queue metrics under Active Session across various states."""
    from src.tasks import TopicQueueStatus

    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    # 1. Active with 0 queued
    update1, context1 = make_mock_update(user_id=123, chat_id=777, thread_id=10, text="/status")
    with patch(
        "src.tasks.topic_queue.status",
        return_value=TopicQueueStatus(thread_id=10, is_active=True, queued_count=0),
    ) as mock_tq_status:
        await commands.status_handler(update1, context1)
        mock_tq_status.assert_called_once_with(10, chat_id=777)
        reply = update1.message.reply_text.call_args[0][0]
        assert "• Topic Queue: Executing Turn" in reply

    # 2. Active with 3 queued
    update2, context2 = make_mock_update(user_id=123, chat_id=777, thread_id=10, text="/status")
    with patch(
        "src.tasks.topic_queue.status",
        return_value=TopicQueueStatus(thread_id=10, is_active=True, queued_count=3),
    ):
        await commands.status_handler(update2, context2)
        reply = update2.message.reply_text.call_args[0][0]
        assert "• Topic Queue: Executing Turn (3 queued)" in reply

    # 3. Idle with 0 queued
    update3, context3 = make_mock_update(user_id=123, chat_id=777, thread_id=10, text="/status")
    with patch(
        "src.tasks.topic_queue.status",
        return_value=TopicQueueStatus(thread_id=10, is_active=False, queued_count=0),
    ):
        await commands.status_handler(update3, context3)
        reply = update3.message.reply_text.call_args[0][0]
        assert "• Topic Queue: Idle (0 queued)" in reply

    # 4. Idle with 2 queued
    update4, context4 = make_mock_update(user_id=123, chat_id=777, thread_id=10, text="/status")
    with patch(
        "src.tasks.topic_queue.status",
        return_value=TopicQueueStatus(thread_id=10, is_active=False, queued_count=2),
    ):
        await commands.status_handler(update4, context4)
        reply = update4.message.reply_text.call_args[0][0]
        assert "• Topic Queue: Idle (2 queued)" in reply


@pytest.mark.asyncio
async def test_title_inline_ttl_01_topic_title_sync(tmp_db_path, monkeypatch):
    """Scenario [TTL-01]: Topic Title Updated in SQLite Database and Telegram Forum Topic API."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=42,
        topic_name="Old Topic Title",
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/title Database Migration Task",
        args=["Database", "Migration", "Task"],
    )

    await commands.title_handler(update, context)

    topic = await db.get_topic(777, 42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["topic_name"] == "Database Migration Task"

    context.bot.edit_forum_topic.assert_called_once_with(777, 42, name="Database Migration Task")

    update.message.reply_text.assert_called_once()
    reply_text = update.message.reply_text.call_args[0][0]
    assert "Database Migration Task" in reply_text


@pytest.mark.asyncio
async def test_title_inline_rename_alias_ttl_01(tmp_db_path, monkeypatch):
    """Scenario [TTL-01] Alias: /rename Command Invocation with Inline Arguments."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=42,
        topic_name="Old Topic Title",
        effort="high",
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/rename Database Migration Task",
        args=["Database", "Migration", "Task"],
    )

    await commands.rename_handler(update, context)

    topic = await db.get_topic(777, 42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["topic_name"] == "Database Migration Task"
    assert topic["effort"] == "high"

    context.bot.edit_forum_topic.assert_called_once_with(777, 42, name="Database Migration Task")

    update.message.reply_text.assert_called_once()
    reply_text = update.message.reply_text.call_args[0][0]
    assert "Database Migration Task" in reply_text


@pytest.mark.asyncio
async def test_title_inline_no_args_array_fallback(tmp_db_path, monkeypatch):
    """Scenario [TTL-01] Fallback: Inline title parsed from message.text when context.args is empty."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=42,
        topic_name="Initial Topic",
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/title Text Only Title",
        args=[],
    )

    await commands.title_handler(update, context)

    topic = await db.get_topic(777, 42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["topic_name"] == "Text Only Title"
    context.bot.edit_forum_topic.assert_called_once_with(777, 42, name="Text Only Title")


test_title_handler_ttl_01_topic_title_sync = test_title_inline_ttl_01_topic_title_sync


@pytest.mark.asyncio
async def test_title_bare_ttl_02_registers_pending_action_and_force_reply(tmp_db_path, monkeypatch):
    """Scenario [TTL-02]: Empty Title Command Invocation Emits ForceReply Prompt and Registers PENDING_TITLE_RENAME."""
    import time
    from telegram import ForceReply
    from src.intake import PendingActionTracker, PENDING_TITLE_RENAME

    PendingActionTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=42,
        topic_name="Original Name",
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/title",
        args=[],
    )

    start_time = time.monotonic()
    await commands.title_handler(update, context)
    elapsed_ms = (time.monotonic() - start_time) * 1000.0

    assert elapsed_ms < 100.0, f"Execution took {elapsed_ms}ms, expected <100ms"

    update.message.reply_text.assert_called_once()
    reply_kwargs = update.message.reply_text.call_args[1]
    reply_markup = reply_kwargs.get("reply_markup")
    assert isinstance(reply_markup, ForceReply)
    assert reply_markup.selective is True
    reply_text = update.message.reply_text.call_args[0][0]
    assert "title" in reply_text.lower()

    assert PendingActionTracker.get_pending(777, 42) == PENDING_TITLE_RENAME

    topic = await db.get_topic(777, 42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["topic_name"] == "Original Name"

    context.bot.edit_forum_topic.assert_not_called()


@pytest.mark.asyncio
async def test_title_bare_action_tracker_ttl_expiration(tmp_db_path, monkeypatch):
    """Verify PendingActionTracker 5-minute TTL expiration for pending title rename."""
    from src.intake import PendingActionTracker, PENDING_TITLE_RENAME

    current_time = 1000.0
    tracker = PendingActionTracker(ttl=300.0, clock_fn=lambda: current_time)
    tracker.set_pending(777, 42, PENDING_TITLE_RENAME)
    assert tracker.get_pending(777, 42) == PENDING_TITLE_RENAME

    current_time = 1299.0
    assert tracker.get_pending(777, 42) == PENDING_TITLE_RENAME

    current_time = 1300.1
    assert tracker.get_pending(777, 42) is None


@pytest.mark.asyncio
async def test_title_bare_injected_action_tracker_and_zero_chat_guard(tmp_db_path, monkeypatch):
    """Verify title_handler respects context-injected action_tracker and guards against missing chat."""
    from telegram import ForceReply
    from src.intake import PendingActionTracker, PENDING_TITLE_RENAME

    PendingActionTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    custom_tracker = PendingActionTracker(ttl=60.0)
    update, context = make_mock_update(
        user_id=123,
        chat_id=888,
        thread_id=55,
        text="/title",
        args=[],
    )
    context.bot_data = {"action_tracker": custom_tracker}

    await commands.title_handler(update, context)

    assert custom_tracker.get_pending(888, 55) == PENDING_TITLE_RENAME
    assert PendingActionTracker.get_pending(888, 55) is None
    reply_markup = update.message.reply_text.call_args[1].get("reply_markup")
    assert isinstance(reply_markup, ForceReply)

    # Missing/zero chat ID guard
    update_no_chat, context_no_chat = make_mock_update(
        user_id=123,
        chat_id=0,
        thread_id=55,
        text="/title",
        args=[],
    )
    update_no_chat.effective_chat = None
    await commands.title_handler(update_no_chat, context_no_chat)
    assert custom_tracker.get_pending(0, 55) is None
    assert PendingActionTracker.get_pending(0, 55) is None


test_title_handler_ttl_02_empty_arguments_emits_force_reply = (
    test_title_bare_ttl_02_registers_pending_action_and_force_reply
)
setattr(test_title_handler_ttl_01_topic_title_sync, "TTL-01", True)
setattr(test_title_inline_ttl_01_topic_title_sync, "TTL-01", True)
setattr(test_title_inline_rename_alias_ttl_01, "TTL-01", True)
setattr(test_title_inline_no_args_array_fallback, "TTL-01", True)
setattr(test_title_bare_ttl_02_registers_pending_action_and_force_reply, "TTL-02", True)
setattr(test_title_handler_ttl_02_empty_arguments_emits_force_reply, "TTL-02", True)


@pytest.mark.asyncio
async def test_title_inline_ttl_03_title_truncation_and_control_character_sanitization(
    tmp_db_path, monkeypatch
):
    """Scenario [TTL-03]: Title Truncation and Control Character Sanitization Under 128 Characters."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=42,
        topic_name="Initial Topic",
        db_path=tmp_db_path,
    )

    raw_title = "Feature\nwith\nnewlines\x00\x08and\tcontrol\x1fchars   " + ("A" * 150)
    args = raw_title.split()
    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text=f"/title {raw_title}",
        args=args,
    )

    await commands.title_handler(update, context)

    context.bot.edit_forum_topic.assert_called_once()
    passed_name = context.bot.edit_forum_topic.call_args[1]["name"]

    assert len(passed_name) <= 128
    assert "\n" not in passed_name
    assert "\r" not in passed_name
    assert "\t" not in passed_name
    assert "\x00" not in passed_name
    assert "\x08" not in passed_name
    assert "\x1f" not in passed_name
    assert "  " not in passed_name
    assert passed_name.startswith("Feature with newlines and control chars")

    topic = await db.get_topic(777, 42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["topic_name"] == passed_name

    update.message.reply_text.assert_called_once()
    reply_text = update.message.reply_text.call_args[0][0]
    assert passed_name in reply_text


@pytest.mark.asyncio
async def test_title_inline_ttl_03_without_args_array(tmp_db_path, monkeypatch):
    """Scenario [TTL-03] Fallback: Title Truncation and Sanitization with empty args."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=42,
        topic_name="Initial Topic",
        db_path=tmp_db_path,
    )

    raw_title = "Feature\nwith\nnewlines\x00\x08and\tcontrol\x1fchars   " + ("B" * 150)
    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text=f"/title {raw_title}",
        args=[],
    )

    await commands.title_handler(update, context)

    context.bot.edit_forum_topic.assert_called_once()
    passed_name = context.bot.edit_forum_topic.call_args[1]["name"]

    assert len(passed_name) <= 128
    assert "\n" not in passed_name
    assert "\r" not in passed_name
    assert "\t" not in passed_name
    assert "\x00" not in passed_name
    assert "\x08" not in passed_name
    assert "\x1f" not in passed_name
    assert "  " not in passed_name
    assert passed_name.startswith("Feature with newlines and control chars")

    topic = await db.get_topic(777, 42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["topic_name"] == passed_name


test_title_handler_ttl_03_title_truncation_and_control_character_sanitization = (
    test_title_inline_ttl_03_title_truncation_and_control_character_sanitization
)


@pytest.mark.asyncio
async def test_title_handler_edge_05_general_thread_title_rename_updates_database(
    tmp_db_path, monkeypatch
):
    """Scenario [EDGE-05]: General Thread Title Rename Updates Database With Telegram Fallback."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=0,
        topic_name="Initial General Title",
        conversation_id="conv-general-0",
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=0,
        text="/title Main Project Hub",
        args=["Main", "Project", "Hub"],
    )

    await commands.title_handler(update, context)

    topic = await db.get_topic(777, 0, db_path=tmp_db_path)
    assert topic is not None
    assert topic["topic_name"] == "Main Project Hub"
    assert topic["conversation_id"] == "conv-general-0"

    context.bot.edit_forum_topic.assert_not_called()

    update.message.reply_text.assert_called_once()
    reply_text = update.message.reply_text.call_args[0][0]
    assert "Main Project Hub" in reply_text


@pytest.mark.asyncio
async def test_title_handler_general_thread_zero_with_topics_enabled_warns_user(
    tmp_db_path, monkeypatch
):
    """When topics are enabled, running /title in thread_id=0 warns the user instead of false success."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=0,
        text="/title My Renamed Topic",
        args=["My", "Renamed", "Topic"],
    )
    context.bot.has_topics_enabled = True

    await commands.title_handler(update, context)

    update.message.reply_text.assert_called_once()
    reply_text = update.message.reply_text.call_args[0][0]
    assert (
        "General / Root topic cannot be renamed" in reply_text
        or "tidak dapat diubah namanya" in reply_text
    )
    context.bot.edit_forum_topic.assert_not_called()


setattr(
    test_title_handler_ttl_03_title_truncation_and_control_character_sanitization, "TTL-03", True
)
setattr(
    test_title_inline_ttl_03_title_truncation_and_control_character_sanitization, "TTL-03", True
)
setattr(test_title_inline_ttl_03_without_args_array, "TTL-03", True)
setattr(test_title_handler_edge_05_general_thread_title_rename_updates_database, "EDGE-05", True)


@pytest.mark.asyncio
async def test_title_handler_edge_11_astral_emoji_truncation_dispatched(tmp_db_path, monkeypatch):
    """Scenario [EDGE-11]: Title Composed of Astral Multi-Byte Emojis Safely Truncated at UTF-16 Boundary and Dispatched."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=42,
        topic_name="Initial Topic Name",
        db_path=tmp_db_path,
    )

    astral_title = "🎉" * 70
    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text=f"/title {astral_title}",
        args=[astral_title],
    )

    await commands.title_handler(update, context)

    expected_title = "🎉" * 64
    context.bot.edit_forum_topic.assert_called_once_with(777, 42, name=expected_title)

    topic = await db.get_topic(777, 42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["topic_name"] == expected_title

    update.message.reply_text.assert_called_once()
    reply_text = update.message.reply_text.call_args[0][0]
    assert expected_title in reply_text


@pytest.mark.asyncio
async def test_title_bare_edge_12_whitespace_tabs_fallback_force_reply(tmp_db_path, monkeypatch):
    """Scenario [EDGE-12]: Whitespace-Only Title Argument Reverts to ForceReply Interface."""
    from telegram import ForceReply
    from src.intake import PendingActionTracker, PENDING_TITLE_RENAME

    PendingActionTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=42,
        topic_name="Persisted Topic Name",
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/title      \t   \t   ",
        args=[],
    )

    await commands.title_handler(update, context)

    update.message.reply_text.assert_called_once()
    reply_kwargs = update.message.reply_text.call_args[1]
    reply_markup = reply_kwargs.get("reply_markup")
    assert isinstance(reply_markup, ForceReply)
    assert reply_markup.selective is True
    reply_text = update.message.reply_text.call_args[0][0]
    assert "Please provide a new title for this topic:" in reply_text
    assert PendingActionTracker.get_pending(777, 42) == PENDING_TITLE_RENAME

    topic = await db.get_topic(777, 42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["topic_name"] == "Persisted Topic Name"

    context.bot.edit_forum_topic.assert_not_called()

    PendingActionTracker.clear_pending(777, 42)
    assert PendingActionTracker.get_pending(777, 42) is None

    update2, context2 = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/title \t   ",
        args=["\t", "   "],
    )
    await commands.title_handler(update2, context2)
    reply_markup2 = update2.message.reply_text.call_args[1].get("reply_markup")
    assert isinstance(reply_markup2, ForceReply)
    assert PendingActionTracker.get_pending(777, 42) == PENDING_TITLE_RENAME
    context2.bot.edit_forum_topic.assert_not_called()


test_title_handler_edge_12_whitespace_tabs_fallback_force_reply = (
    test_title_bare_edge_12_whitespace_tabs_fallback_force_reply
)
setattr(test_title_handler_edge_11_astral_emoji_truncation_dispatched, "EDGE-11", True)
setattr(test_title_bare_edge_12_whitespace_tabs_fallback_force_reply, "EDGE-12", True)
setattr(test_title_handler_edge_12_whitespace_tabs_fallback_force_reply, "EDGE-12", True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error_cls,error_args",
    [
        (Forbidden, ("Bot lacks can_manage_topics permission",)),
        (BadRequest, ("Not enough rights to manage topics",)),
    ],
)
async def test_title_permissions_err_04_handled_gracefully(
    error_cls, error_args, tmp_db_path, monkeypatch
):
    """Scenario [ERR-04]: Telegram API Forbidden or BadRequest During Topic Edit Handled Gracefully."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=42,
        topic_name="Original Name",
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/title New Restricted Title",
        args=["New", "Restricted", "Title"],
    )
    context.bot.edit_forum_topic.side_effect = error_cls(*error_args)

    with patch("src.config.logger.warning") as mock_warning:
        await commands.title_handler(update, context)
        mock_warning.assert_called_once()

    context.bot.edit_forum_topic.assert_awaited_once_with(777, 42, name="New Restricted Title")

    topic = await db.get_topic(777, 42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["topic_name"] == "New Restricted Title"

    update.message.reply_text.assert_called_once()
    reply_text = update.message.reply_text.call_args[0][0]
    assert "New Restricted Title" in reply_text
    assert "tab renaming failed due to permissions" in reply_text.lower()


@pytest.mark.asyncio
async def test_title_permissions_err_04_new_topic_sqlite_created(tmp_db_path, monkeypatch):
    """Scenario [ERR-04]: Permission error when topic row does not pre-exist in database still creates SQLite state."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=55,
        text="/title Fresh Topic Without Preexisting Row",
        args=["Fresh", "Topic", "Without", "Preexisting", "Row"],
    )
    context.bot.edit_forum_topic.side_effect = Forbidden("Bot lacks can_manage_topics permission")

    with patch("src.config.logger.warning") as mock_warning:
        await commands.title_handler(update, context)
        mock_warning.assert_called_once()

    context.bot.edit_forum_topic.assert_awaited_once_with(
        777, 55, name="Fresh Topic Without Preexisting Row"
    )

    topic = await db.get_topic(777, 55, db_path=tmp_db_path)
    assert topic is not None
    assert topic["topic_name"] == "Fresh Topic Without Preexisting Row"
    assert topic["model"] == config.DEFAULT_MODEL

    update.message.reply_text.assert_called_once()
    reply_text = update.message.reply_text.call_args[0][0]
    assert "Fresh Topic Without Preexisting Row" in reply_text
    assert "permission" in reply_text.lower()


@pytest.mark.asyncio
async def test_title_permissions_err_04_base_telegram_error(tmp_db_path, monkeypatch):
    """Scenario [ERR-04]: Base TelegramError during topic rename caught and updates local SQLite."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)
    await db.save_topic(chat_id=777, thread_id=42, topic_name="Original Name", db_path=tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/title Base Telegram Error Test",
        args=["Base", "Telegram", "Error", "Test"],
    )
    context.bot.edit_forum_topic.side_effect = TelegramError(
        "Forbidden: bot lacks can_manage_topics"
    )

    with patch("src.config.logger.warning") as mock_warning:
        await commands.title_handler(update, context)
        mock_warning.assert_called_once()

    context.bot.edit_forum_topic.assert_awaited_once_with(777, 42, name="Base Telegram Error Test")

    topic = await db.get_topic(777, 42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["topic_name"] == "Base Telegram Error Test"

    update.message.reply_text.assert_called_once()
    reply_text = update.message.reply_text.call_args[0][0]
    assert "Base Telegram Error Test" in reply_text
    assert "permission" in reply_text.lower()


@pytest.mark.asyncio
async def test_title_permissions_concurrent_duplicate_reply_edge_title_concurrent(
    tmp_db_path, monkeypatch
):
    """Scenario [EDGE-TITLE-CONCURRENT]: Concurrent duplicate replies consume pending title state idempotently."""
    from src.intake import MessageIntake, PendingActionTracker, PENDING_TITLE_RENAME

    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)
    await db.save_topic(
        chat_id=1001, thread_id=42, topic_name="Original Topic Title", db_path=tmp_db_path
    )

    tracker = PendingActionTracker()
    tracker.set_pending(1001, 42, PENDING_TITLE_RENAME)
    assert tracker.get_pending(1001, 42) == PENDING_TITLE_RENAME

    on_ingested = AsyncMock()
    intake = MessageIntake(
        uploads_dir=tmp_db_path.parent / "uploads",
        on_ingested=on_ingested,
        action_tracker=tracker,
    )

    msg1 = MagicMock()
    msg1.from_user = MagicMock(id=123)
    msg1.chat_id = 1001
    msg1.message_thread_id = 42
    msg1.message_id = 911
    msg1.text = "First Reply Title"
    msg1.caption = None
    msg1.document = None
    msg1.photo = None
    msg1.voice = None
    msg1.media_group_id = None
    msg1.reply_text = AsyncMock()

    msg2 = MagicMock()
    msg2.from_user = MagicMock(id=123)
    msg2.chat_id = 1001
    msg2.message_thread_id = 42
    msg2.message_id = 912
    msg2.text = "Second Reply Title"
    msg2.caption = None
    msg2.document = None
    msg2.photo = None
    msg2.voice = None
    msg2.media_group_id = None
    msg2.reply_text = AsyncMock()

    bot = MagicMock()
    bot.edit_forum_topic = AsyncMock()

    with patch.object(tracker, "consume_pending", wraps=tracker.consume_pending) as mock_consume:
        await asyncio.gather(
            intake.handle_message(msg1, bot=bot),
            intake.handle_message(msg2, bot=bot),
        )
        mock_consume.assert_called()

    assert tracker.get_pending(1001, 42) is None
    bot.edit_forum_topic.assert_awaited_once_with(1001, 42, name="First Reply Title")

    topic = await db.get_topic(1001, 42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["topic_name"] == "First Reply Title"

    on_ingested.assert_called_once()
    ingested_arg = on_ingested.call_args[0][0]
    assert "Second Reply Title" in ingested_arg.prompt


@pytest.mark.asyncio
async def test_title_permissions_err_04_preserves_effort_and_existing_metadata(
    tmp_db_path, monkeypatch
):
    """Scenario [ERR-04]: Permission error retains all existing topic attributes and effort settings in SQLite."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)
    await db.save_topic(
        chat_id=777,
        thread_id=42,
        topic_name="Original Name",
        workspace_path="/workspace/project",
        conversation_id="conv-12345",
        model="claude-3-opus",
        last_synced_step_index=7,
        effort="high",
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/title Updated Name Forbidden",
        args=["Updated", "Name", "Forbidden"],
    )
    context.bot.edit_forum_topic.side_effect = Forbidden("Bot lacks can_manage_topics permission")

    with patch("src.config.logger.warning") as mock_warning:
        await commands.title_handler(update, context)
        mock_warning.assert_called_once()

    context.bot.edit_forum_topic.assert_awaited_once_with(777, 42, name="Updated Name Forbidden")

    topic = await db.get_topic(777, 42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["topic_name"] == "Updated Name Forbidden"
    assert topic["effort"] == "high"
    assert topic["model"] == "claude-3-opus"
    assert topic["workspace_path"] == "/workspace/project"
    assert topic["conversation_id"] == "conv-12345"
    assert topic["last_synced_step_index"] == 7

    update.message.reply_text.assert_called_once()
    reply_text = update.message.reply_text.call_args[0][0]
    assert "Updated Name Forbidden" in reply_text
    assert "permission" in reply_text.lower()


test_title_handler_err_04_permissions_handled_gracefully = (
    test_title_permissions_err_04_handled_gracefully
)
test_title_handler_err_04_permissions_new_topic_sqlite_created = (
    test_title_permissions_err_04_new_topic_sqlite_created
)
setattr(test_title_permissions_err_04_handled_gracefully, "ERR-04", True)
setattr(test_title_permissions_err_04_new_topic_sqlite_created, "ERR-04", True)
setattr(test_title_permissions_err_04_base_telegram_error, "ERR-04", True)
setattr(test_title_permissions_err_04_preserves_effort_and_existing_metadata, "ERR-04", True)
setattr(
    test_title_permissions_concurrent_duplicate_reply_edge_title_concurrent,
    "EDGE-TITLE-CONCURRENT",
    True,
)


@pytest.mark.asyncio
async def test_title_rate_limit_or_timeout_err_11_rate_limit_retry_after_handled_gracefully(
    tmp_db_path, monkeypatch
):
    """Scenario [ERR-11]: Telegram API Rate Limiting RetryAfter During Topic Rename Handled Gracefully."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=42,
        topic_name="Original Name",
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/title Rapid Update",
        args=["Rapid", "Update"],
    )
    context.bot.edit_forum_topic.side_effect = RetryAfter(15)

    with patch("src.config.logger.warning") as mock_warning:
        await commands.title_handler(update, context)
        mock_warning.assert_called_once()

    context.bot.edit_forum_topic.assert_awaited_once_with(777, 42, name="Rapid Update")

    topic = await db.get_topic(777, 42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["topic_name"] == "Rapid Update"

    update.message.reply_text.assert_called_once()
    reply_text = update.message.reply_text.call_args[0][0]
    assert "15" in reply_text
    assert "rate limit" in reply_text.lower()


@pytest.mark.asyncio
async def test_title_rate_limit_or_timeout_err_11_rate_limit_float_delay_and_backtick_sanitization(
    tmp_db_path, monkeypatch
):
    """Scenario [ERR-11]: Floating rate limit delay rounds up and markdown backticks are stripped in advisory."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=42,
        topic_name="Prior Name",
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/title Feature `Kernel` Hotfix",
        args=["Feature", "`Kernel`", "Hotfix"],
    )
    context.bot.edit_forum_topic.side_effect = RetryAfter(15.2)

    with patch("src.config.logger.warning") as mock_warning:
        await commands.title_handler(update, context)
        mock_warning.assert_called_once()
        warning_msg = mock_warning.call_args[0][0] % mock_warning.call_args[0][1:]
        assert "16s" in warning_msg

    context.bot.edit_forum_topic.assert_awaited_once_with(777, 42, name="Feature `Kernel` Hotfix")

    topic = await db.get_topic(777, 42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["topic_name"] == "Feature `Kernel` Hotfix"

    update.message.reply_text.assert_called_once()
    reply_text = update.message.reply_text.call_args[0][0]
    assert "16s" in reply_text
    assert "`Feature Kernel Hotfix`" in reply_text
    assert "rate limit" in reply_text.lower()


@pytest.mark.asyncio
async def test_title_rate_limit_or_timeout_err_11_new_topic_sqlite_created(
    tmp_db_path, monkeypatch
):
    """Scenario [ERR-11]: New topic row created in SQLite even when RetryAfter is raised."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=55,
        text="/title Brand New Topic",
        args=["Brand", "New", "Topic"],
    )
    context.bot.edit_forum_topic.side_effect = RetryAfter(20)

    with patch("src.config.logger.warning") as mock_warning:
        await commands.title_handler(update, context)
        mock_warning.assert_called_once()

    topic = await db.get_topic(777, 55, db_path=tmp_db_path)
    assert topic is not None
    assert topic["topic_name"] == "Brand New Topic"

    update.message.reply_text.assert_called_once()
    reply_text = update.message.reply_text.call_args[0][0]
    assert "20" in reply_text
    assert "Brand New Topic" in reply_text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error_instance",
    [
        NetworkError("Telegram connection reset"),
        TimedOut("Request timed out"),
    ],
)
async def test_title_rate_limit_or_timeout_err_12_network_and_timeout_preserve_local_consistency(
    error_instance, tmp_db_path, monkeypatch
):
    """Scenario [ERR-12]: Telegram API NetworkError or TimedOut During Topic Rename Preserves Local Consistency."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=42,
        topic_name="Original Name",
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/title Critical Hotfix",
        args=["Critical", "Hotfix"],
    )
    context.bot.edit_forum_topic.side_effect = error_instance

    with patch("src.config.logger.warning") as mock_warning:
        await commands.title_handler(update, context)
        mock_warning.assert_called_once()

    context.bot.edit_forum_topic.assert_awaited_once_with(777, 42, name="Critical Hotfix")

    topic = await db.get_topic(777, 42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["topic_name"] == "Critical Hotfix"

    update.message.reply_text.assert_called_once()
    reply_text = update.message.reply_text.call_args[0][0]
    assert "Critical Hotfix" in reply_text
    assert "saved locally" in reply_text.lower()
    assert "local topic title" in reply_text.lower()
    assert "timed out" in reply_text.lower()


@pytest.mark.asyncio
async def test_title_rate_limit_or_timeout_err_12_network_error_backtick_sanitized(
    tmp_db_path, monkeypatch
):
    """Scenario [ERR-12]: NetworkError advisory notice strips backticks in safe_title and updates SQLite."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/title `Critical` `Hotfix`",
        args=["`Critical`", "`Hotfix`"],
    )
    context.bot.edit_forum_topic.side_effect = NetworkError("Connection reset by peer")

    with patch("src.config.logger.warning") as mock_warning:
        await commands.title_handler(update, context)
        mock_warning.assert_called_once()

    topic = await db.get_topic(777, 42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["topic_name"] == "`Critical` `Hotfix`"

    update.message.reply_text.assert_called_once()
    reply_text = update.message.reply_text.call_args[0][0]
    assert "`Critical Hotfix`" in reply_text
    assert "saved locally" in reply_text.lower()
    assert "timed out" in reply_text.lower()


@pytest.mark.asyncio
async def test_title_rate_limit_or_timeout_err_12_existing_metadata_preserved_under_network_error(
    tmp_db_path, monkeypatch
):
    """Scenario [ERR-12]: Topic metadata preserved in SQLite when Telegram edit raises NetworkError."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=88,
        topic_name="Old Architecture",
        workspace_path="/workspace/alpha",
        conversation_id="conv_persist_456",
        model="claude-3-5-sonnet",
        last_synced_step_index=42,
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=88,
        text="/title New Resilient Seam",
        args=["New", "Resilient", "Seam"],
    )
    context.bot.edit_forum_topic.side_effect = NetworkError("Host unreachable")

    with patch("src.config.logger.warning") as mock_warning:
        await commands.title_handler(update, context)
        mock_warning.assert_called_once()

    topic = await db.get_topic(777, 88, db_path=tmp_db_path)
    assert topic is not None
    assert topic["topic_name"] == "New Resilient Seam"
    assert topic["workspace_path"] == "/workspace/alpha"
    assert topic["conversation_id"] == "conv_persist_456"
    assert topic["model"] == "claude-3-5-sonnet"
    assert topic["last_synced_step_index"] == 42

    update.message.reply_text.assert_called_once()
    reply_text = update.message.reply_text.call_args[0][0]
    assert "saved locally" in reply_text.lower()
    assert "New Resilient Seam" in reply_text
    assert "timed out" in reply_text.lower()


@pytest.mark.asyncio
async def test_title_rate_limit_or_timeout_err_12_text_fallback_timed_out(tmp_db_path, monkeypatch):
    """Scenario [ERR-12]: Empty context.args falls back to message text under TimedOut."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=99,
        text="/title Fallback Title",
        args=None,
    )
    context.args = None
    context.bot.edit_forum_topic.side_effect = TimedOut("Socket timeout")

    with patch("src.config.logger.warning") as mock_warning:
        await commands.title_handler(update, context)
        mock_warning.assert_called_once()

    topic = await db.get_topic(777, 99, db_path=tmp_db_path)
    assert topic is not None
    assert topic["topic_name"] == "Fallback Title"

    update.message.reply_text.assert_called_once()
    reply_text = update.message.reply_text.call_args[0][0]
    assert "Fallback Title" in reply_text
    assert "saved locally" in reply_text.lower()
    assert "timed out" in reply_text.lower()


@pytest.mark.asyncio
async def test_title_rate_limit_or_timeout_err_12_new_topic_sqlite_created(
    tmp_db_path, monkeypatch
):
    """Scenario [ERR-12]: New topic row created in SQLite even when NetworkError is raised."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=66,
        text="/title New Network Topic",
        args=["New", "Network", "Topic"],
    )
    context.bot.edit_forum_topic.side_effect = NetworkError("Connection reset")

    with patch("src.config.logger.warning") as mock_warning:
        await commands.title_handler(update, context)
        mock_warning.assert_called_once()

    topic = await db.get_topic(777, 66, db_path=tmp_db_path)
    assert topic is not None
    assert topic["topic_name"] == "New Network Topic"

    update.message.reply_text.assert_called_once()
    reply_text = update.message.reply_text.call_args[0][0]
    assert "New Network Topic" in reply_text
    assert "saved locally" in reply_text.lower()


@pytest.mark.asyncio
async def test_title_rate_limit_or_timeout_err_11_rate_limit_timedelta(tmp_db_path, monkeypatch):
    """Scenario [ERR-11]: RetryAfter with timedelta delay object formats retry delay correctly."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/title Delta Delay",
        args=["Delta", "Delay"],
    )
    context.bot.edit_forum_topic.side_effect = RetryAfter(timedelta(seconds=25))

    with patch("src.config.logger.warning") as mock_warning:
        await commands.title_handler(update, context)
        mock_warning.assert_called_once()

    topic = await db.get_topic(777, 42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["topic_name"] == "Delta Delay"

    update.message.reply_text.assert_called_once()
    reply_text = update.message.reply_text.call_args[0][0]
    assert "25s" in reply_text
    assert "rate limit" in reply_text.lower()


@pytest.mark.asyncio
async def test_title_rate_limit_or_timeout_err_11_rate_limit_sub_second_rounds_up(
    tmp_db_path, monkeypatch
):
    """Scenario [ERR-11]: Sub-second RetryAfter delay rounds up to at least 1s."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/title Subsecond Delay",
        args=["Subsecond", "Delay"],
    )
    context.bot.edit_forum_topic.side_effect = RetryAfter(0.2)

    with patch("src.config.logger.warning") as mock_warning:
        await commands.title_handler(update, context)
        mock_warning.assert_called_once()

    topic = await db.get_topic(777, 42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["topic_name"] == "Subsecond Delay"

    update.message.reply_text.assert_called_once()
    reply_text = update.message.reply_text.call_args[0][0]
    assert "1s" in reply_text
    assert "rate limit" in reply_text.lower()


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_val", [float("nan"), float("inf"), float("-inf"), -5.0])
async def test_title_rate_limit_or_timeout_err_11_rate_limit_non_finite_delay_fallback(
    invalid_val, tmp_db_path, monkeypatch
):
    """Scenario [ERR-11]: Non-finite or negative RetryAfter delay safely falls back to 1s without throwing."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/title Edge Delay",
        args=["Edge", "Delay"],
    )

    class CustomRetryAfter(RetryAfter):
        __slots__ = ("_val",)

        def __init__(self, val):
            self._val = val
            super().__init__(1)

        @property
        def retry_after(self):
            return self._val

    context.bot.edit_forum_topic.side_effect = CustomRetryAfter(invalid_val)

    with patch("src.config.logger.warning") as mock_warning:
        await commands.title_handler(update, context)
        mock_warning.assert_called_once()

    topic = await db.get_topic(777, 42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["topic_name"] == "Edge Delay"

    update.message.reply_text.assert_called_once()
    reply_text = update.message.reply_text.call_args[0][0]
    assert "1s" in reply_text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error_instance",
    [
        httpx.ConnectTimeout("Connect timeout"),
        httpx.ReadTimeout("Read timeout"),
        httpx.ConnectError("Connection refused"),
        httpx.NetworkError("Underlying network error"),
        TimeoutError("Builtin timeout"),
        ConnectionResetError("Connection reset by peer"),
    ],
)
async def test_title_rate_limit_or_timeout_err_12_httpx_and_os_errors(
    error_instance, tmp_db_path, monkeypatch
):
    """Scenario [ERR-12]: httpx and OS-level network timeouts during topic rename preserve SQLite consistency."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=42,
        topic_name="Original Name",
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/title Resilient Hotfix",
        args=["Resilient", "Hotfix"],
    )
    context.bot.edit_forum_topic.side_effect = error_instance

    with patch("src.config.logger.warning") as mock_warning:
        await commands.title_handler(update, context)
        mock_warning.assert_called_once()

    topic = await db.get_topic(777, 42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["topic_name"] == "Resilient Hotfix"

    update.message.reply_text.assert_called_once()
    reply_text = update.message.reply_text.call_args[0][0]
    assert "Resilient Hotfix" in reply_text
    assert "saved locally" in reply_text.lower()
    assert "timed out" in reply_text.lower()


@pytest.mark.asyncio
async def test_title_rate_limit_or_timeout_err_12_db_mutation_failure(tmp_db_path, monkeypatch):
    """Scenario [ERR-12]: Database mutation failure during title rename logs error and notifies user."""
    import sqlite3

    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/title DB Crash",
        args=["DB", "Crash"],
    )

    with (
        patch("src.db.save_topic", side_effect=sqlite3.OperationalError("disk I/O error")),
        patch.object(config.logger, "error") as mock_log_err,
    ):
        await commands.title_handler(update, context)

        mock_log_err.assert_called_once()
        update.message.reply_text.assert_called_once()
        reply_text = update.message.reply_text.call_args[0][0]
        assert "database error" in reply_text.lower()
        context.bot.edit_forum_topic.assert_not_called()


test_title_handler_err_11_rate_limit_retry_after_handled_gracefully = (
    test_title_rate_limit_or_timeout_err_11_rate_limit_retry_after_handled_gracefully
)
test_title_handler_err_11_rate_limit_float_delay_and_backtick_sanitization = (
    test_title_rate_limit_or_timeout_err_11_rate_limit_float_delay_and_backtick_sanitization
)
test_title_handler_err_12_network_and_timeout_preserve_local_consistency = (
    test_title_rate_limit_or_timeout_err_12_network_and_timeout_preserve_local_consistency
)
test_title_handler_err_12_network_error_backtick_sanitized = (
    test_title_rate_limit_or_timeout_err_12_network_error_backtick_sanitized
)
test_title_handler_err_12_existing_metadata_preserved_under_network_error = (
    test_title_rate_limit_or_timeout_err_12_existing_metadata_preserved_under_network_error
)
test_title_handler_err_12_text_fallback_timed_out = (
    test_title_rate_limit_or_timeout_err_12_text_fallback_timed_out
)

setattr(
    test_title_rate_limit_or_timeout_err_11_rate_limit_retry_after_handled_gracefully,
    "ERR-11",
    True,
)
setattr(
    test_title_rate_limit_or_timeout_err_11_rate_limit_float_delay_and_backtick_sanitization,
    "ERR-11",
    True,
)
setattr(test_title_rate_limit_or_timeout_err_11_new_topic_sqlite_created, "ERR-11", True)
setattr(test_title_rate_limit_or_timeout_err_11_rate_limit_timedelta, "ERR-11", True)
setattr(test_title_rate_limit_or_timeout_err_11_rate_limit_sub_second_rounds_up, "ERR-11", True)
setattr(
    test_title_rate_limit_or_timeout_err_11_rate_limit_non_finite_delay_fallback, "ERR-11", True
)
setattr(test_title_handler_err_11_rate_limit_retry_after_handled_gracefully, "ERR-11", True)
setattr(test_title_handler_err_11_rate_limit_float_delay_and_backtick_sanitization, "ERR-11", True)

setattr(
    test_title_rate_limit_or_timeout_err_12_network_and_timeout_preserve_local_consistency,
    "ERR-12",
    True,
)
setattr(test_title_rate_limit_or_timeout_err_12_network_error_backtick_sanitized, "ERR-12", True)
setattr(
    test_title_rate_limit_or_timeout_err_12_existing_metadata_preserved_under_network_error,
    "ERR-12",
    True,
)
setattr(test_title_rate_limit_or_timeout_err_12_text_fallback_timed_out, "ERR-12", True)
setattr(test_title_rate_limit_or_timeout_err_12_new_topic_sqlite_created, "ERR-12", True)
setattr(test_title_rate_limit_or_timeout_err_12_httpx_and_os_errors, "ERR-12", True)
setattr(test_title_rate_limit_or_timeout_err_12_db_mutation_failure, "ERR-12", True)
setattr(test_title_handler_err_12_network_and_timeout_preserve_local_consistency, "ERR-12", True)
setattr(test_title_handler_err_12_network_error_backtick_sanitized, "ERR-12", True)
setattr(test_title_handler_err_12_existing_metadata_preserved_under_network_error, "ERR-12", True)
setattr(test_title_handler_err_12_text_fallback_timed_out, "ERR-12", True)


@pytest.mark.asyncio
async def test_delete_handler_del_01_confirmation_keyboard(tmp_db_path, monkeypatch):
    """Scenario [DEL-01]: Delete Command in Specific Topic Presents Confirmation Inline Keyboard."""
    from telegram import InlineKeyboardMarkup

    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        thread_id=77,
        chat_id=777,
        topic_name="Auth Spike",
        workspace_path=str(config.PROJECT_DIR),
        conversation_id="conv_abc123",
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(user_id=123, chat_id=777, thread_id=77, text="/delete")

    with (
        patch("src.tasks.topic_queue.drain", new=AsyncMock()) as mock_drain,
        patch("src.agentapi.delete_conversation", new=AsyncMock()) as mock_del_conv,
    ):
        await commands.delete_handler(update, context)

        mock_drain.assert_not_called()
        mock_del_conv.assert_not_called()
        context.bot.delete_forum_topic.assert_not_called()

        saved = await db.get_topic(777, 77, db_path=tmp_db_path)
        assert saved is not None
        assert saved["topic_name"] == "Auth Spike"

        update.message.reply_text.assert_called_once()
        call_args, call_kwargs = update.message.reply_text.call_args
        reply_text = call_args[0] if call_args else call_kwargs.get("text", "")
        assert (
            "⚠️ Apakah Anda yakin ingin menghapus topik Auth Spike dan seluruh memori sesinya?"
            in reply_text
        )

        reply_markup = call_kwargs.get("reply_markup")
        assert isinstance(reply_markup, InlineKeyboardMarkup)
        buttons = [btn for row in reply_markup.inline_keyboard for btn in row]
        confirm_btn = next((b for b in buttons if b.callback_data == "delete_confirm:77"), None)
        cancel_btn = next((b for b in buttons if b.callback_data == "delete_cancel:77"), None)

        assert confirm_btn is not None
        assert "Ya, Hapus" in confirm_btn.text
        assert cancel_btn is not None
        assert "Batal" in cancel_btn.text


@pytest.mark.asyncio
async def test_delete_callback_handler_del_02_confirm_triggers_deletion(tmp_db_path, monkeypatch):
    """Scenario [DEL-02]: Confirm Button Triggers Topic Drain, Conversation Purge, and Topic Deletion."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        thread_id=77,
        chat_id=777,
        topic_name="Auth Spike",
        workspace_path=str(config.PROJECT_DIR),
        conversation_id="conv_abc123",
        db_path=tmp_db_path,
    )

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = "delete_confirm:77"
    query.message = MagicMock(spec=Message)
    query.message.message_thread_id = 77
    query.answer = AsyncMock()
    update.callback_query = query

    context = MagicMock()
    context.bot = MagicMock()
    context.bot.delete_forum_topic = AsyncMock()

    with (
        patch("src.tasks.topic_queue.drain", new=AsyncMock(return_value=1)) as mock_drain,
        patch("src.agentapi.delete_conversation", new=AsyncMock()) as mock_del_conv,
        patch("src.handlers.commands.deliver_text", new=AsyncMock()) as mock_deliver,
    ):
        await commands.delete_callback_handler(update, context)

        query.answer.assert_awaited_once()
        mock_drain.assert_awaited_once_with(77, chat_id=777)
        mock_del_conv.assert_awaited_once_with("conv_abc123")

        saved = await db.get_topic(777, 77, db_path=tmp_db_path)
        assert saved is None

        context.bot.delete_forum_topic.assert_awaited_once_with(chat_id=777, message_thread_id=77)

        mock_deliver.assert_awaited_once()
        del_args = mock_deliver.call_args[0]
        assert del_args[0] == context.bot
        assert del_args[1] == 777
        assert del_args[2] == 0
        assert "Auth Spike" in del_args[3]
        assert "permanently deleted" in del_args[3]


setattr(test_delete_handler_del_01_confirmation_keyboard, "DEL-01", True)
setattr(test_delete_callback_handler_del_02_confirm_triggers_deletion, "DEL-02", True)


@pytest.mark.asyncio
async def test_delete_callback_handler_del_03_cancel_deletes_prompt(tmp_db_path, monkeypatch):
    """Scenario [DEL-03]: Cancel Button Deletes Confirmation Keyboard Prompt Cleanly."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        thread_id=77,
        chat_id=777,
        topic_name="Auth Spike",
        workspace_path=str(config.PROJECT_DIR),
        conversation_id="conv_abc123",
        db_path=tmp_db_path,
    )

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = "delete_cancel:77"
    query.message = MagicMock(spec=Message)
    query.message.message_thread_id = 77
    query.message.delete = AsyncMock()
    query.answer = AsyncMock()
    update.callback_query = query

    context = MagicMock()
    context.bot = MagicMock()
    context.bot.delete_forum_topic = AsyncMock()

    with (
        patch("src.tasks.topic_queue.drain", new=AsyncMock()) as mock_drain,
        patch("src.agentapi.delete_conversation", new=AsyncMock()) as mock_del_conv,
        patch("src.handlers.commands.deliver_text", new=AsyncMock()) as mock_deliver,
    ):
        await commands.delete_callback_handler(update, context)

        query.answer.assert_awaited_once_with("Penghapusan dibatalkan.")
        query.message.delete.assert_awaited_once()

        mock_drain.assert_not_called()
        mock_del_conv.assert_not_called()
        context.bot.delete_forum_topic.assert_not_called()
        mock_deliver.assert_not_called()

        saved = await db.get_topic(777, 77, db_path=tmp_db_path)
        assert saved is not None
        assert saved["topic_name"] == "Auth Spike"


@pytest.mark.asyncio
async def test_delete_handler_edge_06_thread_zero_rejection(monkeypatch):
    """Scenario [EDGE-06]: Delete Invoked in General Thread Rejects Immediately Without Keyboard."""
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    update, context = make_mock_update(
        user_id=123, chat_id=-1001234567, thread_id=0, text="/delete"
    )

    with (
        patch("src.tasks.topic_queue.drain", new=AsyncMock()) as mock_drain,
        patch("src.agentapi.delete_conversation", new=AsyncMock()) as mock_del_conv,
    ):
        await commands.delete_handler(update, context)

        mock_drain.assert_not_called()
        mock_del_conv.assert_not_called()
        context.bot.delete_forum_topic.assert_not_called()

        update.message.reply_text.assert_called_once()
        call_args, call_kwargs = update.message.reply_text.call_args
        reply_text = call_args[0] if call_args else call_kwargs.get("text", "")
        reply_markup = call_kwargs.get("reply_markup")

        assert reply_markup is None
        assert "General thread cannot be deleted" in reply_text
        assert "/clear" in reply_text


setattr(test_delete_callback_handler_del_03_cancel_deletes_prompt, "DEL-03", True)
setattr(test_delete_handler_edge_06_thread_zero_rejection, "EDGE-06", True)


@pytest.mark.asyncio
async def test_delete_callback_handler_del_03_cancel_exception_resilience(tmp_db_path, monkeypatch):
    """Scenario [DEL-03]: Cancellation handles query.message.delete() exceptions gracefully."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        thread_id=77,
        chat_id=777,
        topic_name="Auth Spike",
        workspace_path=str(config.PROJECT_DIR),
        conversation_id="conv_abc123",
        db_path=tmp_db_path,
    )

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = "delete_cancel:77"
    query.message = MagicMock(spec=Message)
    query.message.message_thread_id = 77
    query.message.delete = AsyncMock(side_effect=BadRequest("Message to delete not found"))
    query.answer = AsyncMock()
    update.callback_query = query

    context = MagicMock()
    context.bot = MagicMock()

    with (
        patch("src.tasks.topic_queue.drain", new=AsyncMock()) as mock_drain,
        patch("src.agentapi.delete_conversation", new=AsyncMock()) as mock_del_conv,
    ):
        await commands.delete_callback_handler(update, context)

        query.answer.assert_awaited_once_with("Penghapusan dibatalkan.")
        query.message.delete.assert_awaited_once()
        mock_drain.assert_not_called()
        mock_del_conv.assert_not_called()

        saved = await db.get_topic(777, 77, db_path=tmp_db_path)
        assert saved is not None
        assert saved["topic_name"] == "Auth Spike"


@pytest.mark.asyncio
async def test_delete_callback_handler_del_03_inaccessible_message_fallback(
    tmp_db_path, monkeypatch
):
    """Scenario [DEL-03]: InaccessibleMessage lacking delete method falls back to bot.delete_message."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = "delete_cancel:77"
    inaccessible_msg = MagicMock()
    del inaccessible_msg.delete
    inaccessible_msg.message_id = 888
    inaccessible_msg.chat_id = 777
    query.message = inaccessible_msg
    query.answer = AsyncMock()
    update.callback_query = query

    context = MagicMock()
    context.bot = MagicMock()
    context.bot.delete_message = AsyncMock()

    await commands.delete_callback_handler(update, context)

    query.answer.assert_awaited_once_with("Penghapusan dibatalkan.")
    context.bot.delete_message.assert_awaited_once_with(chat_id=777, message_id=888)


@pytest.mark.asyncio
async def test_delete_callback_handler_del_03_unauthorized_click_blocked(tmp_db_path, monkeypatch):
    """Scenario [DEL-03]: Unauthorized user clicking cancel does not delete message or answer with confirmation."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=999)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = "delete_cancel:77"
    query.message = MagicMock(spec=Message)
    query.message.delete = AsyncMock()
    query.answer = AsyncMock()
    update.callback_query = query

    context = MagicMock()

    await commands.delete_callback_handler(update, context)

    query.answer.assert_awaited_once_with()
    query.message.delete.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("thread_val", [0, None])
async def test_delete_handler_edge_06_thread_zero_and_none_rejection(
    thread_val, tmp_db_path, monkeypatch
):
    """Scenario [EDGE-06]: Delete in General thread with thread_id=0 or None rejects without DB mutation."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        thread_id=0,
        chat_id=-1001234567,
        topic_name="General",
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(
        user_id=123, chat_id=-1001234567, thread_id=thread_val, text="/delete"
    )

    with (
        patch("src.tasks.topic_queue.drain", new=AsyncMock()) as mock_drain,
        patch("src.agentapi.delete_conversation", new=AsyncMock()) as mock_del_conv,
    ):
        await commands.delete_handler(update, context)

        mock_drain.assert_not_called()
        mock_del_conv.assert_not_called()
        context.bot.delete_forum_topic.assert_not_called()

        update.message.reply_text.assert_called_once()
        call_args, call_kwargs = update.message.reply_text.call_args
        reply_text = call_args[0] if call_args else call_kwargs.get("text", "")
        reply_markup = call_kwargs.get("reply_markup")

        assert reply_markup is None
        assert "General thread cannot be deleted" in reply_text
        assert "/clear" in reply_text

        topic = await db.get_topic(-1001234567, 0, db_path=tmp_db_path)
        assert topic is not None
        assert topic["topic_name"] == "General"


@pytest.mark.asyncio
async def test_delete_handler_edge_06_effective_chat_none_safety(monkeypatch):
    """Scenario [EDGE-06]: Defensive verification that None effective_chat is safely handled."""
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    update, context = make_mock_update(user_id=123, chat_id=777, thread_id=0, text="/delete")
    update.effective_chat = None

    await commands.delete_handler(update, context)

    update.message.reply_text.assert_called_once()
    reply = update.message.reply_text.call_args[0][0]
    assert "General thread cannot be deleted" in reply


setattr(test_delete_callback_handler_del_03_cancel_exception_resilience, "DEL-03", True)
setattr(test_delete_callback_handler_del_03_inaccessible_message_fallback, "DEL-03", True)
setattr(test_delete_callback_handler_del_03_unauthorized_click_blocked, "DEL-03", True)
setattr(test_delete_handler_edge_06_thread_zero_and_none_rejection, "EDGE-06", True)
setattr(test_delete_handler_edge_06_effective_chat_none_safety, "EDGE-06", True)


@pytest.mark.asyncio
async def test_delete_callback_handler_edge_13_rapid_duplicate_clicks_handled_idempotently(
    tmp_db_path, monkeypatch
):
    """Scenario [EDGE-13]: Rapid Duplicate Confirm Button Clicks Handled Idempotently."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        thread_id=77,
        chat_id=777,
        topic_name="Auth Spike",
        workspace_path=str(config.PROJECT_DIR),
        conversation_id="conv_abc123",
        db_path=tmp_db_path,
    )

    update1 = MagicMock(spec=Update)
    update1.effective_user = MagicMock(spec=User, id=123)
    update1.effective_chat = MagicMock(spec=Chat, id=777)
    query1 = MagicMock()
    query1.data = "delete_confirm:77"
    query1.message = MagicMock(spec=Message, message_thread_id=77)
    query1.answer = AsyncMock()
    update1.callback_query = query1

    update2 = MagicMock(spec=Update)
    update2.effective_user = MagicMock(spec=User, id=123)
    update2.effective_chat = MagicMock(spec=Chat, id=777)
    query2 = MagicMock()
    query2.data = "delete_confirm:77"
    query2.message = MagicMock(spec=Message, message_thread_id=77)
    query2.answer = AsyncMock()
    update2.callback_query = query2

    context = MagicMock()
    context.bot = MagicMock()
    context.bot.delete_forum_topic = AsyncMock()

    async def slow_drain(*args, **kwargs):
        await asyncio.sleep(0.01)
        return 1

    with (
        patch("src.tasks.topic_queue.drain", side_effect=slow_drain) as mock_drain,
        patch("src.agentapi.delete_conversation", new=AsyncMock()) as mock_del_conv,
        patch("src.handlers.commands.deliver_text", new=AsyncMock()) as mock_deliver,
    ):
        await asyncio.gather(
            commands.delete_callback_handler(update1, context),
            commands.delete_callback_handler(update2, context),
        )

        mock_drain.assert_awaited_once_with(77, chat_id=777)
        mock_del_conv.assert_awaited_once_with("conv_abc123")
        context.bot.delete_forum_topic.assert_awaited_once_with(chat_id=777, message_thread_id=77)
        mock_deliver.assert_awaited_once()

        saved = await db.get_topic(777, 77, db_path=tmp_db_path)
        assert saved is None

        answers = [query1.answer.call_args, query2.answer.call_args]
        informational_answers = [a for a in answers if a and (a[0] or a[1].get("text"))]
        assert len(informational_answers) == 1
        call_args, call_kwargs = informational_answers[0]
        notice_text = call_args[0] if call_args else call_kwargs.get("text", "")
        assert "proses" in notice_text.lower() or "sedang" in notice_text.lower()


@pytest.mark.asyncio
async def test_delete_callback_handler_err_05_unauthorized_user_blocked_with_alert(
    tmp_db_path, monkeypatch
):
    """Scenario [ERR-05]: Unauthorized User Clicks Confirmation Button Blocked Silently with Alert."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        thread_id=77,
        chat_id=777,
        topic_name="Auth Spike",
        workspace_path=str(config.PROJECT_DIR),
        conversation_id="conv_abc123",
        db_path=tmp_db_path,
    )

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=999)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = "delete_confirm:77"
    query.message = MagicMock(spec=Message, message_thread_id=77)
    query.answer = AsyncMock()
    update.callback_query = query

    context = MagicMock()
    context.bot = MagicMock()
    context.bot.delete_forum_topic = AsyncMock()

    with (
        patch("src.tasks.topic_queue.drain", new=AsyncMock()) as mock_drain,
        patch("src.agentapi.delete_conversation", new=AsyncMock()) as mock_del_conv,
        patch("src.handlers.commands.deliver_text", new=AsyncMock()) as mock_deliver,
    ):
        await commands.delete_callback_handler(update, context)

        query.answer.assert_awaited_once()
        call_args, call_kwargs = query.answer.call_args
        show_alert = call_kwargs.get("show_alert")
        if show_alert is None and len(call_args) > 1:
            show_alert = call_args[1]
        assert show_alert is True

        alert_text = call_args[0] if call_args else call_kwargs.get("text", "")
        assert any(
            token in alert_text.lower() for token in ["izin", "ditolak", "unauthorized", "akses"]
        )

        mock_drain.assert_not_called()
        mock_del_conv.assert_not_called()
        context.bot.delete_forum_topic.assert_not_called()
        mock_deliver.assert_not_called()

        saved = await db.get_topic(777, 77, db_path=tmp_db_path)
        assert saved is not None
        assert saved["topic_name"] == "Auth Spike"


@pytest.mark.asyncio
async def test_delete_callback_handler_edge_13_burst_triple_clicks_handled_idempotently(
    tmp_db_path, monkeypatch
):
    """Scenario [EDGE-13]: Burst Triple Confirm Clicks Handled Idempotently."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        thread_id=77,
        chat_id=777,
        topic_name="Auth Spike",
        workspace_path=str(config.PROJECT_DIR),
        conversation_id="conv_abc123",
        db_path=tmp_db_path,
    )

    updates = []
    for _ in range(3):
        u = MagicMock(spec=Update)
        u.effective_user = MagicMock(spec=User, id=123)
        u.effective_chat = MagicMock(spec=Chat, id=777)
        q = MagicMock()
        q.data = "delete_confirm:77"
        q.message = MagicMock(spec=Message, message_thread_id=77)
        q.answer = AsyncMock()
        u.callback_query = q
        updates.append(u)

    context = MagicMock()
    context.bot = MagicMock()
    context.bot.delete_forum_topic = AsyncMock()

    async def slow_drain(*args, **kwargs):
        await asyncio.sleep(0.01)
        return 1

    with (
        patch("src.tasks.topic_queue.drain", side_effect=slow_drain) as mock_drain,
        patch("src.agentapi.delete_conversation", new=AsyncMock()) as mock_del_conv,
        patch("src.handlers.commands.deliver_text", new=AsyncMock()) as mock_deliver,
    ):
        await asyncio.gather(
            commands.delete_callback_handler(updates[0], context),
            commands.delete_callback_handler(updates[1], context),
            commands.delete_callback_handler(updates[2], context),
        )

        mock_drain.assert_awaited_once_with(77, chat_id=777)
        mock_del_conv.assert_awaited_once_with("conv_abc123")
        context.bot.delete_forum_topic.assert_awaited_once_with(chat_id=777, message_thread_id=77)
        mock_deliver.assert_awaited_once()

        saved = await db.get_topic(777, 77, db_path=tmp_db_path)
        assert saved is None

        answers = [u.callback_query.answer.call_args for u in updates]
        in_progress_answers = [
            a for a in answers if a and (a[0] or a[1].get("text")) and "proses" in str(a).lower()
        ]
        assert len(in_progress_answers) == 2


@pytest.mark.asyncio
async def test_delete_callback_handler_edge_13_query_answer_failure_resilience(
    tmp_db_path, monkeypatch
):
    """Scenario [EDGE-13]: Deletion Sequence Proceeds Even If Telegram query.answer() Fails."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        thread_id=77,
        chat_id=777,
        topic_name="Auth Spike",
        workspace_path=str(config.PROJECT_DIR),
        conversation_id="conv_abc123",
        db_path=tmp_db_path,
    )

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = "delete_confirm:77"
    query.message = MagicMock(spec=Message, message_thread_id=77)
    query.answer = AsyncMock(side_effect=NetworkError("Telegram connection reset"))
    update.callback_query = query

    context = MagicMock()
    context.bot = MagicMock()
    context.bot.delete_forum_topic = AsyncMock()

    with (
        patch("src.tasks.topic_queue.drain", new=AsyncMock(return_value=0)) as mock_drain,
        patch("src.agentapi.delete_conversation", new=AsyncMock()) as mock_del_conv,
        patch("src.handlers.commands.deliver_text", new=AsyncMock()) as mock_deliver,
    ):
        await commands.delete_callback_handler(update, context)

        mock_drain.assert_awaited_once_with(77, chat_id=777)
        mock_del_conv.assert_awaited_once_with("conv_abc123")
        context.bot.delete_forum_topic.assert_awaited_once_with(chat_id=777, message_thread_id=77)
        mock_deliver.assert_awaited_once()

        saved = await db.get_topic(777, 77, db_path=tmp_db_path)
        assert saved is None


@pytest.mark.asyncio
async def test_delete_callback_handler_err_05_unauthorized_user_network_error_resilience(
    tmp_db_path, monkeypatch
):
    """Scenario [ERR-05]: Unauthorized Button Click Handles query.answer Exception Gracefully."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        thread_id=77,
        chat_id=777,
        topic_name="Auth Spike",
        workspace_path=str(config.PROJECT_DIR),
        conversation_id="conv_abc123",
        db_path=tmp_db_path,
    )

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=999)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = "delete_confirm:77"
    query.message = MagicMock(spec=Message, message_thread_id=77)
    query.answer = AsyncMock(side_effect=NetworkError("Telegram connection dropped"))
    update.callback_query = query

    context = MagicMock()
    context.bot = MagicMock()

    with (
        patch("src.tasks.topic_queue.drain", new=AsyncMock()) as mock_drain,
        patch("src.agentapi.delete_conversation", new=AsyncMock()) as mock_del_conv,
        patch("src.handlers.commands.deliver_text", new=AsyncMock()) as mock_deliver,
    ):
        await commands.delete_callback_handler(update, context)

        mock_drain.assert_not_called()
        mock_del_conv.assert_not_called()
        mock_deliver.assert_not_called()

        saved = await db.get_topic(777, 77, db_path=tmp_db_path)
        assert saved is not None
        assert saved["topic_name"] == "Auth Spike"


setattr(
    test_delete_callback_handler_edge_13_rapid_duplicate_clicks_handled_idempotently,
    "EDGE-13",
    True,
)
setattr(
    test_delete_callback_handler_edge_13_burst_triple_clicks_handled_idempotently,
    "EDGE-13",
    True,
)
setattr(
    test_delete_callback_handler_edge_13_query_answer_failure_resilience,
    "EDGE-13",
    True,
)
setattr(
    test_delete_callback_handler_err_05_unauthorized_user_blocked_with_alert,
    "ERR-05",
    True,
)
setattr(
    test_delete_callback_handler_err_05_unauthorized_user_network_error_resilience,
    "ERR-05",
    True,
)


@pytest.mark.asyncio
async def test_delete_callback_handler_err_06_missing_topic_handled_gracefully(
    tmp_db_path, monkeypatch
):
    """Scenario [ERR-06]: Non-Existent Topic ID in Callback Handled Gracefully Without Exceptions."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = "delete_confirm:9999"
    query.message = MagicMock(spec=Message, message_thread_id=9999)
    query.answer = AsyncMock()
    update.callback_query = query

    context = MagicMock()
    context.bot = MagicMock()
    context.bot.delete_forum_topic = AsyncMock()

    with (
        patch("src.tasks.topic_queue.drain", new=AsyncMock(return_value=0)) as mock_drain,
        patch("src.agentapi.delete_conversation", new=AsyncMock()) as mock_del_conv,
        patch("src.handlers.commands.deliver_text", new=AsyncMock()) as mock_deliver,
    ):
        await commands.delete_callback_handler(update, context)

        query.answer.assert_awaited_once()
        mock_drain.assert_awaited_once_with(9999, chat_id=777)
        mock_del_conv.assert_not_called()
        context.bot.delete_forum_topic.assert_awaited_once_with(chat_id=777, message_thread_id=9999)
        mock_deliver.assert_awaited_once()

        del_args = mock_deliver.call_args[0]
        assert del_args[0] == context.bot
        assert del_args[1] == 777
        assert del_args[2] == 0
        assert "9999" in del_args[3]

        saved = await db.get_topic(777, 9999, db_path=tmp_db_path)
        assert saved is None


@pytest.mark.asyncio
async def test_delete_callback_handler_err_06_missing_topic_telegram_error_resilience(
    tmp_db_path, monkeypatch
):
    """Scenario [ERR-06]: Non-existent topic where Telegram delete_forum_topic fails is handled gracefully."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = "delete_confirm:9999"
    query.message = MagicMock(spec=Message, message_thread_id=9999)
    query.answer = AsyncMock()
    update.callback_query = query

    context = MagicMock()
    context.bot = MagicMock()
    context.bot.delete_forum_topic = AsyncMock(side_effect=BadRequest("Topic not found"))

    with (
        patch("src.tasks.topic_queue.drain", new=AsyncMock(return_value=0)) as mock_drain,
        patch("src.agentapi.delete_conversation", new=AsyncMock()) as mock_del_conv,
        patch("src.handlers.commands.deliver_text", new=AsyncMock()) as mock_deliver,
        patch("src.config.logger.warning") as mock_logger_warning,
    ):
        await commands.delete_callback_handler(update, context)

        query.answer.assert_awaited_once()
        mock_drain.assert_awaited_once_with(9999, chat_id=777)
        mock_del_conv.assert_not_called()
        context.bot.delete_forum_topic.assert_awaited_once_with(chat_id=777, message_thread_id=9999)

        warning_calls = [call.args for call in mock_logger_warning.call_args_list]
        assert any("Failed to delete_forum_topic" in str(args) for args in warning_calls)

        mock_deliver.assert_awaited_once()
        del_args = mock_deliver.call_args[0]
        assert del_args[0] == context.bot
        assert del_args[1] == 777
        assert del_args[2] == 0
        assert "9999" in del_args[3]


@pytest.mark.asyncio
async def test_delete_callback_handler_err_13_agentapi_rpc_failure_does_not_abort_deletion(
    tmp_db_path, monkeypatch
):
    """Scenario [ERR-13]: AgentAPI Conversation Purge Failure (RPC exception) Does Not Abort Topic Deletion."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        thread_id=88,
        chat_id=777,
        topic_name="Faulty Conv Topic",
        workspace_path=str(config.PROJECT_DIR),
        conversation_id="conv_faulty",
        db_path=tmp_db_path,
    )

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = "delete_confirm:88"
    query.message = MagicMock(spec=Message, message_thread_id=88)
    query.answer = AsyncMock()
    update.callback_query = query

    context = MagicMock()
    context.bot = MagicMock()
    context.bot.delete_forum_topic = AsyncMock()

    with (
        patch("src.tasks.topic_queue.drain", new=AsyncMock(return_value=1)) as mock_drain,
        patch(
            "src.agentapi.delete_conversation",
            new=AsyncMock(side_effect=ConnectionError("ConnectRPC server unreachable")),
        ) as mock_del_conv,
        patch("src.handlers.commands.deliver_text", new=AsyncMock()) as mock_deliver,
        patch("src.config.logger.warning") as mock_logger_warning,
    ):
        await commands.delete_callback_handler(update, context)

        mock_drain.assert_awaited_once_with(88, chat_id=777)
        mock_del_conv.assert_awaited_once_with("conv_faulty")

        warning_calls = [call.args for call in mock_logger_warning.call_args_list]
        assert any("Failed to delete conversation" in str(args) for args in warning_calls)

        saved = await db.get_topic(777, 88, db_path=tmp_db_path)
        assert saved is None

        context.bot.delete_forum_topic.assert_awaited_once_with(chat_id=777, message_thread_id=88)

        mock_deliver.assert_awaited_once()
        del_args = mock_deliver.call_args[0]
        assert del_args[0] == context.bot
        assert del_args[1] == 777
        assert del_args[2] == 0
        assert "Faulty Conv Topic" in del_args[3]
        assert "permanently deleted" in del_args[3]


@pytest.mark.asyncio
async def test_delete_callback_handler_err_13_agentapi_filesystem_failure_does_not_abort_deletion(
    tmp_db_path, monkeypatch
):
    """Scenario [ERR-13]: AgentAPI Conversation Purge Failure (filesystem exception) Does Not Abort Topic Deletion."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        thread_id=89,
        chat_id=777,
        topic_name="FS Faulty Topic",
        workspace_path=str(config.PROJECT_DIR),
        conversation_id="conv_fs_faulty",
        db_path=tmp_db_path,
    )

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = "delete_confirm:89"
    query.message = MagicMock(spec=Message, message_thread_id=89)
    query.answer = AsyncMock()
    update.callback_query = query

    context = MagicMock()
    context.bot = MagicMock()
    context.bot.delete_forum_topic = AsyncMock()

    with (
        patch("src.tasks.topic_queue.drain", new=AsyncMock(return_value=1)) as mock_drain,
        patch(
            "src.agentapi.delete_conversation",
            new=AsyncMock(side_effect=OSError("Read-only file system")),
        ) as mock_del_conv,
        patch("src.handlers.commands.deliver_text", new=AsyncMock()) as mock_deliver,
        patch("src.config.logger.warning") as mock_logger_warning,
    ):
        await commands.delete_callback_handler(update, context)

        mock_drain.assert_awaited_once_with(89, chat_id=777)
        mock_del_conv.assert_awaited_once_with("conv_fs_faulty")

        warning_calls = [call.args for call in mock_logger_warning.call_args_list]
        assert any("Failed to delete conversation" in str(args) for args in warning_calls)

        saved = await db.get_topic(777, 89, db_path=tmp_db_path)
        assert saved is None

        context.bot.delete_forum_topic.assert_awaited_once_with(chat_id=777, message_thread_id=89)

        mock_deliver.assert_awaited_once()
        del_args = mock_deliver.call_args[0]
        assert del_args[0] == context.bot
        assert del_args[1] == 777
        assert del_args[2] == 0
        assert "FS Faulty Topic" in del_args[3]
        assert "permanently deleted" in del_args[3]


@pytest.mark.asyncio
async def test_delete_callback_handler_err_06_missing_topic_drain_failure_resilience(
    tmp_db_path, monkeypatch
):
    """Scenario [ERR-06]: Missing Topic ID where queue drain raises an exception is handled gracefully."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = "delete_confirm:9998"
    query.message = MagicMock(spec=Message, message_thread_id=9998)
    query.answer = AsyncMock()
    update.callback_query = query

    context = MagicMock()
    context.bot = MagicMock()
    context.bot.delete_forum_topic = AsyncMock()

    with (
        patch(
            "src.tasks.topic_queue.drain",
            new=AsyncMock(side_effect=RuntimeError("Topic queue corrupted")),
        ) as mock_drain,
        patch("src.agentapi.delete_conversation", new=AsyncMock()) as mock_del_conv,
        patch("src.handlers.commands.deliver_text", new=AsyncMock()) as mock_deliver,
        patch("src.config.logger.warning") as mock_logger_warning,
    ):
        await commands.delete_callback_handler(update, context)

        mock_drain.assert_awaited_once_with(9998, chat_id=777)
        mock_del_conv.assert_not_called()
        context.bot.delete_forum_topic.assert_awaited_once_with(chat_id=777, message_thread_id=9998)
        mock_deliver.assert_awaited_once()

        warning_calls = [call.args for call in mock_logger_warning.call_args_list]
        assert any("Failed to drain queue" in str(args) for args in warning_calls)


@pytest.mark.asyncio
async def test_delete_callback_handler_err_06_null_or_missing_topic_name_fallback(
    tmp_db_path, monkeypatch
):
    """Scenario [ERR-06]: Topic record with null or missing topic_name falls back cleanly without exception."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    async with db.get_db_connection(tmp_db_path) as conn:
        await conn.execute(
            "INSERT INTO topics (chat_id, thread_id, topic_name, workspace_path) VALUES (?, ?, ?, ?)",
            (777, 9997, "", str(config.PROJECT_DIR)),
        )
        await conn.commit()

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = "delete_confirm:9997"
    query.message = MagicMock(spec=Message, message_thread_id=9997)
    query.answer = AsyncMock()
    update.callback_query = query

    context = MagicMock()
    context.bot = MagicMock()
    context.bot.delete_forum_topic = AsyncMock()

    with (
        patch("src.tasks.topic_queue.drain", new=AsyncMock(return_value=0)),
        patch("src.handlers.commands.deliver_text", new=AsyncMock()) as mock_deliver,
    ):
        await commands.delete_callback_handler(update, context)

        mock_deliver.assert_awaited_once()
        del_args = mock_deliver.call_args[0]
        assert "Topic 9997" in del_args[3]


@pytest.mark.asyncio
async def test_delete_callback_handler_err_13_agentapi_whitespace_conv_id_skipped(
    tmp_db_path, monkeypatch
):
    """Scenario [ERR-13]: Whitespace-only conversation_id is skipped without calling delete_conversation."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        thread_id=91,
        chat_id=777,
        topic_name="Whitespace Topic",
        workspace_path=str(config.PROJECT_DIR),
        conversation_id="   ",
        db_path=tmp_db_path,
    )

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = "delete_confirm:91"
    query.message = MagicMock(spec=Message, message_thread_id=91)
    query.answer = AsyncMock()
    update.callback_query = query

    context = MagicMock()
    context.bot = MagicMock()
    context.bot.delete_forum_topic = AsyncMock()

    with (
        patch("src.tasks.topic_queue.drain", new=AsyncMock(return_value=0)),
        patch("src.agentapi.delete_conversation", new=AsyncMock()) as mock_del_conv,
        patch("src.handlers.commands.deliver_text", new=AsyncMock()) as mock_deliver,
    ):
        await commands.delete_callback_handler(update, context)

        mock_del_conv.assert_not_called()
        mock_deliver.assert_awaited_once()


@pytest.mark.asyncio
async def test_delete_callback_handler_err_13_deliver_text_failure_resilience(
    tmp_db_path, monkeypatch
):
    """Scenario [ERR-13]: Telegram delivery failure to General thread is logged and does not crash handler."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        thread_id=92,
        chat_id=777,
        topic_name="Delivery Fail Topic",
        workspace_path=str(config.PROJECT_DIR),
        conversation_id="conv_delivery_fail",
        db_path=tmp_db_path,
    )

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = "delete_confirm:92"
    query.message = MagicMock(spec=Message, message_thread_id=92)
    query.answer = AsyncMock()
    update.callback_query = query

    context = MagicMock()
    context.bot = MagicMock()
    context.bot.delete_forum_topic = AsyncMock()

    with (
        patch("src.tasks.topic_queue.drain", new=AsyncMock(return_value=0)),
        patch(
            "src.agentapi.delete_conversation",
            new=AsyncMock(side_effect=ConnectionError("RPC fail")),
        ),
        patch(
            "src.handlers.commands.deliver_text",
            new=AsyncMock(side_effect=RuntimeError("General thread deliver failed")),
        ),
        patch("src.config.logger.warning") as mock_logger_warning,
    ):
        await commands.delete_callback_handler(update, context)

        warning_calls = [call.args for call in mock_logger_warning.call_args_list]
        assert any("Failed to delete conversation" in str(args) for args in warning_calls)
        assert any(
            "Failed to deliver topic deletion notification" in str(args) for args in warning_calls
        )


@pytest.mark.asyncio
async def test_delete_callback_handler_err_14_bad_request_retains_db_deletion_and_notice(
    tmp_db_path, monkeypatch
):
    """Scenario [ERR-14]: Telegram API BadRequest during delete_forum_topic is caught, warning logged, SQLite cleared, notice delivered."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        thread_id=141,
        chat_id=777,
        topic_name="Bad Request Topic",
        workspace_path=str(config.PROJECT_DIR),
        conversation_id="conv_bad_req",
        db_path=tmp_db_path,
    )

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = "delete_confirm:141"
    query.message = MagicMock(spec=Message, message_thread_id=141)
    query.answer = AsyncMock()
    update.callback_query = query

    context = MagicMock()
    context.bot = MagicMock()
    context.bot.delete_forum_topic = AsyncMock(side_effect=BadRequest("Chat not found"))

    with (
        patch("src.tasks.topic_queue.drain", new=AsyncMock(return_value=1)) as mock_drain,
        patch("src.agentapi.delete_conversation", new=AsyncMock()) as mock_del_conv,
        patch("src.handlers.commands.deliver_text", new=AsyncMock()) as mock_deliver,
        patch("src.config.logger.warning") as mock_logger_warning,
    ):
        await commands.delete_callback_handler(update, context)

        mock_drain.assert_awaited_once_with(141, chat_id=777)
        mock_del_conv.assert_awaited_once_with("conv_bad_req")
        context.bot.delete_forum_topic.assert_awaited_once_with(chat_id=777, message_thread_id=141)

        warning_calls = [call.args for call in mock_logger_warning.call_args_list]
        assert any(
            "Failed to delete_forum_topic" in str(args) and "permissions or API error" in str(args)
            for args in warning_calls
        )

        saved = await db.get_topic(777, 141, db_path=tmp_db_path)
        assert saved is None
        assert (777, 141) not in commands._deleting_topics

        mock_deliver.assert_awaited_once()
        del_args = mock_deliver.call_args[0]
        assert del_args[0] == context.bot
        assert del_args[1] == 777
        assert del_args[2] == 0
        assert "Bad Request Topic" in del_args[3]
        assert "141" in del_args[3]
        assert "permanently deleted" in del_args[3]


@pytest.mark.asyncio
async def test_delete_callback_handler_err_14_forbidden_retains_db_deletion_and_notice(
    tmp_db_path, monkeypatch
):
    """Scenario [ERR-14]: Telegram API Forbidden during delete_forum_topic is caught, warning logged, SQLite cleared, notice delivered."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        thread_id=142,
        chat_id=777,
        topic_name="Forbidden Topic",
        workspace_path=str(config.PROJECT_DIR),
        conversation_id="conv_forbidden",
        db_path=tmp_db_path,
    )

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = "delete_confirm:142"
    query.message = MagicMock(spec=Message, message_thread_id=142)
    query.answer = AsyncMock()
    update.callback_query = query

    context = MagicMock()
    context.bot = MagicMock()
    context.bot.delete_forum_topic = AsyncMock(
        side_effect=Forbidden("Forbidden: bot lacks delete permissions")
    )

    with (
        patch("src.tasks.topic_queue.drain", new=AsyncMock(return_value=0)) as mock_drain,
        patch("src.agentapi.delete_conversation", new=AsyncMock()) as mock_del_conv,
        patch("src.handlers.commands.deliver_text", new=AsyncMock()) as mock_deliver,
        patch("src.config.logger.warning") as mock_logger_warning,
    ):
        await commands.delete_callback_handler(update, context)

        mock_drain.assert_awaited_once_with(142, chat_id=777)
        mock_del_conv.assert_awaited_once_with("conv_forbidden")
        context.bot.delete_forum_topic.assert_awaited_once_with(chat_id=777, message_thread_id=142)

        warning_calls = [call.args for call in mock_logger_warning.call_args_list]
        assert any(
            "Failed to delete_forum_topic" in str(args) and "permissions or API error" in str(args)
            for args in warning_calls
        )

        saved = await db.get_topic(777, 142, db_path=tmp_db_path)
        assert saved is None
        assert (777, 142) not in commands._deleting_topics

        mock_deliver.assert_awaited_once()
        del_args = mock_deliver.call_args[0]
        assert del_args[0] == context.bot
        assert del_args[1] == 777
        assert del_args[2] == 0
        assert "Forbidden Topic" in del_args[3]
        assert "142" in del_args[3]
        assert "permanently deleted" in del_args[3]


@pytest.mark.asyncio
async def test_delete_callback_handler_err_14_backticks_and_none_conv_id_resilience(
    tmp_db_path, monkeypatch
):
    """Scenario [ERR-14]: Telegram API error with backtick title and None conv_id sanitizes and frees lock."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        thread_id=143,
        chat_id=777,
        topic_name="Hotfix `v2.1` Critical",
        workspace_path=str(config.PROJECT_DIR),
        conversation_id=None,
        db_path=tmp_db_path,
    )

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = "delete_confirm:143"
    query.message = MagicMock(spec=Message, message_thread_id=143)
    query.answer = AsyncMock()
    update.callback_query = query

    context = MagicMock()
    context.bot = MagicMock()
    context.bot.delete_forum_topic = AsyncMock(
        side_effect=Forbidden("Forbidden: bot lacks rights to delete topic")
    )

    with (
        patch("src.tasks.topic_queue.drain", new=AsyncMock(return_value=0)) as mock_drain,
        patch("src.agentapi.delete_conversation", new=AsyncMock()) as mock_del_conv,
        patch("src.handlers.commands.deliver_text", new=AsyncMock()) as mock_deliver,
        patch("src.config.logger.warning") as mock_logger_warning,
    ):
        await commands.delete_callback_handler(update, context)

        mock_drain.assert_awaited_once_with(143, chat_id=777)
        mock_del_conv.assert_not_called()
        context.bot.delete_forum_topic.assert_awaited_once_with(chat_id=777, message_thread_id=143)

        warning_calls = [call.args for call in mock_logger_warning.call_args_list]
        assert any(
            "Failed to delete_forum_topic" in str(args) and "permissions or API error" in str(args)
            for args in warning_calls
        )

        saved = await db.get_topic(777, 143, db_path=tmp_db_path)
        assert saved is None
        assert (777, 143) not in commands._deleting_topics

        mock_deliver.assert_awaited_once()
        del_args = mock_deliver.call_args[0]
        assert del_args[0] == context.bot
        assert del_args[1] == 777
        assert del_args[2] == 0
        assert "Hotfix v2.1 Critical" in del_args[3]
        assert "`Hotfix `v2.1` Critical`" not in del_args[3]
        assert "143" in del_args[3]
        assert "permanently deleted" in del_args[3]


setattr(
    test_delete_callback_handler_err_06_missing_topic_handled_gracefully,
    "ERR-06",
    True,
)
setattr(
    test_delete_callback_handler_err_06_missing_topic_telegram_error_resilience,
    "ERR-06",
    True,
)
setattr(
    test_delete_callback_handler_err_06_missing_topic_drain_failure_resilience,
    "ERR-06",
    True,
)
setattr(
    test_delete_callback_handler_err_06_null_or_missing_topic_name_fallback,
    "ERR-06",
    True,
)
setattr(
    test_delete_callback_handler_err_13_agentapi_rpc_failure_does_not_abort_deletion,
    "ERR-13",
    True,
)
setattr(
    test_delete_callback_handler_err_13_agentapi_filesystem_failure_does_not_abort_deletion,
    "ERR-13",
    True,
)
setattr(
    test_delete_callback_handler_err_13_agentapi_whitespace_conv_id_skipped,
    "ERR-13",
    True,
)
setattr(
    test_delete_callback_handler_err_13_deliver_text_failure_resilience,
    "ERR-13",
    True,
)
setattr(
    test_delete_callback_handler_err_14_bad_request_retains_db_deletion_and_notice,
    "ERR-14",
    True,
)
setattr(
    test_delete_callback_handler_err_14_forbidden_retains_db_deletion_and_notice,
    "ERR-14",
    True,
)
setattr(
    test_delete_callback_handler_err_14_backticks_and_none_conv_id_resilience,
    "ERR-14",
    True,
)


@pytest.mark.asyncio
async def test_delete_callback_handler_err_16_malformed_non_integer_thread_id(
    tmp_db_path, monkeypatch
):
    """Scenario [ERR-16]: Malformed non-integer thread ID handled gracefully without uncaught ValueError."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = "delete_confirm:not_an_int"
    query.message = MagicMock(spec=Message, message_thread_id=999)
    query.answer = AsyncMock()
    update.callback_query = query

    context = MagicMock()
    context.bot = MagicMock()
    context.bot.delete_forum_topic = AsyncMock()

    with (
        patch("src.tasks.topic_queue.drain", new=AsyncMock(return_value=0)) as mock_drain,
        patch("src.agentapi.delete_conversation", new=AsyncMock()) as mock_del_conv,
        patch("src.handlers.commands.deliver_text", new=AsyncMock()) as mock_deliver,
    ):
        await commands.delete_callback_handler(update, context)

        query.answer.assert_awaited_once_with()
        mock_drain.assert_not_called()
        mock_del_conv.assert_not_called()
        context.bot.delete_forum_topic.assert_not_called()
        mock_deliver.assert_not_called()
        assert len(commands._deleting_topics) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "missing_data", ["delete_confirm", "delete_confirm:", "delete_confirm:   "]
)
async def test_delete_callback_handler_err_16_malformed_missing_thread_id(
    tmp_db_path, monkeypatch, missing_data
):
    """Scenario [ERR-16]: Malformed empty or missing thread ID handled gracefully without exception."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = missing_data
    query.message = MagicMock(spec=Message, message_thread_id=999)
    query.answer = AsyncMock()
    update.callback_query = query

    context = MagicMock()
    context.bot = MagicMock()
    context.bot.delete_forum_topic = AsyncMock()

    with (
        patch("src.tasks.topic_queue.drain", new=AsyncMock(return_value=0)) as mock_drain,
        patch("src.agentapi.delete_conversation", new=AsyncMock()) as mock_del_conv,
        patch("src.handlers.commands.deliver_text", new=AsyncMock()) as mock_deliver,
    ):
        await commands.delete_callback_handler(update, context)

        query.answer.assert_awaited_once_with()
        mock_drain.assert_not_called()
        mock_del_conv.assert_not_called()
        context.bot.delete_forum_topic.assert_not_called()
        mock_deliver.assert_not_called()
        assert len(commands._deleting_topics) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "malformed_data", ["delete_confirm:0", "delete_confirm:-1", "delete_confirm:-999"]
)
async def test_delete_callback_handler_err_16_malformed_zero_or_negative_thread_id(
    tmp_db_path, monkeypatch, malformed_data
):
    """Scenario [ERR-16]: Non-positive thread ID treated as malformed and answered without deleting topic."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = malformed_data
    query.message = MagicMock(spec=Message, message_thread_id=999)
    query.answer = AsyncMock()
    update.callback_query = query

    context = MagicMock()
    context.bot = MagicMock()
    context.bot.delete_forum_topic = AsyncMock()

    with (
        patch("src.tasks.topic_queue.drain", new=AsyncMock(return_value=0)) as mock_drain,
        patch("src.agentapi.delete_conversation", new=AsyncMock()) as mock_del_conv,
        patch("src.handlers.commands.deliver_text", new=AsyncMock()) as mock_deliver,
    ):
        await commands.delete_callback_handler(update, context)

        query.answer.assert_awaited_once_with()
        mock_drain.assert_not_called()
        mock_del_conv.assert_not_called()
        context.bot.delete_forum_topic.assert_not_called()
        mock_deliver.assert_not_called()
        assert len(commands._deleting_topics) == 0


@pytest.mark.asyncio
async def test_delete_callback_handler_err_16_malformed_answer_failure_resilience(
    tmp_db_path, monkeypatch
):
    """Scenario [ERR-16]: Telegram failure when answering malformed query is logged without raising exception."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = "delete_confirm:bad_id"
    query.message = MagicMock(spec=Message, message_thread_id=999)
    query.answer = AsyncMock(side_effect=NetworkError("Telegram connection timed out"))
    update.callback_query = query

    context = MagicMock()
    context.bot = MagicMock()

    with patch("src.config.logger.warning") as mock_logger_warning:
        await commands.delete_callback_handler(update, context)

        query.answer.assert_awaited_once_with()
        warning_calls = [call.args for call in mock_logger_warning.call_args_list]
        assert any(
            "Failed to answer malformed delete callback query" in str(args)
            for args in warning_calls
        )
        assert len(commands._deleting_topics) == 0


setattr(
    test_delete_callback_handler_err_16_malformed_non_integer_thread_id,
    "ERR-16",
    True,
)
setattr(
    test_delete_callback_handler_err_16_malformed_missing_thread_id,
    "ERR-16",
    True,
)
setattr(
    test_delete_callback_handler_err_16_malformed_zero_or_negative_thread_id,
    "ERR-16",
    True,
)
setattr(
    test_delete_callback_handler_err_16_malformed_answer_failure_resilience,
    "ERR-16",
    True,
)


@pytest.mark.asyncio
async def test_directive_handler_dir_01_bare_plan_emits_force_reply(tmp_db_path, monkeypatch):
    """Scenario [DIR-01]: Bare Directive Triggers Instant ForceReply and Tailored Prompt.

    GIVEN an authorized Telegram user in an active forum topic,
    WHEN the user sends a bare '/plan' command with no inline arguments and not replying to any message,
    THEN the bot MUST respond in <100ms with a ForceReply(selective=True) interface,
    AND the reply message text MUST prompt the user for the plan instruction,
    AND a pending directive for '/plan' MUST be stored in PendingDirectiveTracker for (chat_id, thread_id).
    """
    from telegram import ForceReply
    from src.intake import PendingDirectiveTracker

    PendingDirectiveTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/plan",
        args=[],
    )

    await commands.directive_handler(update, context)

    update.message.reply_text.assert_called_once()
    reply_kwargs = update.message.reply_text.call_args[1]
    reply_markup = reply_kwargs.get("reply_markup")
    assert isinstance(reply_markup, ForceReply)
    assert reply_markup.selective is True

    reply_text = update.message.reply_text.call_args[0][0]
    assert "plan" in reply_text.lower()
    assert "instruction" in reply_text.lower()

    pending = PendingDirectiveTracker.get_pending(chat_id=777, thread_id=42)
    assert pending == "/plan"


@pytest.mark.asyncio
async def test_directive_handler_dir_02_inline_argument_dispatches_immediately(
    tmp_db_path, monkeypatch
):
    """Scenario [DIR-02]: Inline Argument Directive Executes Immediately Without ForceReply.

    GIVEN an authorized Telegram user in an active forum topic,
    WHEN the user sends '/plan Design the authentication database schema',
    THEN the bot MUST NOT send a ForceReply prompt,
    AND the prompt payload MUST be dispatched immediately to the Topic Queue with directive '/plan' anchored at index 0.
    """
    from src.intake import IngestedPrompt, PendingDirectiveTracker

    PendingDirectiveTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/plan Design the authentication database schema",
        args=["Design", "the", "authentication", "database", "schema"],
    )

    with patch("src.handlers.commands.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await commands.directive_handler(update, context)

        update.message.reply_text.assert_not_called()
        mock_dispatch.assert_called_once()

        ingested = mock_dispatch.call_args[0][0]
        assert isinstance(ingested, IngestedPrompt)
        assert ingested.chat_id == 777
        assert ingested.thread_id == 42
        assert ingested.prompt.startswith("/plan")
        assert "Design the authentication database schema" in ingested.prompt
        assert PendingDirectiveTracker.get_pending(777, 42) is None


setattr(test_directive_handler_dir_01_bare_plan_emits_force_reply, "DIR-01", True)
setattr(test_directive_handler_dir_02_inline_argument_dispatches_immediately, "DIR-02", True)


@pytest.mark.asyncio
async def test_directive_handler_dir_01_bare_goal_directive(tmp_db_path, monkeypatch):
    """Scenario [DIR-01]: Bare /goal directive triggers ForceReply with goal description prompt."""
    from telegram import ForceReply
    from src.intake import PendingDirectiveTracker

    PendingDirectiveTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=10,
        text="/goal",
        args=[],
    )

    await commands.directive_handler(update, context)

    update.message.reply_text.assert_called_once()
    reply_kwargs = update.message.reply_text.call_args[1]
    reply_markup = reply_kwargs.get("reply_markup")
    assert isinstance(reply_markup, ForceReply)
    assert reply_markup.selective is True

    reply_text = update.message.reply_text.call_args[0][0]
    assert "goal" in reply_text.lower()

    pending = PendingDirectiveTracker.get_pending(chat_id=777, thread_id=10)
    assert pending == "/goal"


@pytest.mark.asyncio
async def test_directive_handler_dir_02_inline_boost_directive(tmp_db_path, monkeypatch):
    """Scenario [DIR-02]: Inline /boost directive dispatches immediately without ForceReply."""
    from src.intake import IngestedPrompt, PendingDirectiveTracker

    PendingDirectiveTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=15,
        text="/boost Optimize the caching layer",
        args=["Optimize", "the", "caching", "layer"],
    )

    with patch("src.handlers.commands.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await commands.directive_handler(update, context)

        update.message.reply_text.assert_not_called()
        mock_dispatch.assert_called_once()

        ingested = mock_dispatch.call_args[0][0]
        assert isinstance(ingested, IngestedPrompt)
        assert ingested.chat_id == 777
        assert ingested.thread_id == 15
        assert ingested.prompt.startswith("/boost")
        assert "Optimize the caching layer" in ingested.prompt


setattr(test_directive_handler_dir_01_bare_goal_directive, "DIR-01", True)
setattr(test_directive_handler_dir_02_inline_boost_directive, "DIR-02", True)


@pytest.mark.asyncio
async def test_directive_handler_dir_02_multiline_inline_arguments_preserve_newlines(
    tmp_db_path, monkeypatch
):
    """Scenario [DIR-02]: Inline multiline argument preserves newlines and indentation."""
    from src.intake import IngestedPrompt, PendingDirectiveTracker

    PendingDirectiveTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    multiline_payload = "Design the schema:\n- users table\n- sessions table"
    full_text = f"/plan {multiline_payload}"
    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text=full_text,
        args=full_text.split()[1:],
    )

    with patch("src.handlers.commands.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await commands.directive_handler(update, context)

        mock_dispatch.assert_called_once()
        ingested = mock_dispatch.call_args[0][0]
        assert isinstance(ingested, IngestedPrompt)
        assert multiline_payload in ingested.prompt


setattr(test_directive_handler_dir_02_multiline_inline_arguments_preserve_newlines, "DIR-02", True)


@pytest.mark.asyncio
async def test_directive_handler_dir_01_slash_only_does_not_register_pending(
    tmp_db_path, monkeypatch
):
    """Scenario [DIR-01]: Lone slash without command token is ignored and does not set pending state."""
    from src.intake import PendingDirectiveTracker

    PendingDirectiveTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/",
        args=[],
    )

    await commands.directive_handler(update, context)

    update.message.reply_text.assert_not_called()
    assert PendingDirectiveTracker.get_pending(chat_id=777, thread_id=42) is None


setattr(test_directive_handler_dir_01_slash_only_does_not_register_pending, "DIR-01", True)


@pytest.mark.asyncio
async def test_directive_handler_dir_01_bare_directive_with_bot_mention(tmp_db_path, monkeypatch):
    """Scenario [DIR-01]: Bare directive with bot mention strips username and registers clean directive."""
    from telegram import ForceReply
    from src.intake import PendingDirectiveTracker

    PendingDirectiveTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=50,
        text="/plan@telemote_bot",
        args=[],
    )

    await commands.directive_handler(update, context)

    update.message.reply_text.assert_called_once()
    reply_kwargs = update.message.reply_text.call_args[1]
    reply_markup = reply_kwargs.get("reply_markup")
    assert isinstance(reply_markup, ForceReply)
    assert reply_markup.selective is True

    pending = PendingDirectiveTracker.get_pending(chat_id=777, thread_id=50)
    assert pending == "/plan"


setattr(test_directive_handler_dir_01_bare_directive_with_bot_mention, "DIR-01", True)


@pytest.mark.asyncio
async def test_directive_handler_dir_02_clears_prior_pending_directive(tmp_db_path, monkeypatch):
    """Scenario [DIR-02]: Inline directive invocation clears any existing pending directive for that topic."""
    from src.intake import IngestedPrompt, PendingDirectiveTracker

    PendingDirectiveTracker.reset_default()
    PendingDirectiveTracker.set_pending(chat_id=777, thread_id=42, directive="/boost")
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/plan Refactor database layer",
        args=["Refactor", "database", "layer"],
    )

    with patch("src.handlers.commands.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await commands.directive_handler(update, context)

        mock_dispatch.assert_called_once()
        ingested = mock_dispatch.call_args[0][0]
        assert isinstance(ingested, IngestedPrompt)
        assert ingested.prompt.startswith("/plan")
        assert PendingDirectiveTracker.get_pending(777, 42) is None


setattr(test_directive_handler_dir_02_clears_prior_pending_directive, "DIR-02", True)


@pytest.mark.asyncio
async def test_directive_handler_dir_03_reply_coupled_bare_directive_dispatches_immediately(
    tmp_db_path, monkeypatch
):
    """Scenario [DIR-03]: Reply-Coupled Bare Directive Dispatches Replied Message Content Immediately.

    GIVEN an authorized Telegram user replying to a message containing 'Refactor the user model',
    WHEN the user sends a bare '/boost' command as the reply,
    THEN the bot MUST NOT send ForceReply,
    AND the replied message content MUST be extracted as prompt payload,
    AND dispatched immediately to the Topic Queue with directive '/boost' anchored at index 0.
    """
    from src.intake import IngestedPrompt, PendingDirectiveTracker

    PendingDirectiveTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/boost",
        args=[],
    )
    replied_message = MagicMock(spec=Message)
    replied_message.text = "Refactor the user model"
    replied_message.caption = None
    update.message.reply_to_message = replied_message

    with patch("src.handlers.commands.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await commands.directive_handler(update, context)

        update.message.reply_text.assert_not_called()
        mock_dispatch.assert_called_once()

        ingested = mock_dispatch.call_args[0][0]
        assert isinstance(ingested, IngestedPrompt)
        assert ingested.chat_id == 777
        assert ingested.thread_id == 42
        assert ingested.prompt.startswith("/boost")
        assert "Refactor the user model" in ingested.prompt
        assert PendingDirectiveTracker.get_pending(777, 42) is None


setattr(
    test_directive_handler_dir_03_reply_coupled_bare_directive_dispatches_immediately,
    "DIR-03",
    True,
)


@pytest.mark.asyncio
async def test_directive_handler_dir_03_reply_coupled_caption_payload_dispatches_immediately(
    tmp_db_path, monkeypatch
):
    """Scenario [DIR-03]: Bare directive replying to message with caption dispatches caption as payload."""
    from src.intake import IngestedPrompt, PendingDirectiveTracker

    PendingDirectiveTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/boost",
        args=[],
    )
    replied_message = MagicMock(spec=Message)
    replied_message.text = None
    replied_message.caption = "Refactor the user model from caption"
    update.message.reply_to_message = replied_message

    with patch("src.handlers.commands.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await commands.directive_handler(update, context)

        update.message.reply_text.assert_not_called()
        mock_dispatch.assert_called_once()

        ingested = mock_dispatch.call_args[0][0]
        assert isinstance(ingested, IngestedPrompt)
        assert ingested.prompt.startswith("/boost")
        assert "Refactor the user model from caption" in ingested.prompt
        assert PendingDirectiveTracker.get_pending(777, 42) is None


setattr(
    test_directive_handler_dir_03_reply_coupled_caption_payload_dispatches_immediately,
    "DIR-03",
    True,
)


@pytest.mark.asyncio
async def test_directive_handler_dir_04_bot_mention_stripped_and_payload_dispatched(
    tmp_db_path, monkeypatch
):
    """Scenario [DIR-04]: Directive with Bot Mention Strips Mention and Handles Payload.

    GIVEN an authorized Telegram user in a group chat,
    WHEN the user sends '/plan@telemote_bot Refactor the intake debouncer',
    THEN the bot mention '@telemote_bot' MUST be stripped,
    AND the prompt payload MUST be dispatched immediately with normalized directive '/plan'.
    """
    from src.intake import IngestedPrompt, PendingDirectiveTracker

    PendingDirectiveTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=-1001234567890,
        thread_id=42,
        text="/plan@telemote_bot Refactor the intake debouncer",
        args=["Refactor", "the", "intake", "debouncer"],
    )
    update.effective_chat.type = "supergroup"

    with patch("src.handlers.commands.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await commands.directive_handler(update, context)

        update.message.reply_text.assert_not_called()
        mock_dispatch.assert_called_once()

        ingested = mock_dispatch.call_args[0][0]
        assert isinstance(ingested, IngestedPrompt)
        assert ingested.chat_id == -1001234567890
        assert ingested.thread_id == 42
        assert ingested.prompt.startswith("/plan")
        assert "@telemote_bot" not in ingested.prompt
        assert "Refactor the intake debouncer" in ingested.prompt
        assert PendingDirectiveTracker.get_pending(-1001234567890, 42) is None


setattr(test_directive_handler_dir_04_bot_mention_stripped_and_payload_dispatched, "DIR-04", True)


@pytest.mark.asyncio
async def test_directive_handler_dir_04_bot_mention_with_alias_normalized_and_dispatched(
    tmp_db_path, monkeypatch
):
    """Scenario [DIR-04]: Bot mention stripped with command alias normalized (e.g. /grill_me -> /grill-me)."""
    from src.intake import IngestedPrompt, PendingDirectiveTracker

    PendingDirectiveTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=-1001234567890,
        thread_id=42,
        text="/grill_me@telemote_bot Review the schema",
        args=["Review", "the", "schema"],
    )
    update.effective_chat.type = "supergroup"

    with patch("src.handlers.commands.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await commands.directive_handler(update, context)

        update.message.reply_text.assert_not_called()
        mock_dispatch.assert_called_once()

        ingested = mock_dispatch.call_args[0][0]
        assert isinstance(ingested, IngestedPrompt)
        assert ingested.prompt.startswith("/grill-me")
        assert "@telemote_bot" not in ingested.prompt
        assert "Review the schema" in ingested.prompt
        assert PendingDirectiveTracker.get_pending(-1001234567890, 42) is None


setattr(
    test_directive_handler_dir_04_bot_mention_with_alias_normalized_and_dispatched, "DIR-04", True
)


@pytest.mark.asyncio
async def test_directive_handler_dir_03_reply_coupled_quote_dispatches_quoted_text(
    tmp_db_path, monkeypatch
):
    """Scenario [DIR-03]: Bare directive replying with a quote dispatches the quoted excerpt as payload."""
    from src.intake import IngestedPrompt, PendingDirectiveTracker

    PendingDirectiveTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/boost",
        args=[],
    )
    replied_message = MagicMock(spec=Message)
    replied_message.text = "Long message body where only part is quoted"
    update.message.reply_to_message = replied_message
    quote_mock = MagicMock()
    quote_mock.text = "only part is quoted"
    update.message.quote = quote_mock

    with patch("src.handlers.commands.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await commands.directive_handler(update, context)

        update.message.reply_text.assert_not_called()
        mock_dispatch.assert_called_once()

        ingested = mock_dispatch.call_args[0][0]
        assert isinstance(ingested, IngestedPrompt)
        assert ingested.prompt.startswith("/boost")
        assert "only part is quoted" in ingested.prompt
        assert PendingDirectiveTracker.get_pending(777, 42) is None


setattr(test_directive_handler_dir_03_reply_coupled_quote_dispatches_quoted_text, "DIR-03", True)


@pytest.mark.asyncio
async def test_directive_handler_dir_03_reply_coupled_with_bot_mention_dispatches_cleanly(
    tmp_db_path, monkeypatch
):
    """Scenario [DIR-03] & [DIR-04]: Bare directive with bot mention replying to a message strips mention and dispatches."""
    from src.intake import IngestedPrompt, PendingDirectiveTracker

    PendingDirectiveTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=-1001234567890,
        thread_id=15,
        text="/boost@telemote_bot",
        args=[],
    )
    update.effective_chat.type = "supergroup"
    replied_message = MagicMock(spec=Message)
    replied_message.text = "Refactor the user model"
    replied_message.caption = None
    update.message.reply_to_message = replied_message

    with patch("src.handlers.commands.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await commands.directive_handler(update, context)

        update.message.reply_text.assert_not_called()
        mock_dispatch.assert_called_once()

        ingested = mock_dispatch.call_args[0][0]
        assert isinstance(ingested, IngestedPrompt)
        assert ingested.prompt.startswith("/boost")
        assert "@telemote_bot" not in ingested.prompt
        assert "Refactor the user model" in ingested.prompt
        assert PendingDirectiveTracker.get_pending(-1001234567890, 15) is None


setattr(
    test_directive_handler_dir_03_reply_coupled_with_bot_mention_dispatches_cleanly, "DIR-03", True
)
setattr(
    test_directive_handler_dir_03_reply_coupled_with_bot_mention_dispatches_cleanly, "DIR-04", True
)


@pytest.mark.asyncio
async def test_directive_handler_edge_07_bare_reply_to_empty_or_non_text_triggers_force_reply(
    tmp_db_path, monkeypatch
):
    """Scenario [EDGE-07]: Bare Directive Replying to Empty or Non-Text Message Triggers ForceReply Fallback."""
    from telegram import ForceReply
    from src.intake import PendingDirectiveTracker

    PendingDirectiveTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/plan",
        args=[],
    )
    replied_message = MagicMock(spec=Message)
    replied_message.text = None
    replied_message.caption = None
    update.message.reply_to_message = replied_message

    with patch("src.handlers.commands.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await commands.directive_handler(update, context)

        update.message.reply_text.assert_called_once()
        reply_kwargs = update.message.reply_text.call_args[1]
        reply_markup = reply_kwargs.get("reply_markup")
        assert isinstance(reply_markup, ForceReply)
        assert reply_markup.selective is True

        mock_dispatch.assert_not_called()
        pending = PendingDirectiveTracker.get_pending(chat_id=777, thread_id=42)
        assert pending == "/plan"


setattr(
    test_directive_handler_edge_07_bare_reply_to_empty_or_non_text_triggers_force_reply,
    "EDGE-07",
    True,
)


@pytest.mark.asyncio
async def test_directive_handler_dir_03_reply_coupled_str_quote_dispatches_cleanly(
    tmp_db_path, monkeypatch
):
    """Scenario [DIR-03]: Bare directive replying with quote provided as a string extracts and dispatches quoted text."""
    from src.intake import IngestedPrompt, PendingDirectiveTracker

    PendingDirectiveTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/boost",
        args=[],
    )
    replied_message = MagicMock(spec=Message)
    replied_message.text = "Full message that is not quoted"
    update.message.reply_to_message = replied_message
    update.message.quote = "only part is quoted as string"

    with patch("src.handlers.commands.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await commands.directive_handler(update, context)

        update.message.reply_text.assert_not_called()
        mock_dispatch.assert_called_once()

        ingested = mock_dispatch.call_args[0][0]
        assert isinstance(ingested, IngestedPrompt)
        assert ingested.prompt.startswith("/boost")
        assert "only part is quoted as string" in ingested.prompt
        assert "Full message that is not quoted" not in ingested.prompt
        assert PendingDirectiveTracker.get_pending(777, 42) is None


setattr(test_directive_handler_dir_03_reply_coupled_str_quote_dispatches_cleanly, "DIR-03", True)


@pytest.mark.asyncio
async def test_directive_handler_dir_03_reply_to_str_message_dispatches_cleanly(
    tmp_db_path, monkeypatch
):
    """Scenario [DIR-03]: Bare directive replying to message provided as direct string dispatches payload."""
    from src.intake import IngestedPrompt, PendingDirectiveTracker

    PendingDirectiveTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/boost",
        args=[],
    )
    update.message.reply_to_message = "Refactor the user model as string"

    with patch("src.handlers.commands.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await commands.directive_handler(update, context)

        update.message.reply_text.assert_not_called()
        mock_dispatch.assert_called_once()

        ingested = mock_dispatch.call_args[0][0]
        assert isinstance(ingested, IngestedPrompt)
        assert ingested.prompt.startswith("/boost")
        assert "Refactor the user model as string" in ingested.prompt
        assert PendingDirectiveTracker.get_pending(777, 42) is None


setattr(test_directive_handler_dir_03_reply_to_str_message_dispatches_cleanly, "DIR-03", True)


@pytest.mark.asyncio
async def test_directive_handler_edge_07_null_bytes_in_replied_message_triggers_force_reply(
    tmp_db_path, monkeypatch
):
    """Scenario [EDGE-07]: Bare directive replying to message containing only null bytes triggers ForceReply."""
    from telegram import ForceReply
    from src.intake import PendingDirectiveTracker

    PendingDirectiveTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/plan",
        args=[],
    )
    replied_message = MagicMock(spec=Message)
    replied_message.text = "  \x00\x00  "
    replied_message.caption = None
    update.message.reply_to_message = replied_message

    with patch("src.handlers.commands.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await commands.directive_handler(update, context)

        update.message.reply_text.assert_called_once()
        reply_kwargs = update.message.reply_text.call_args[1]
        reply_markup = reply_kwargs.get("reply_markup")
        assert isinstance(reply_markup, ForceReply)
        assert reply_markup.selective is True

        mock_dispatch.assert_not_called()
        pending = PendingDirectiveTracker.get_pending(chat_id=777, thread_id=42)
        assert pending == "/plan"


setattr(
    test_directive_handler_edge_07_null_bytes_in_replied_message_triggers_force_reply,
    "EDGE-07",
    True,
)


@pytest.mark.asyncio
async def test_directive_handler_dir_04_bot_mention_case_insensitive_stripping(
    tmp_db_path, monkeypatch
):
    """Scenario [DIR-04]: Bot mention with mixed-case username in supergroup is cleanly stripped."""
    from src.intake import IngestedPrompt, PendingDirectiveTracker

    PendingDirectiveTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=-1001234567890,
        thread_id=42,
        text="/PLAN@Telemote_Bot Refactor the intake debouncer",
        args=["Refactor", "the", "intake", "debouncer"],
    )
    update.effective_chat.type = "supergroup"

    with patch("src.handlers.commands.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await commands.directive_handler(update, context)

        update.message.reply_text.assert_not_called()
        mock_dispatch.assert_called_once()

        ingested = mock_dispatch.call_args[0][0]
        assert isinstance(ingested, IngestedPrompt)
        assert ingested.prompt.startswith("/plan")
        assert "@Telemote_Bot" not in ingested.prompt
        assert "@telemote_bot" not in ingested.prompt
        assert "Refactor the intake debouncer" in ingested.prompt
        assert PendingDirectiveTracker.get_pending(-1001234567890, 42) is None


setattr(test_directive_handler_dir_04_bot_mention_case_insensitive_stripping, "DIR-04", True)


@pytest.mark.asyncio
async def test_directive_handler_edge_01_bare_directive_with_whitespace_and_newlines_triggers_force_reply(
    tmp_db_path, monkeypatch
):
    """Scenario [EDGE-01]: Bare Directive with Whitespace Only Triggers ForceReply."""
    from telegram import ForceReply
    from src.intake import PendingDirectiveTracker

    PendingDirectiveTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/goal   \n\n\t  \n",
        args=[],
    )

    with patch("src.handlers.commands.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await commands.directive_handler(update, context)

        update.message.reply_text.assert_called_once()
        reply_args, reply_kwargs = update.message.reply_text.call_args
        assert reply_args[0] == "Please describe the goal to achieve:"
        reply_markup = reply_kwargs.get("reply_markup")
        assert isinstance(reply_markup, ForceReply)
        assert reply_markup.selective is True

        mock_dispatch.assert_not_called()
        pending = PendingDirectiveTracker.get_pending(chat_id=777, thread_id=42)
        assert pending == "/goal"


setattr(
    test_directive_handler_edge_01_bare_directive_with_whitespace_and_newlines_triggers_force_reply,
    "EDGE-01",
    True,
)


@pytest.mark.asyncio
async def test_directive_handler_edge_01_whitespace_only_args_triggers_force_reply(
    tmp_db_path, monkeypatch
):
    """Scenario [EDGE-01]: Directive with whitespace-only arguments in context.args triggers ForceReply."""
    from telegram import ForceReply
    from src.intake import PendingDirectiveTracker

    PendingDirectiveTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/goal",
        args=["   ", "\n", "\t  "],
    )

    with patch("src.handlers.commands.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await commands.directive_handler(update, context)

        update.message.reply_text.assert_called_once()
        reply_args, reply_kwargs = update.message.reply_text.call_args
        assert reply_args[0] == "Please describe the goal to achieve:"
        reply_markup = reply_kwargs.get("reply_markup")
        assert isinstance(reply_markup, ForceReply)
        assert reply_markup.selective is True

        mock_dispatch.assert_not_called()
        pending = PendingDirectiveTracker.get_pending(chat_id=777, thread_id=42)
        assert pending == "/goal"


setattr(
    test_directive_handler_edge_01_whitespace_only_args_triggers_force_reply,
    "EDGE-01",
    True,
)


@pytest.mark.asyncio
async def test_directive_handler_edge_07_reply_to_sticker_only_message_triggers_force_reply(
    tmp_db_path, monkeypatch
):
    """Scenario [EDGE-07]: Replying to message containing only a sticker without caption triggers ForceReply fallback."""
    from telegram import ForceReply, Sticker
    from src.intake import PendingDirectiveTracker

    PendingDirectiveTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/plan",
        args=[],
    )
    replied_message = MagicMock(spec=Message)
    replied_message.text = None
    replied_message.caption = None
    replied_message.sticker = MagicMock(spec=Sticker)
    update.message.reply_to_message = replied_message

    with patch("src.handlers.commands.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await commands.directive_handler(update, context)

        update.message.reply_text.assert_called_once()
        reply_args, reply_kwargs = update.message.reply_text.call_args
        assert reply_args[0] == "Please provide your instructions for the plan:"
        reply_markup = reply_kwargs.get("reply_markup")
        assert isinstance(reply_markup, ForceReply)
        assert reply_markup.selective is True

        mock_dispatch.assert_not_called()
        pending = PendingDirectiveTracker.get_pending(chat_id=777, thread_id=42)
        assert pending == "/plan"


setattr(
    test_directive_handler_edge_07_reply_to_sticker_only_message_triggers_force_reply,
    "EDGE-07",
    True,
)


@pytest.mark.asyncio
async def test_directive_handler_edge_07_reply_to_media_without_caption_triggers_force_reply(
    tmp_db_path, monkeypatch
):
    """Scenario [EDGE-07]: Replying to message containing media with whitespace/empty caption triggers ForceReply fallback."""
    from telegram import ForceReply, PhotoSize
    from src.intake import PendingDirectiveTracker

    PendingDirectiveTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/plan   \n  ",
        args=[],
    )
    replied_message = MagicMock(spec=Message)
    replied_message.text = None
    replied_message.caption = "   \n\t  "
    replied_message.photo = [MagicMock(spec=PhotoSize)]
    update.message.reply_to_message = replied_message

    with patch("src.handlers.commands.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await commands.directive_handler(update, context)

        update.message.reply_text.assert_called_once()
        reply_args, reply_kwargs = update.message.reply_text.call_args
        assert reply_args[0] == "Please provide your instructions for the plan:"
        reply_markup = reply_kwargs.get("reply_markup")
        assert isinstance(reply_markup, ForceReply)
        assert reply_markup.selective is True

        mock_dispatch.assert_not_called()
        pending = PendingDirectiveTracker.get_pending(chat_id=777, thread_id=42)
        assert pending == "/plan"


setattr(
    test_directive_handler_edge_07_reply_to_media_without_caption_triggers_force_reply,
    "EDGE-07",
    True,
)


@pytest.mark.asyncio
async def test_directive_handler_edge_07_reply_to_whitespace_only_text_message_triggers_force_reply(
    tmp_db_path, monkeypatch
):
    """Scenario [EDGE-07]: Replying to message containing only whitespace text triggers ForceReply fallback."""
    from telegram import ForceReply
    from src.intake import PendingDirectiveTracker

    PendingDirectiveTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/plan",
        args=[],
    )
    replied_message = MagicMock(spec=Message)
    replied_message.text = "   \n\t  \r\n  "
    replied_message.caption = None
    update.message.reply_to_message = replied_message

    with patch("src.handlers.commands.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await commands.directive_handler(update, context)

        update.message.reply_text.assert_called_once()
        reply_args, reply_kwargs = update.message.reply_text.call_args
        assert reply_args[0] == "Please provide your instructions for the plan:"
        reply_markup = reply_kwargs.get("reply_markup")
        assert isinstance(reply_markup, ForceReply)
        assert reply_markup.selective is True

        mock_dispatch.assert_not_called()
        pending = PendingDirectiveTracker.get_pending(chat_id=777, thread_id=42)
        assert pending == "/plan"


setattr(
    test_directive_handler_edge_07_reply_to_whitespace_only_text_message_triggers_force_reply,
    "EDGE-07",
    True,
)


@pytest.mark.asyncio
async def test_directive_handler_err_01_unauthorized_user_directive_rejected_silently(
    tmp_db_path, monkeypatch
):
    """Scenario [ERR-01]: Unauthorized User Directive Invocation Rejected Silently.

    GIVEN an incoming Telegram update containing '/plan Design schema',
    WHEN check_auth evaluates the sender and returns False,
    THEN the command handler MUST immediately terminate without replying,
    AND NO message MUST be dispatched to the Topic Queue.
    """
    from src.intake import PendingDirectiveTracker

    PendingDirectiveTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=999,
        chat_id=777,
        thread_id=42,
        text="/plan Design schema",
        args=["Design", "schema"],
    )

    with patch("src.handlers.commands.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await commands.directive_handler(update, context)

        update.message.reply_text.assert_not_called()
        context.bot.send_message.assert_not_called()
        mock_dispatch.assert_not_called()
        assert PendingDirectiveTracker.get_pending(chat_id=777, thread_id=42) is None


@pytest.mark.asyncio
async def test_directive_handler_err_01_check_auth_evaluates_false_terminates_immediately(
    tmp_db_path, monkeypatch
):
    """Scenario [ERR-01]: check_auth returning False terminates immediately without replies or dispatch."""
    from src.intake import PendingDirectiveTracker

    PendingDirectiveTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr("src.handlers.commands.check_auth", lambda update: False)
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/plan Design schema",
        args=["Design", "schema"],
    )

    with patch("src.handlers.commands.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await commands.directive_handler(update, context)

        update.message.reply_text.assert_not_called()
        context.bot.send_message.assert_not_called()
        mock_dispatch.assert_not_called()
        assert PendingDirectiveTracker.get_pending(chat_id=777, thread_id=42) is None


@pytest.mark.asyncio
async def test_directive_handler_err_08_plan_punctuation_arguments_preserved_and_dispatched(
    tmp_db_path, monkeypatch
):
    """Scenario [ERR-08]: Directive Invoked with Only Punctuation or Delimiters Safely Sanitized.

    GIVEN an authorized Telegram user sending '/plan ???' or '/boost ...',
    WHEN directive_handler processes the arguments,
    THEN the handler MUST preserve the argument string without crashing,
    AND MUST dispatch the instruction to the Topic Queue with the directive anchored at index 0.
    """
    from src.intake import IngestedPrompt, PendingDirectiveTracker

    PendingDirectiveTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/plan ???",
        args=["???"],
    )

    with patch("src.handlers.commands.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await commands.directive_handler(update, context)

        update.message.reply_text.assert_not_called()
        mock_dispatch.assert_called_once()

        ingested = mock_dispatch.call_args[0][0]
        assert isinstance(ingested, IngestedPrompt)
        assert ingested.chat_id == 777
        assert ingested.thread_id == 42
        assert ingested.prompt.startswith("/plan")
        assert "???" in ingested.prompt
        assert PendingDirectiveTracker.get_pending(chat_id=777, thread_id=42) is None


@pytest.mark.asyncio
async def test_directive_handler_err_08_boost_ellipsis_arguments_preserved_and_dispatched(
    tmp_db_path, monkeypatch
):
    """Scenario [ERR-08]: Directive '/boost ...' preserves ellipsis arguments and dispatches immediately."""
    from src.intake import IngestedPrompt, PendingDirectiveTracker

    PendingDirectiveTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text="/boost ...",
        args=["..."],
    )

    with patch("src.handlers.commands.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await commands.directive_handler(update, context)

        update.message.reply_text.assert_not_called()
        mock_dispatch.assert_called_once()

        ingested = mock_dispatch.call_args[0][0]
        assert isinstance(ingested, IngestedPrompt)
        assert ingested.chat_id == 777
        assert ingested.thread_id == 42
        assert ingested.prompt.startswith("/boost")
        assert "..." in ingested.prompt
        assert PendingDirectiveTracker.get_pending(chat_id=777, thread_id=42) is None


@pytest.mark.asyncio
async def test_directive_handler_err_08_delimiters_and_symbols_preserved(tmp_db_path, monkeypatch):
    """Scenario [ERR-08]: Directive with delimiters and symbols preserves characters without crashing."""
    from src.intake import IngestedPrompt, PendingDirectiveTracker

    PendingDirectiveTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    delimiters = "::: --- !!! ??? ###"
    update, context = make_mock_update(
        user_id=123,
        chat_id=777,
        thread_id=42,
        text=f"/plan {delimiters}",
        args=delimiters.split(),
    )

    with patch("src.handlers.commands.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await commands.directive_handler(update, context)

        update.message.reply_text.assert_not_called()
        mock_dispatch.assert_called_once()

        ingested = mock_dispatch.call_args[0][0]
        assert isinstance(ingested, IngestedPrompt)
        assert ingested.chat_id == 777
        assert ingested.thread_id == 42
        assert ingested.prompt.startswith("/plan")
        assert delimiters in ingested.prompt
        assert PendingDirectiveTracker.get_pending(chat_id=777, thread_id=42) is None


setattr(
    test_directive_handler_err_01_unauthorized_user_directive_rejected_silently,
    "ERR-01",
    True,
)
setattr(
    test_directive_handler_err_01_check_auth_evaluates_false_terminates_immediately,
    "ERR-01",
    True,
)
setattr(
    test_directive_handler_err_08_plan_punctuation_arguments_preserved_and_dispatched,
    "ERR-08",
    True,
)
setattr(
    test_directive_handler_err_08_boost_ellipsis_arguments_preserved_and_dispatched,
    "ERR-08",
    True,
)
setattr(
    test_directive_handler_err_08_delimiters_and_symbols_preserved,
    "ERR-08",
    True,
)


@pytest.mark.asyncio
async def test_effort_bare_handler_eff_01_default_medium(tmp_db_path, monkeypatch):
    """[EFF-01] Bare /effort command displays current setting (defaulting to medium) and inline selection keyboard."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123, chat_id=777, thread_id=42, text="/effort", args=[]
    )
    await commands.effort_handler(update, context)

    update.message.reply_text.assert_called_once()
    call_args, call_kwargs = update.message.reply_text.call_args
    reply_text = call_args[0] if call_args else call_kwargs.get("text", "")
    assert "medium" in reply_text.lower()

    reply_markup = call_kwargs.get("reply_markup")
    assert reply_markup is not None
    assert isinstance(reply_markup, InlineKeyboardMarkup)
    buttons = [btn for row in reply_markup.inline_keyboard for btn in row]

    button_callbacks = [b.callback_data for b in buttons]
    assert "effort_set:low" in button_callbacks
    assert "effort_set:medium" in button_callbacks
    assert "effort_set:high" in button_callbacks

    low_btn = next(b for b in buttons if b.callback_data == "effort_set:low")
    med_btn = next(b for b in buttons if b.callback_data == "effort_set:medium")
    high_btn = next(b for b in buttons if b.callback_data == "effort_set:high")
    assert "🟢 Low" in low_btn.text
    assert "🟡 Medium" in med_btn.text
    assert "🔴 High" in high_btn.text


@pytest.mark.asyncio
async def test_effort_bare_handler_eff_01_existing_setting(tmp_db_path, monkeypatch):
    """[EFF-01] Bare /effort command queries SQLite and displays active effort setting when set to high."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=55,
        topic_name="Reasoning Topic",
        effort="high",
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(
        user_id=123, chat_id=777, thread_id=55, text="/effort", args=[]
    )
    await commands.effort_handler(update, context)

    update.message.reply_text.assert_called_once()
    call_args, call_kwargs = update.message.reply_text.call_args
    reply_text = call_args[0] if call_args else call_kwargs.get("text", "")
    assert "high" in reply_text.lower()

    reply_markup = call_kwargs.get("reply_markup")
    assert reply_markup is not None
    assert isinstance(reply_markup, InlineKeyboardMarkup)


@pytest.mark.asyncio
async def test_effort_bare_handler_unauthorized_user_ignored(tmp_db_path, monkeypatch):
    """Verifies that unauthorized user calling /effort is ignored."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=999, chat_id=777, thread_id=42, text="/effort", args=[]
    )
    await commands.effort_handler(update, context)

    update.message.reply_text.assert_not_called()


@pytest.mark.asyncio
async def test_effort_callback_handler_eff_04_updates_effort_and_edits_message(
    tmp_db_path, monkeypatch
):
    """[EFF-04] Interactive callback query updates effort in SQLite and edits message inline."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=42,
        topic_name="Test Topic",
        effort="medium",
        db_path=tmp_db_path,
    )

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = "effort_set:low"
    query.message = MagicMock(spec=Message)
    query.message.message_thread_id = 42
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock()
    update.callback_query = query
    context = MagicMock()

    await commands.effort_callback_handler(update, context)

    query.answer.assert_called_once()
    query.edit_message_text.assert_called_once()
    call_args, call_kwargs = query.edit_message_text.call_args
    edited_text = call_args[0] if call_args else call_kwargs.get("text", "")
    assert "low" in edited_text.lower()

    topic = await db.get_topic(chat_id=777, thread_id=42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["effort"] == "low"


@pytest.mark.asyncio
async def test_effort_callback_handler_eff_04_unregistered_topic_creates_and_persists(
    tmp_db_path, monkeypatch
):
    """[EFF-04] Callback query on unregistered topic initializes topic record with selected effort."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=888)
    query = MagicMock()
    query.data = "effort_set:high"
    query.message = MagicMock(spec=Message)
    query.message.message_thread_id = 99
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock()
    update.callback_query = query
    context = MagicMock()

    await commands.effort_callback_handler(update, context)

    query.answer.assert_called_once()
    query.edit_message_text.assert_called_once()
    call_args, call_kwargs = query.edit_message_text.call_args
    edited_text = call_args[0] if call_args else call_kwargs.get("text", "")
    assert "high" in edited_text.lower()

    topic = await db.get_topic(chat_id=888, thread_id=99, db_path=tmp_db_path)
    assert topic is not None
    assert topic["effort"] == "high"


@pytest.mark.asyncio
async def test_effort_callback_handler_unauthorized_user_ignored(tmp_db_path, monkeypatch):
    """Verifies that unauthorized user clicking effort callback query does not update SQLite."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=42,
        topic_name="Test Topic",
        effort="medium",
        db_path=tmp_db_path,
    )

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=999)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = "effort_set:low"
    query.message = MagicMock(spec=Message)
    query.message.message_thread_id = 42
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock()
    update.callback_query = query
    context = MagicMock()

    await commands.effort_callback_handler(update, context)

    query.edit_message_text.assert_not_called()
    topic = await db.get_topic(chat_id=777, thread_id=42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["effort"] == "medium"


setattr(test_effort_bare_handler_eff_01_default_medium, "EFF-01", True)
setattr(test_effort_bare_handler_eff_01_existing_setting, "EFF-01", True)
setattr(test_effort_callback_handler_eff_04_updates_effort_and_edits_message, "EFF-04", True)
setattr(test_effort_callback_handler_eff_04_unregistered_topic_creates_and_persists, "EFF-04", True)


@pytest.mark.asyncio
async def test_effort_validation_edge_eff_invalid(tmp_db_path, monkeypatch):
    """[EDGE-EFF-INVALID] Invalid effort argument warns user listing options without modifying database."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=42,
        topic_name="Existing Topic",
        effort="low",
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(
        user_id=123, chat_id=777, thread_id=42, text="/effort ultra", args=["ultra"]
    )
    await commands.effort_handler(update, context)

    topic = await db.get_topic(chat_id=777, thread_id=42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["effort"] == "low"

    update.message.reply_text.assert_called_once()
    call_args, call_kwargs = update.message.reply_text.call_args
    reply_text = call_args[0] if call_args else call_kwargs.get("text", "")
    assert "ultra" in reply_text
    assert "low" in reply_text.lower()
    assert "medium" in reply_text.lower()
    assert "high" in reply_text.lower()


@pytest.mark.asyncio
async def test_effort_validation_edge_eff_invalid_multi_word(tmp_db_path, monkeypatch):
    """[EDGE-EFF-INVALID] Multi-word unrecognized arguments are rejected without partial prefix matching."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=42,
        topic_name="Existing Topic",
        effort="low",
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(
        user_id=123, chat_id=777, thread_id=42, text="/effort high extra", args=["high", "extra"]
    )
    await commands.effort_handler(update, context)

    topic = await db.get_topic(chat_id=777, thread_id=42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["effort"] == "low"

    update.message.reply_text.assert_called_once()
    call_args, call_kwargs = update.message.reply_text.call_args
    reply_text = call_args[0] if call_args else call_kwargs.get("text", "")
    assert "high extra" in reply_text
    assert "⚠️" in reply_text
    assert "low" in reply_text.lower()
    assert "medium" in reply_text.lower()
    assert "high" in reply_text.lower()


@pytest.mark.asyncio
async def test_effort_validation_edge_eff_case_insensitive(tmp_db_path, monkeypatch):
    """[EDGE-EFF-CASE-INSENSITIVE] Effort argument strips whitespace, normalizes casing, updates SQLite and confirms."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=42,
        topic_name="Existing Topic",
        effort="low",
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(
        user_id=123, chat_id=777, thread_id=42, text="/effort   HIGH  ", args=["   HIGH  "]
    )
    await commands.effort_handler(update, context)

    topic = await db.get_topic(chat_id=777, thread_id=42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["effort"] == "high"

    update.message.reply_text.assert_called_once()
    call_args, call_kwargs = update.message.reply_text.call_args
    reply_text = call_args[0] if call_args else call_kwargs.get("text", "")
    assert "high" in reply_text.lower()
    assert "✅" in reply_text or "set to" in reply_text.lower()


@pytest.mark.asyncio
async def test_effort_validation_edge_eff_whitespace_only_shows_menu(tmp_db_path, monkeypatch):
    """[EDGE-EFF-CASE-INSENSITIVE] Whitespace-only argument is treated as bare command presenting interactive keyboard."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=42,
        topic_name="Existing Topic",
        effort="high",
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(
        user_id=123, chat_id=777, thread_id=42, text="/effort    ", args=["   "]
    )
    await commands.effort_handler(update, context)

    update.message.reply_text.assert_called_once()
    call_args, call_kwargs = update.message.reply_text.call_args
    reply_text = call_args[0] if call_args else call_kwargs.get("text", "")
    assert "Reasoning Effort Setting" in reply_text
    assert "high" in reply_text
    reply_markup = call_kwargs.get("reply_markup")
    assert reply_markup is not None
    assert isinstance(reply_markup, InlineKeyboardMarkup)


@pytest.mark.asyncio
async def test_effort_validation_edge_eff_disjoint_whitespace_chunks(tmp_db_path, monkeypatch):
    """[EDGE-EFF-CASE-INSENSITIVE] Normalizes disjoint whitespace chunks to clean lowercased target effort."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=42,
        topic_name="Existing Topic",
        effort="high",
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(
        user_id=123, chat_id=777, thread_id=42, text="/effort   low  ", args=["  ", "LOW", " "]
    )
    await commands.effort_handler(update, context)

    topic = await db.get_topic(chat_id=777, thread_id=42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["effort"] == "low"

    update.message.reply_text.assert_called_once()
    call_args, call_kwargs = update.message.reply_text.call_args
    reply_text = call_args[0] if call_args else call_kwargs.get("text", "")
    assert "low" in reply_text.lower()
    assert "✅" in reply_text


@pytest.mark.asyncio
async def test_effort_validation_unregistered_topic_creates_and_persists(tmp_db_path, monkeypatch):
    """Verifies that /effort on an unregistered topic initializes topic record with validated effort."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123, chat_id=888, thread_id=99, text="/effort Medium", args=["Medium"]
    )
    await commands.effort_handler(update, context)

    topic = await db.get_topic(chat_id=888, thread_id=99, db_path=tmp_db_path)
    assert topic is not None
    assert topic["effort"] == "medium"

    update.message.reply_text.assert_called_once()
    call_args, call_kwargs = update.message.reply_text.call_args
    reply_text = call_args[0] if call_args else call_kwargs.get("text", "")
    assert "medium" in reply_text.lower()


setattr(test_effort_validation_edge_eff_invalid, "EDGE-EFF-INVALID", True)
setattr(test_effort_validation_edge_eff_invalid_multi_word, "EDGE-EFF-INVALID", True)
setattr(test_effort_validation_edge_eff_case_insensitive, "EDGE-EFF-CASE-INSENSITIVE", True)
setattr(
    test_effort_validation_edge_eff_whitespace_only_shows_menu, "EDGE-EFF-CASE-INSENSITIVE", True
)
setattr(
    test_effort_validation_edge_eff_disjoint_whitespace_chunks, "EDGE-EFF-CASE-INSENSITIVE", True
)


@pytest.mark.asyncio
async def test_effort_callback_error_edge_eff_callback_stale_corrupted(tmp_db_path, monkeypatch):
    """[EDGE-EFF-CALLBACK-STALE] Rejects corrupted payload, alerts user, and preserves database state."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=42,
        topic_name="Test Topic",
        effort="medium",
        db_path=tmp_db_path,
    )

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = "effort_set:corrupted_value"
    query.message = MagicMock(spec=Message)
    query.message.message_thread_id = 42
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock()
    update.callback_query = query
    context = MagicMock()

    await commands.effort_callback_handler(update, context)

    query.answer.assert_awaited_once()
    call_args, call_kwargs = query.answer.call_args
    show_alert = call_kwargs.get("show_alert")
    if show_alert is None and len(call_args) > 1:
        show_alert = call_args[1]
    assert show_alert is True
    alert_text = call_args[0] if call_args else call_kwargs.get("text", "")
    assert any(term in alert_text.lower() for term in ["invalid", "expired", "effort"])

    query.edit_message_text.assert_not_called()
    topic = await db.get_topic(chat_id=777, thread_id=42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["effort"] == "medium"


@pytest.mark.asyncio
async def test_effort_callback_error_edge_eff_callback_stale_empty(tmp_db_path, monkeypatch):
    """[EDGE-EFF-CALLBACK-STALE] Rejects empty payload, alerts user, and preserves database state."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=42,
        topic_name="Test Topic",
        effort="medium",
        db_path=tmp_db_path,
    )

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = ""
    query.message = MagicMock(spec=Message)
    query.message.message_thread_id = 42
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock()
    update.callback_query = query
    context = MagicMock()

    await commands.effort_callback_handler(update, context)

    query.answer.assert_awaited_once()
    call_args, call_kwargs = query.answer.call_args
    show_alert = call_kwargs.get("show_alert")
    if show_alert is None and len(call_args) > 1:
        show_alert = call_args[1]
    assert show_alert is True

    query.edit_message_text.assert_not_called()
    topic = await db.get_topic(chat_id=777, thread_id=42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["effort"] == "medium"


@pytest.mark.asyncio
async def test_effort_callback_error_edge_eff_callback_stale_unrecognized_prefix(
    tmp_db_path, monkeypatch
):
    """[EDGE-EFF-CALLBACK-STALE] Rejects unrecognized payload prefix with alert and preserves database state."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=42,
        topic_name="Test Topic",
        effort="medium",
        db_path=tmp_db_path,
    )

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = "invalid_prefix:high"
    query.message = MagicMock(spec=Message)
    query.message.message_thread_id = 42
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock()
    update.callback_query = query
    context = MagicMock()

    await commands.effort_callback_handler(update, context)

    query.answer.assert_awaited_once()
    call_args, call_kwargs = query.answer.call_args
    show_alert = call_kwargs.get("show_alert")
    if show_alert is None and len(call_args) > 1:
        show_alert = call_args[1]
    assert show_alert is True

    query.edit_message_text.assert_not_called()
    topic = await db.get_topic(chat_id=777, thread_id=42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["effort"] == "medium"


@pytest.mark.asyncio
async def test_effort_callback_error_err_eff_tg_callback_fail_answer_network_error(
    tmp_db_path, monkeypatch
):
    """[ERR-EFF-TG-CALLBACK-FAIL] Catches NetworkError on query.answer, logs warning, and commits effort to SQLite."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=42,
        topic_name="Test Topic",
        effort="medium",
        db_path=tmp_db_path,
    )

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = "effort_set:high"
    query.message = MagicMock(spec=Message)
    query.message.message_thread_id = 42
    query.answer = AsyncMock(side_effect=NetworkError("Telegram server connection reset"))
    query.edit_message_text = AsyncMock()
    update.callback_query = query
    context = MagicMock()

    with patch.object(config.logger, "warning") as mock_log_warn:
        await commands.effort_callback_handler(update, context)
        mock_log_warn.assert_called()

    topic = await db.get_topic(chat_id=777, thread_id=42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["effort"] == "high"


@pytest.mark.asyncio
async def test_effort_callback_error_err_eff_tg_callback_fail_answer_timeout(
    tmp_db_path, monkeypatch
):
    """[ERR-EFF-TG-CALLBACK-FAIL] Catches TimedOut on query.answer, logs warning, and commits effort to SQLite."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=42,
        topic_name="Test Topic",
        effort="medium",
        db_path=tmp_db_path,
    )

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = "effort_set:low"
    query.message = MagicMock(spec=Message)
    query.message.message_thread_id = 42
    query.answer = AsyncMock(side_effect=TimedOut("Telegram request timed out"))
    query.edit_message_text = AsyncMock()
    update.callback_query = query
    context = MagicMock()

    with patch.object(config.logger, "warning") as mock_log_warn:
        await commands.effort_callback_handler(update, context)
        mock_log_warn.assert_called()

    topic = await db.get_topic(chat_id=777, thread_id=42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["effort"] == "low"


@pytest.mark.asyncio
async def test_effort_callback_error_err_eff_tg_callback_fail_edit_message_network_error(
    tmp_db_path, monkeypatch
):
    """[ERR-EFF-TG-CALLBACK-FAIL] Catches NetworkError on query.edit_message_text, logs warning, and commits effort to SQLite."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=42,
        topic_name="Test Topic",
        effort="medium",
        db_path=tmp_db_path,
    )

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = "effort_set:high"
    query.message = MagicMock(spec=Message)
    query.message.message_thread_id = 42
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock(
        side_effect=NetworkError("Telegram server connection reset")
    )
    update.callback_query = query
    context = MagicMock()

    with patch.object(config.logger, "warning") as mock_log_warn:
        await commands.effort_callback_handler(update, context)
        mock_log_warn.assert_called()

    topic = await db.get_topic(chat_id=777, thread_id=42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["effort"] == "high"


@pytest.mark.asyncio
async def test_effort_callback_error_err_eff_tg_callback_fail_edit_message_timeout(
    tmp_db_path, monkeypatch
):
    """[ERR-EFF-TG-CALLBACK-FAIL] Catches TimedOut on query.edit_message_text, logs warning, and commits effort to SQLite."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=42,
        topic_name="Test Topic",
        effort="medium",
        db_path=tmp_db_path,
    )

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = "effort_set:high"
    query.message = MagicMock(spec=Message)
    query.message.message_thread_id = 42
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock(side_effect=TimedOut("Telegram request timed out"))
    update.callback_query = query
    context = MagicMock()

    with patch.object(config.logger, "warning") as mock_log_warn:
        await commands.effort_callback_handler(update, context)
        mock_log_warn.assert_called()

    topic = await db.get_topic(chat_id=777, thread_id=42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["effort"] == "high"


setattr(
    test_effort_callback_error_edge_eff_callback_stale_corrupted, "EDGE-EFF-CALLBACK-STALE", True
)
setattr(test_effort_callback_error_edge_eff_callback_stale_empty, "EDGE-EFF-CALLBACK-STALE", True)
setattr(
    test_effort_callback_error_edge_eff_callback_stale_unrecognized_prefix,
    "EDGE-EFF-CALLBACK-STALE",
    True,
)
setattr(
    test_effort_callback_error_err_eff_tg_callback_fail_answer_network_error,
    "ERR-EFF-TG-CALLBACK-FAIL",
    True,
)
setattr(
    test_effort_callback_error_err_eff_tg_callback_fail_answer_timeout,
    "ERR-EFF-TG-CALLBACK-FAIL",
    True,
)
setattr(
    test_effort_callback_error_err_eff_tg_callback_fail_edit_message_network_error,
    "ERR-EFF-TG-CALLBACK-FAIL",
    True,
)
setattr(
    test_effort_callback_error_err_eff_tg_callback_fail_edit_message_timeout,
    "ERR-EFF-TG-CALLBACK-FAIL",
    True,
)


@pytest.mark.asyncio
async def test_effort_db_mutation_failure_err_eff_db_fail_save_topic(tmp_db_path, monkeypatch):
    """[ERR-EFF-DB-FAIL] Database mutation failure on save_topic logs error, prevents crash, and notifies user."""
    import sqlite3

    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123, chat_id=777, thread_id=42, text="/effort medium", args=["medium"]
    )

    with (
        patch("src.db.save_topic", side_effect=sqlite3.OperationalError("disk I/O error")),
        patch.object(config.logger, "error") as mock_log_err,
    ):
        await commands.effort_handler(update, context)

        mock_log_err.assert_called()
        update.message.reply_text.assert_called_once()
        reply_text = update.message.reply_text.call_args[0][0]
        assert any(
            phrase in reply_text.lower()
            for phrase in ["could not be saved", "failed to save", "error"]
        )
        assert any(phrase in reply_text.lower() for phrase in ["setting", "effort"])


@pytest.mark.asyncio
async def test_effort_db_mutation_failure_err_eff_db_fail_update_effort(tmp_db_path, monkeypatch):
    """[ERR-EFF-DB-FAIL] Database mutation failure on update_topic_effort logs error, prevents crash, and notifies user."""
    import sqlite3

    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=42,
        topic_name="Existing Topic",
        effort="low",
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(
        user_id=123, chat_id=777, thread_id=42, text="/effort high", args=["high"]
    )

    with (
        patch("src.db.update_topic_effort", side_effect=sqlite3.OperationalError("disk I/O error")),
        patch.object(config.logger, "error") as mock_log_err,
    ):
        await commands.effort_handler(update, context)

        mock_log_err.assert_called()
        update.message.reply_text.assert_called_once()
        reply_text = update.message.reply_text.call_args[0][0]
        assert any(
            phrase in reply_text.lower()
            for phrase in ["could not be saved", "failed to save", "error"]
        )


@pytest.mark.asyncio
async def test_effort_callback_db_mutation_failure_err_eff_db_fail(tmp_db_path, monkeypatch):
    """[ERR-EFF-DB-FAIL] Database mutation failure on callback query logs error, prevents crash, and alerts user."""
    import sqlite3

    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=42,
        topic_name="Existing Topic",
        effort="low",
        db_path=tmp_db_path,
    )

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = "effort_set:high"
    query.message = MagicMock(spec=Message)
    query.message.message_thread_id = 42
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock()
    update.callback_query = query
    context = MagicMock()

    with (
        patch("src.db.update_topic_effort", side_effect=sqlite3.OperationalError("disk I/O error")),
        patch.object(config.logger, "error") as mock_log_err,
    ):
        await commands.effort_callback_handler(update, context)

        mock_log_err.assert_called()
        query.answer.assert_called_once()
        alert_text = query.answer.call_args[0][0]
        assert any(
            phrase in alert_text.lower()
            for phrase in ["could not be saved", "failed to save", "error"]
        )
        assert query.answer.call_args[1].get("show_alert") is True


setattr(
    test_effort_db_mutation_failure_err_eff_db_fail_save_topic,
    "ERR-EFF-DB-FAIL",
    True,
)
setattr(
    test_effort_db_mutation_failure_err_eff_db_fail_update_effort,
    "ERR-EFF-DB-FAIL",
    True,
)
setattr(
    test_effort_callback_db_mutation_failure_err_eff_db_fail,
    "ERR-EFF-DB-FAIL",
    True,
)


@pytest.mark.asyncio
async def test_effort_db_query_failure_err_eff_db_fail_no_args(tmp_db_path, monkeypatch):
    """[ERR-EFF-DB-FAIL] Database query failure on /effort with no args logs error, prevents crash, and displays menu with default."""
    import sqlite3

    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(
        user_id=123, chat_id=777, thread_id=42, text="/effort", args=[]
    )

    with (
        patch("src.db.get_topic", side_effect=sqlite3.OperationalError("disk I/O error")),
        patch.object(config.logger, "error") as mock_log_err,
    ):
        await commands.effort_handler(update, context)

        mock_log_err.assert_called()
        update.message.reply_text.assert_called_once()
        reply_text = update.message.reply_text.call_args[0][0]
        assert "Reasoning Effort" in reply_text
        assert "medium" in reply_text


@pytest.mark.asyncio
async def test_effort_callback_db_mutation_failure_err_eff_db_fail_save_topic(
    tmp_db_path, monkeypatch
):
    """[ERR-EFF-DB-FAIL] Database save_topic failure on callback query logs error, prevents crash, and alerts user."""
    import sqlite3

    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = "effort_set:low"
    query.message = MagicMock(spec=Message)
    query.message.message_thread_id = 99
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock()
    update.callback_query = query
    context = MagicMock()

    with (
        patch("src.db.get_topic", return_value=None),
        patch("src.db.save_topic", side_effect=sqlite3.OperationalError("disk I/O error")),
        patch.object(config.logger, "error") as mock_log_err,
    ):
        await commands.effort_callback_handler(update, context)

        mock_log_err.assert_called()
        query.answer.assert_called_once()
        alert_text = query.answer.call_args[0][0]
        assert any(
            phrase in alert_text.lower()
            for phrase in ["could not be saved", "failed to save", "error"]
        )
        assert query.answer.call_args[1].get("show_alert") is True


@pytest.mark.asyncio
async def test_effort_callback_edit_message_bad_request_not_modified(tmp_db_path, monkeypatch):
    """[ERR-EFF-TG-CALLBACK-FAIL] Catches BadRequest on query.edit_message_text without crashing."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=42,
        topic_name="Test Topic",
        effort="medium",
        db_path=tmp_db_path,
    )

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=777)
    query = MagicMock()
    query.data = "effort_set:medium"
    query.message = MagicMock(spec=Message)
    query.message.message_thread_id = 42
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock(side_effect=BadRequest("Message is not modified"))
    update.callback_query = query
    context = MagicMock()

    with patch.object(config.logger, "warning") as mock_log_warn:
        await commands.effort_callback_handler(update, context)
        mock_log_warn.assert_called()

    topic = await db.get_topic(chat_id=777, thread_id=42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["effort"] == "medium"


setattr(
    test_effort_db_query_failure_err_eff_db_fail_no_args,
    "ERR-EFF-DB-FAIL",
    True,
)
setattr(
    test_effort_callback_db_mutation_failure_err_eff_db_fail_save_topic,
    "ERR-EFF-DB-FAIL",
    True,
)
setattr(
    test_effort_callback_edit_message_bad_request_not_modified,
    "ERR-EFF-TG-CALLBACK-FAIL",
    True,
)


@pytest.mark.asyncio
async def test_quota_command_and_missing_switcher(monkeypatch):
    """[CMD-ALERT-001] & [CMD-ALERT-ERR-001]: Verifies /quota handler with fleet balances and missing switcher."""
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})

    # ── [CMD-ALERT-001] Authorized user sends /quota with 3 accounts in vault ──
    mock_summary = MagicMock()
    mock_summary.active_account = "alpha"
    mock_summary.total_accounts = 3
    mock_summary.accounts = {
        "alpha": {
            "gemini": {"quota": 85, "reset_time": None, "remaining_minutes": None},
            "claude": {"quota": 100, "reset_time": None, "remaining_minutes": None},
        },
        "beta": {
            "gemini": {"quota": 45, "reset_time": None, "remaining_minutes": None},
            "claude": {"quota": 60, "reset_time": None, "remaining_minutes": None},
        },
        "gamma": {
            "gemini": {"quota": 0, "reset_time": 1730003600.0, "remaining_minutes": 30},
            "claude": {"quota": 50, "reset_time": None, "remaining_minutes": None},
        },
    }

    mock_switcher_api = MagicMock()
    mock_switcher_api.get_fleet_quota_summary = MagicMock(return_value=mock_summary)

    update, context = make_mock_update(user_id=123, text="/quota")

    with patch.dict("sys.modules", {"agy_switcher.api": mock_switcher_api}):
        await commands.quota_handler(update, context)

    mock_switcher_api.get_fleet_quota_summary.assert_called_once_with(model="all")
    update.message.reply_text.assert_called_once()
    reply_text = update.message.reply_text.call_args[0][0]

    # Verify active account and model quotas
    assert "alpha" in reply_text
    assert "Gemini" in reply_text
    assert "85%" in reply_text
    assert "Claude" in reply_text
    assert "100%" in reply_text

    # Verify standby accounts and percentages
    assert "beta" in reply_text
    assert "45%" in reply_text
    assert "60%" in reply_text
    assert "gamma" in reply_text
    assert "50%" in reply_text

    # Verify reset countdown for gamma in cooldown
    assert "0%" in reply_text
    assert "30m" in reply_text or "cooldown" in reply_text.lower() or "reset" in reply_text.lower()

    # ── [CMD-ALERT-ERR-001] Missing agy-switcher catches ImportError ──
    update_err, context_err = make_mock_update(user_id=123, text="/quota")

    with patch.dict("sys.modules", {"agy_switcher": None, "agy_switcher.api": None}):
        if hasattr(commands, "switcher_api"):
            monkeypatch.setattr(commands, "switcher_api", None)
        await commands.quota_handler(update_err, context_err)

    update_err.message.reply_text.assert_called_once()
    err_reply = update_err.message.reply_text.call_args[0][0]
    assert (
        err_reply
        == "ℹ️ Perintah /quota memerlukan plugin 'agy-switcher'. Ekstensi ini saat ini belum terpasang."
    )

    # ── Unauthorized user is silently ignored ──
    update_unauth, context_unauth = make_mock_update(user_id=999, text="/quota")
    with patch.dict("sys.modules", {"agy_switcher.api": mock_switcher_api}):
        await commands.quota_handler(update_unauth, context_unauth)
    update_unauth.message.reply_text.assert_not_called()

    # ── Edge Case: get_fleet_quota_summary raises Exception ──
    mock_switcher_err = MagicMock()
    mock_switcher_err.get_fleet_quota_summary = MagicMock(
        side_effect=RuntimeError("Engine lock error")
    )
    update_fail, context_fail = make_mock_update(user_id=123, text="/quota")
    with patch.dict("sys.modules", {"agy_switcher.api": mock_switcher_err}):
        await commands.quota_handler(update_fail, context_fail)
    update_fail.message.reply_text.assert_called_once()
    assert (
        "⚠️ Gagal mengambil ringkasan kuota armada."
        in update_fail.message.reply_text.call_args[0][0]
    )

    # ── Edge Case: Empty accounts in vault ──
    mock_switcher_empty = MagicMock()
    mock_switcher_empty.get_fleet_quota_summary = MagicMock(return_value=None)
    update_empty, context_empty = make_mock_update(user_id=123, text="/quota")
    with patch.dict("sys.modules", {"agy_switcher.api": mock_switcher_empty}):
        await commands.quota_handler(update_empty, context_empty)
    update_empty.message.reply_text.assert_called_once()
    assert "Tidak ada akun" in update_empty.message.reply_text.call_args[0][0]

    # ── Real FleetQuotaSummary dataclass verification ──
    try:
        from agy_switcher.models import FleetQuotaSummary
    except ImportError:
        sys.path.insert(0, "/srv/agy-workspaces/booster/agy-switcher/scripts")
        from agy_switcher.models import FleetQuotaSummary

    dataclass_summary = FleetQuotaSummary(
        total_accounts=3,
        active_account="alpha",
        accounts={
            "alpha": {
                "gemini": {"quota": 90, "reset_time": None, "remaining_minutes": None},
                "claude": {"quota": 95, "reset_time": None, "remaining_minutes": None},
            },
            "beta": {
                "gemini": {"quota": 50, "reset_time": None, "remaining_minutes": None},
                "claude": {"quota": 70, "reset_time": None, "remaining_minutes": None},
            },
            "gamma": {
                "gemini": {"quota": 0, "reset_time": 1730003600.0, "remaining_minutes": 45},
                "claude": {"quota": 10, "reset_time": None, "remaining_minutes": None},
            },
        },
        model="all",
        timestamp=1730000000.0,
    )
    mock_real_api = MagicMock()
    mock_real_api.get_fleet_quota_summary = MagicMock(return_value=dataclass_summary)
    update_dc, context_dc = make_mock_update(user_id=123, text="/quota")
    with patch.dict("sys.modules", {"agy_switcher.api": mock_real_api}):
        await commands.quota_handler(update_dc, context_dc)
    update_dc.message.reply_text.assert_called_once()
    dc_reply = update_dc.message.reply_text.call_args[0][0]
    assert "alpha" in dc_reply
    assert "90%" in dc_reply
    assert "beta" in dc_reply
    assert "50%" in dc_reply
    assert "gamma" in dc_reply
    assert "0%" in dc_reply
    assert "45m" in dc_reply or "cooldown" in dc_reply.lower() or "reset" in dc_reply.lower()


@pytest.mark.asyncio
async def test_switch_command_and_missing_switcher(monkeypatch):
    """[CMD-ALERT-002] & [CMD-ALERT-ERR-002]: Verifies /switch command displays inline keyboard with account buttons or missing notice."""
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})

    # ── [CMD-ALERT-002] Authorized user sends /switch with accounts in vault ──
    mock_summary = MagicMock()
    mock_summary.active_account = "work"
    mock_summary.accounts = {
        "work": {"gemini": {"quota": 90}},
        "personal": {"gemini": {"quota": 80}},
        "backup": {"gemini": {"quota": 70}},
    }

    mock_switcher_api = MagicMock()
    mock_switcher_api.get_fleet_quota_summary = MagicMock(return_value=mock_summary)
    del mock_switcher_api.list_accounts  # ensure fallback to get_fleet_quota_summary is tested

    update, context = make_mock_update(user_id=123, text="/switch")

    with patch.dict("sys.modules", {"agy_switcher.api": mock_switcher_api}):
        await commands.switch_handler(update, context)

    mock_switcher_api.get_fleet_quota_summary.assert_called_once_with(model="all")
    update.message.reply_text.assert_called_once()
    reply_args, reply_kwargs = update.message.reply_text.call_args
    assert "Pilih Akun" in reply_args[0] or "pilih" in reply_args[0].lower()

    reply_markup = reply_kwargs.get("reply_markup")
    assert isinstance(reply_markup, InlineKeyboardMarkup)

    # Flatten keyboard buttons
    buttons = [b for row in reply_markup.inline_keyboard for b in row]
    button_texts = [b.text for b in buttons]
    callback_datas = [b.callback_data for b in buttons]

    assert button_texts == ["✅ work (Active)", "🔄 personal", "🔄 backup"]
    assert callback_datas == [
        "switch_account:work",
        "switch_account:personal",
        "switch_account:backup",
    ]

    # ── [CMD-ALERT-002] Alternative: list_accounts provided on switcher_api ──
    mock_list_api = MagicMock()
    mock_list_api.list_accounts = MagicMock(
        return_value={
            "active": "work",
            "accounts": [
                {"name": "work", "is_active": True},
                {"name": "personal", "is_active": False},
                {"name": "backup", "is_active": False},
            ],
        }
    )
    update_list, context_list = make_mock_update(user_id=123, text="/switch")
    with patch.dict("sys.modules", {"agy_switcher.api": mock_list_api}):
        await commands.switch_handler(update_list, context_list)

    mock_list_api.list_accounts.assert_called_once()
    update_list.message.reply_text.assert_called_once()
    markup_list = update_list.message.reply_text.call_args[1].get("reply_markup")
    assert isinstance(markup_list, InlineKeyboardMarkup)
    assert [b.text for row in markup_list.inline_keyboard for b in row] == [
        "✅ work (Active)",
        "🔄 personal",
        "🔄 backup",
    ]

    # ── Edge Case: get_accounts() API support and empty list ──
    mock_get_acc_api = MagicMock()
    mock_get_acc_api.get_accounts = MagicMock(return_value=[])
    update_get_empty, context_get_empty = make_mock_update(user_id=123, text="/switch")
    with patch.dict("sys.modules", {"agy_switcher.api": mock_get_acc_api}):
        await commands.switch_handler(update_get_empty, context_get_empty)
    update_get_empty.message.reply_text.assert_called_once()
    assert "Tidak ada akun" in update_get_empty.message.reply_text.call_args[0][0]

    # ── Edge Case: get_accounts() with objects & active account ──
    mock_acc_1 = MagicMock()
    mock_acc_1.name = "work"
    mock_acc_1.is_active = True
    mock_acc_2 = MagicMock()
    mock_acc_2.name = "personal"
    mock_acc_2.is_active = False

    mock_get_acc_api.get_accounts = MagicMock(return_value=[mock_acc_1, mock_acc_2])
    update_get_acc, context_get_acc = make_mock_update(user_id=123, text="/switch")
    with patch.dict("sys.modules", {"agy_switcher.api": mock_get_acc_api}):
        await commands.switch_handler(update_get_acc, context_get_acc)
    update_get_acc.message.reply_text.assert_called_once()
    markup_get = update_get_acc.message.reply_text.call_args[1].get("reply_markup")
    assert isinstance(markup_get, InlineKeyboardMarkup)
    assert [b.text for row in markup_get.inline_keyboard for b in row] == [
        "✅ work (Active)",
        "🔄 personal",
    ]

    # ── Edge Case: No active account (all standby) ──
    mock_no_active_api = MagicMock()
    mock_no_active_api.list_accounts = MagicMock(
        return_value={
            "active": None,
            "accounts": [
                {"name": "acc1", "is_active": False},
                {"name": "acc2", "is_active": False},
            ],
        }
    )
    mock_no_active_api.get_active_account = MagicMock(return_value=None)
    update_no_act, context_no_act = make_mock_update(user_id=123, text="/switch")
    with patch.dict("sys.modules", {"agy_switcher.api": mock_no_active_api}):
        await commands.switch_handler(update_no_act, context_no_act)
    update_no_act.message.reply_text.assert_called_once()
    markup_no_act = update_no_act.message.reply_text.call_args[1].get("reply_markup")
    assert [b.text for row in markup_no_act.inline_keyboard for b in row] == [
        "🔄 acc1",
        "🔄 acc2",
    ]

    # ── Edge Case: switcher_api raises unexpected exception ──
    mock_exploding_api = MagicMock()
    mock_exploding_api.get_accounts = MagicMock(
        side_effect=RuntimeError("Vault filesystem corrupted")
    )
    mock_exploding_api.list_accounts = MagicMock(
        side_effect=RuntimeError("Vault filesystem corrupted")
    )
    mock_exploding_api.get_fleet_quota_summary = MagicMock(
        side_effect=RuntimeError("Vault filesystem corrupted")
    )
    mock_exploding_api.get_active_account = MagicMock(
        side_effect=RuntimeError("Vault filesystem corrupted")
    )
    update_exc, context_exc = make_mock_update(user_id=123, text="/switch")
    with patch.dict("sys.modules", {"agy_switcher.api": mock_exploding_api}):
        await commands.switch_handler(update_exc, context_exc)
    update_exc.message.reply_text.assert_called_once()
    assert "Gagal mengambil daftar akun" in update_exc.message.reply_text.call_args[0][0]

    # ── Edge Case: Long account alias bounded to 64 bytes in callback_data ──
    long_alias = "a" * 60  # 60 chars + 15 chars prefix = 75 chars > 64 bytes
    mock_long_api = MagicMock()
    mock_long_api.list_accounts = MagicMock(
        return_value={
            "active": long_alias,
            "accounts": [{"name": long_alias, "is_active": True}],
        }
    )
    update_long, context_long = make_mock_update(user_id=123, text="/switch")
    with patch.dict("sys.modules", {"agy_switcher.api": mock_long_api}):
        await commands.switch_handler(update_long, context_long)
    update_long.message.reply_text.assert_called_once()
    markup_long = update_long.message.reply_text.call_args[1].get("reply_markup")
    long_button = markup_long.inline_keyboard[0][0]
    assert len(long_button.callback_data.encode("utf-8")) <= 64
    assert long_button.callback_data.startswith("switch_account:")

    # ── [CMD-ALERT-ERR-002] Missing agy-switcher catches absence of switcher_api ──
    update_err, context_err = make_mock_update(user_id=123, text="/switch")

    with patch.dict("sys.modules", {"agy_switcher": None, "agy_switcher.api": None}):
        if hasattr(commands, "switcher_api"):
            monkeypatch.setattr(commands, "switcher_api", None)
        await commands.switch_handler(update_err, context_err)

    update_err.message.reply_text.assert_called_once()
    err_reply = update_err.message.reply_text.call_args[0][0]
    assert "agy-switcher" in err_reply.lower()
    assert "multi-account" in err_reply.lower() or "perintah /switch" in err_reply.lower()

    # ── Unauthorized user is silently ignored ──
    update_unauth, context_unauth = make_mock_update(user_id=999, text="/switch")
    with patch.dict("sys.modules", {"agy_switcher.api": mock_switcher_api}):
        await commands.switch_handler(update_unauth, context_unauth)
    update_unauth.message.reply_text.assert_not_called()

    # ── Edge Case: Empty accounts in vault ──
    mock_empty_api = MagicMock()
    mock_empty_api.list_accounts = MagicMock(return_value={"active": None, "accounts": []})
    update_empty, context_empty = make_mock_update(user_id=123, text="/switch")
    with patch.dict("sys.modules", {"agy_switcher.api": mock_empty_api}):
        await commands.switch_handler(update_empty, context_empty)
    update_empty.message.reply_text.assert_called_once()
    assert "Tidak ada akun" in update_empty.message.reply_text.call_args[0][0]

    # ── Real FleetQuotaSummary integration verification ──
    try:
        from agy_switcher.models import FleetQuotaSummary
    except ImportError:
        sys.path.insert(0, "/srv/agy-workspaces/booster/agy-switcher/scripts")
        from agy_switcher.models import FleetQuotaSummary

    dataclass_summary = FleetQuotaSummary(
        total_accounts=3,
        active_account="work",
        accounts={
            "work": {"gemini": {"quota": 90}},
            "personal": {"gemini": {"quota": 70}},
            "backup": {"gemini": {"quota": 50}},
        },
        model="all",
        timestamp=1730000000.0,
    )
    mock_real_api = MagicMock()
    mock_real_api.get_fleet_quota_summary = MagicMock(return_value=dataclass_summary)
    del mock_real_api.list_accounts
    update_dc, context_dc = make_mock_update(user_id=123, text="/switch")
    with patch.dict("sys.modules", {"agy_switcher.api": mock_real_api}):
        await commands.switch_handler(update_dc, context_dc)
    update_dc.message.reply_text.assert_called_once()
    dc_markup = update_dc.message.reply_text.call_args[1].get("reply_markup")
    assert isinstance(dc_markup, InlineKeyboardMarkup)
    assert [b.text for row in dc_markup.inline_keyboard for b in row] == [
        "✅ work (Active)",
        "🔄 personal",
        "🔄 backup",
    ]


@pytest.mark.asyncio
async def test_switch_callback_and_missing_account(monkeypatch):
    """[CMD-ALERT-003] & [CMD-ALERT-ERR-003]: Tests switch_callback_handler execution and missing account error handling."""
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})

    def _make_callback_update(user_id=123, callback_data="switch_account:personal"):
        update = MagicMock(spec=Update)
        update.effective_user = MagicMock(spec=User, id=user_id)
        update.effective_chat = MagicMock(spec=Chat, id=777)
        query = MagicMock()
        query.data = callback_data
        query.message = MagicMock(spec=Message)
        query.message.message_thread_id = 10
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        update.callback_query = query
        context = MagicMock()
        return update, context

    # ── [CMD-ALERT-003] Authorized user switches to personal account ──
    mock_switcher_api = MagicMock()
    mock_switcher_api.switch_account = MagicMock(return_value=True)

    update_ok, context_ok = _make_callback_update(
        user_id=123, callback_data="switch_account:personal"
    )
    with patch.dict("sys.modules", {"agy_switcher.api": mock_switcher_api}):
        await commands.switch_callback_handler(update_ok, context_ok)

    mock_switcher_api.switch_account.assert_called_once_with(name="personal", reload_server=False)
    update_ok.callback_query.edit_message_text.assert_called_once()
    assert (
        "✅ Berhasil beralih ke akun: personal (Disk-Only Swap)"
        in update_ok.callback_query.edit_message_text.call_args[0][0]
    )
    update_ok.callback_query.answer.assert_called_once()

    # ── [CMD-ALERT-ERR-003] Account deleted from vault: switch_account raises AccountNotFoundError ──
    try:
        from agy_switcher.exceptions import AccountNotFoundError
    except ImportError:
        sys.path.insert(0, "/srv/agy-workspaces/booster/agy-switcher/scripts")
        from agy_switcher.exceptions import AccountNotFoundError

    mock_missing_api = MagicMock()
    mock_missing_api.switch_account = MagicMock(
        side_effect=AccountNotFoundError("Account 'deleted-acc' not found in vault")
    )

    update_err_exc, context_err_exc = _make_callback_update(
        user_id=123, callback_data="switch_account:deleted-acc"
    )
    with patch.dict("sys.modules", {"agy_switcher.api": mock_missing_api}):
        await commands.switch_callback_handler(update_err_exc, context_err_exc)

    mock_missing_api.switch_account.assert_called_once_with(name="deleted-acc", reload_server=False)
    update_err_exc.callback_query.edit_message_text.assert_called_once()
    assert (
        "⚠️ Akun 'deleted-acc' tidak ditemukan di vault."
        in update_err_exc.callback_query.edit_message_text.call_args[0][0]
    )
    update_err_exc.callback_query.answer.assert_called_once()

    # ── [CMD-ALERT-ERR-003] Account deleted from vault: switch_account returns False ──
    mock_false_api = MagicMock()
    mock_false_api.switch_account = MagicMock(return_value=False)

    update_err_false, context_err_false = _make_callback_update(
        user_id=123, callback_data="switch_account:deleted-acc"
    )
    with patch.dict("sys.modules", {"agy_switcher.api": mock_false_api}):
        await commands.switch_callback_handler(update_err_false, context_err_false)

    mock_false_api.switch_account.assert_called_once_with(name="deleted-acc", reload_server=False)
    update_err_false.callback_query.edit_message_text.assert_called_once()
    assert (
        "⚠️ Akun 'deleted-acc' tidak ditemukan di vault."
        in update_err_false.callback_query.edit_message_text.call_args[0][0]
    )
    update_err_false.callback_query.answer.assert_called_once()

    # ── Unauthorized user is rejected without switching ──
    mock_unauth_api = MagicMock()
    mock_unauth_api.switch_account = MagicMock(return_value=True)

    update_unauth, context_unauth = _make_callback_update(
        user_id=999, callback_data="switch_account:personal"
    )
    with patch.dict("sys.modules", {"agy_switcher.api": mock_unauth_api}):
        await commands.switch_callback_handler(update_unauth, context_unauth)

    mock_unauth_api.switch_account.assert_not_called()
    update_unauth.callback_query.edit_message_text.assert_not_called()

    # ── Missing agy-switcher library error handling ──
    update_no_plugin, context_no_plugin = _make_callback_update(
        user_id=123, callback_data="switch_account:personal"
    )
    with patch.dict("sys.modules", {"agy_switcher": None, "agy_switcher.api": None}):
        if hasattr(commands, "switcher_api"):
            monkeypatch.setattr(commands, "switcher_api", None)
        await commands.switch_callback_handler(update_no_plugin, context_no_plugin)

    update_no_plugin.callback_query.edit_message_text.assert_called_once()
    assert (
        "agy-switcher" in update_no_plugin.callback_query.edit_message_text.call_args[0][0].lower()
    )

    # ── Real agy_switcher.api integration: missing account raises real AccountNotFoundError ──
    try:
        import agy_switcher.api as real_api
    except ImportError:
        sys.path.insert(0, "/srv/agy-workspaces/booster/agy-switcher/scripts")
        import agy_switcher.api as real_api

    update_real, context_real = _make_callback_update(
        user_id=123, callback_data="switch_account:nonexistent-vault-acc-xyz"
    )
    with patch.dict("sys.modules", {"agy_switcher.api": real_api}):
        await commands.switch_callback_handler(update_real, context_real)

    update_real.callback_query.edit_message_text.assert_called_once()
    assert (
        "⚠️ Akun 'nonexistent-vault-acc-xyz' tidak ditemukan di vault."
        in update_real.callback_query.edit_message_text.call_args[0][0]
    )
    update_real.callback_query.answer.assert_called_once()


@pytest.mark.asyncio
async def test_switch_auth_gate_and_duplicate_callback(monkeypatch):
    """[CMD-ALERT-EDGE-003] & [CMD-ALERT-EDGE-004]: Authorization gate and duplicate callback idempotency."""
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})

    def _make_callback_update(user_id=123, callback_data="switch_account:personal"):
        update = MagicMock(spec=Update)
        update.effective_user = MagicMock(spec=User, id=user_id)
        update.effective_chat = MagicMock(spec=Chat, id=777)
        query = MagicMock()
        query.data = callback_data
        query.message = MagicMock(spec=Message)
        query.message.message_thread_id = 10
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        update.callback_query = query
        context = MagicMock()
        return update, context

    # ─────────────────────────────────────────────────────────────────────────
    # [CMD-ALERT-EDGE-003]: Unauthorized user blocked by check_auth for /quota, /switch, and switch callback
    # ─────────────────────────────────────────────────────────────────────────
    mock_switcher_api = MagicMock()
    mock_switcher_api.get_fleet_quota_summary = MagicMock()
    mock_switcher_api.get_accounts = MagicMock()
    mock_switcher_api.list_accounts = MagicMock()
    mock_switcher_api.switch_account = MagicMock(return_value=True)

    # 1. Unauthenticated / unauthorized user sending /quota
    update_quota_unauth, context_quota_unauth = make_mock_update(user_id=999, text="/quota")
    with patch.dict("sys.modules", {"agy_switcher.api": mock_switcher_api}):
        await commands.quota_handler(update_quota_unauth, context_quota_unauth)
        if hasattr(commands, "quota_command_handler"):
            await commands.quota_command_handler(update_quota_unauth, context_quota_unauth)

    update_quota_unauth.message.reply_text.assert_not_called()
    mock_switcher_api.get_fleet_quota_summary.assert_not_called()

    # 2. Unauthenticated / unauthorized user sending /switch
    update_switch_unauth, context_switch_unauth = make_mock_update(user_id=999, text="/switch")
    with patch.dict("sys.modules", {"agy_switcher.api": mock_switcher_api}):
        await commands.switch_handler(update_switch_unauth, context_switch_unauth)
        if hasattr(commands, "switch_command_handler"):
            await commands.switch_command_handler(update_switch_unauth, context_switch_unauth)

    update_switch_unauth.message.reply_text.assert_not_called()
    mock_switcher_api.get_accounts.assert_not_called()
    mock_switcher_api.list_accounts.assert_not_called()

    # 3. Unauthenticated / unauthorized user triggering switch callback
    update_cb_unauth, context_cb_unauth = _make_callback_update(
        user_id=999, callback_data="switch_account:personal"
    )
    with patch.dict("sys.modules", {"agy_switcher.api": mock_switcher_api}):
        await commands.switch_callback_handler(update_cb_unauth, context_cb_unauth)

    mock_switcher_api.switch_account.assert_not_called()
    update_cb_unauth.callback_query.edit_message_text.assert_not_called()
    update_cb_unauth.callback_query.answer.assert_called_once()

    # ─────────────────────────────────────────────────────────────────────────
    # [CMD-ALERT-EDGE-004]: Active account is "work", user rapidly taps "personal" twice within 100ms
    # ─────────────────────────────────────────────────────────────────────────
    current_active_acc = "work"
    switch_call_count = 0

    mock_idempotent_api = MagicMock()

    def _mock_get_active_account():
        m = MagicMock()
        m.name = current_active_acc
        return m

    def _mock_switch_account(name, reload_server=False):
        nonlocal current_active_acc, switch_call_count
        switch_call_count += 1
        current_active_acc = name
        return True

    mock_idempotent_api.get_active_account = MagicMock(side_effect=_mock_get_active_account)
    mock_idempotent_api.switch_account = MagicMock(side_effect=_mock_switch_account)

    update1, context1 = _make_callback_update(user_id=123, callback_data="switch_account:personal")
    update2, context2 = _make_callback_update(user_id=123, callback_data="switch_account:personal")

    with patch.dict("sys.modules", {"agy_switcher.api": mock_idempotent_api}):
        # First callback switches account and answers query
        await commands.switch_callback_handler(update1, context1)
        # Second callback arrives rapidly (within 100ms)
        await commands.switch_callback_handler(update2, context2)

    # First callback switched account and edited message
    update1.callback_query.edit_message_text.assert_called_once()
    assert (
        "✅ Berhasil beralih ke akun: personal"
        in update1.callback_query.edit_message_text.call_args[0][0]
    )
    update1.callback_query.answer.assert_called_once()

    # Second callback detected "personal" already active
    # Assert switch_account called exactly once (no duplicate disk writes)
    assert switch_call_count == 1
    mock_idempotent_api.switch_account.assert_called_once_with(name="personal", reload_server=False)

    # Second callback acknowledged with "Akun sudah aktif"
    update2.callback_query.answer.assert_called_once_with("Akun sudah aktif")

    # ── Concurrent rapid duplicate callback execution (within 100ms) ──
    current_active_concurrent = "work"
    concurrent_switch_count = 0

    mock_concurrent_api = MagicMock()

    def _mock_concurrent_get():
        m = MagicMock()
        m.name = current_active_concurrent
        return m

    def _mock_concurrent_switch(name, reload_server=False):
        nonlocal current_active_concurrent, concurrent_switch_count
        concurrent_switch_count += 1
        current_active_concurrent = name
        return True

    mock_concurrent_api.get_active_account = MagicMock(side_effect=_mock_concurrent_get)
    mock_concurrent_api.switch_account = MagicMock(side_effect=_mock_concurrent_switch)

    update_c1, context_c1 = _make_callback_update(
        user_id=123, callback_data="switch_account:personal"
    )
    update_c2, context_c2 = _make_callback_update(
        user_id=123, callback_data="switch_account:personal"
    )

    with patch.dict("sys.modules", {"agy_switcher.api": mock_concurrent_api}):
        await asyncio.gather(
            commands.switch_callback_handler(update_c1, context_c1),
            commands.switch_callback_handler(update_c2, context_c2),
        )

    assert concurrent_switch_count == 1
    # One answered normally, the other acknowledged with "Akun sudah aktif"
    all_answers = [
        str(update_c1.callback_query.answer.call_args),
        str(update_c2.callback_query.answer.call_args),
    ]
    assert any("Akun sudah aktif" in a for a in all_answers)

    # ── When account is already active before any tap ──
    mock_already_active_api = MagicMock()
    mock_active_info = MagicMock()
    mock_active_info.name = "personal"
    mock_already_active_api.get_active_account.return_value = mock_active_info
    mock_already_active_api.switch_account = MagicMock(return_value=True)

    update_already, context_already = _make_callback_update(
        user_id=123, callback_data="switch_account:personal"
    )
    with patch.dict("sys.modules", {"agy_switcher.api": mock_already_active_api}):
        await commands.switch_callback_handler(update_already, context_already)

    mock_already_active_api.switch_account.assert_not_called()
    update_already.callback_query.answer.assert_called_once_with("Akun sudah aktif")

    # ─────────────────────────────────────────────────────────────────────────
    # [ADVERSARIAL STRESS-TEST]: Event-loop lock reusability & mutual exclusion
    # ─────────────────────────────────────────────────────────────────────────
    lock1 = commands._get_switch_lock()
    lock2 = commands._get_switch_lock()
    assert lock1 is lock2, "Switch lock must be a single shared instance within the running loop"

    # Verify concurrency serialization with asynchronous delay
    concurrent_switches_delayed = 0
    mock_async_api = MagicMock()
    async_active = "work"

    def _async_get_active():
        m = MagicMock()
        m.name = async_active
        return m

    def _async_switch(name, reload_server=False):
        nonlocal async_active, concurrent_switches_delayed
        concurrent_switches_delayed += 1
        async_active = name
        return True

    mock_async_api.get_active_account = MagicMock(side_effect=_async_get_active)
    mock_async_api.switch_account = MagicMock(side_effect=_async_switch)

    update_d1, context_d1 = _make_callback_update(
        user_id=123, callback_data="switch_account:personal"
    )
    update_d2, context_d2 = _make_callback_update(
        user_id=123, callback_data="switch_account:personal"
    )

    # Inject slight network delay in edit_message_text to test mutual exclusion across yield
    async def _delayed_edit(*args, **kwargs):
        await asyncio.sleep(0.01)

    update_d1.callback_query.edit_message_text = AsyncMock(side_effect=_delayed_edit)
    update_d2.callback_query.edit_message_text = AsyncMock(side_effect=_delayed_edit)

    with patch.dict("sys.modules", {"agy_switcher.api": mock_async_api}):
        await asyncio.gather(
            commands.switch_callback_handler(update_d1, context_d1),
            commands.switch_callback_handler(update_d2, context_d2),
        )

    assert concurrent_switches_delayed == 1, (
        "Concurrent switch calls must be serialized without duplicate disk writes"
    )

    # ─────────────────────────────────────────────────────────────────────────
    # [ADVERSARIAL STRESS-TEST]: None & malformed update safety
    # ─────────────────────────────────────────────────────────────────────────
    from src.auth import check_auth

    assert check_auth(None) is False
    assert check_auth(MagicMock(effective_user=None)) is False

    # Handlers must safely return on None without unhandled AttributeError
    await commands.quota_handler(None, MagicMock())
    await commands.switch_handler(None, MagicMock())
    await commands.switch_callback_handler(None, MagicMock())

    # ─────────────────────────────────────────────────────────────────────────
    # [ADVERSARIAL STRESS-TEST]: Empty callback data and Telegram edit error resilience
    # ─────────────────────────────────────────────────────────────────────────
    # Empty callback data
    update_empty, context_empty = _make_callback_update(
        user_id=123, callback_data="switch_account:"
    )
    await commands.switch_callback_handler(update_empty, context_empty)
    update_empty.callback_query.answer.assert_called_once()

    # Telegram BadRequest resilience on edit_message_text
    update_err, context_err = _make_callback_update(
        user_id=123, callback_data="switch_account:personal"
    )
    update_err.callback_query.edit_message_text = AsyncMock(
        side_effect=BadRequest("Message is not modified")
    )
    mock_err_api = MagicMock()
    mock_err_api.get_active_account.return_value = MagicMock(name="work")
    mock_err_api.switch_account.return_value = True

    with patch.dict("sys.modules", {"agy_switcher.api": mock_err_api}):
        await commands.switch_callback_handler(update_err, context_err)
    update_err.callback_query.answer.assert_called_once()


@pytest.mark.asyncio
async def test_status_handler_threaded_root_cmd_01(tmp_db_path, tmp_path, monkeypatch):
    """[CMD-01] Administrative command (/status) executed in Threaded Root executes and replies to user."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(config, "GATEWAY_DIR", tmp_path / ".gateway")
    await db.init_db(tmp_db_path)

    import src.bot
    from src.handlers import messages

    app = src.bot.build_application("123456:dummytoken")
    mock_bot_user = User(
        id=999, first_name="AntigravityBot", is_bot=True, username="AntigravityBot"
    )
    app.bot._bot_user = mock_bot_user
    monkeypatch.setattr(type(app.bot), "has_topics_enabled", True, raising=False)

    chat = Chat(id=777, type="supergroup", is_forum=True)
    user = User(id=123, first_name="Admin", is_bot=False)
    msg = Message(
        message_id=501,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=user,
        text="/status",
        message_thread_id=None,
    )
    msg.set_bot(app.bot)
    update = Update(update_id=501, message=msg)

    # 1. Verify handler matching in application: CommandHandler matches, not dropped by message_router
    matched_handlers = [h for h in app.handlers[0] if h.check_update(update)]
    assert len(matched_handlers) >= 1
    assert matched_handlers[0].callback == commands.status_handler

    # 2. Verify status_handler execution delivers system status, active session info, and project details
    with patch.object(Message, "reply_text", new_callable=AsyncMock) as mock_reply:
        await commands.status_handler(update, MagicMock())
        mock_reply.assert_called_once()
        reply_text = mock_reply.call_args[0][0]
        assert "Assistant & Gateway Status Report" in reply_text
        assert "Target Project:" in reply_text
        assert tmp_path.name in reply_text
        assert "General Thread" in reply_text
        assert "CPU Usage:" in reply_text
        assert "Memory:" in reply_text

    # 3. Verify topic ingestion barrier drops fallback non-command updates in Threaded Root
    with patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        fallback_msg = Message(
            message_id=502,
            date=datetime.now(timezone.utc),
            chat=chat,
            from_user=user,
            text="regular message in root",
            message_thread_id=None,
        )
        fallback_update = Update(update_id=502, message=fallback_msg)
        context = MagicMock()
        context.bot.has_topics_enabled = True
        await messages.message_router(fallback_update, context)
        mock_dispatch.assert_not_called()


@pytest.mark.asyncio
async def test_status_handler_bot_mention_and_whitespace_edge_cmd_01(
    tmp_db_path, tmp_path, monkeypatch
):
    """[EDGE-CMD-01] Command with bot mention suffix and whitespace in Threaded Root executed cleanly without dropping."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(config, "GATEWAY_DIR", tmp_path / ".gateway")
    await db.init_db(tmp_db_path)

    import src.bot

    app = src.bot.build_application("123456:dummytoken")
    mock_bot_user = User(
        id=999, first_name="AntigravityBot", is_bot=True, username="AntigravityBot"
    )
    app.bot._bot_user = mock_bot_user
    monkeypatch.setattr(type(app.bot), "has_topics_enabled", True, raising=False)

    chat = Chat(id=777, type="supergroup", is_forum=True)
    user = User(id=123, first_name="Admin", is_bot=False)
    msg = Message(
        message_id=503,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=user,
        text="  /status@AntigravityBot  ",
        message_thread_id=None,
    )
    msg.set_bot(app.bot)
    update = Update(update_id=503, message=msg)

    # 1. Verify CommandHandler recognizes padded command with bot mention
    matched_handlers = [h for h in app.handlers[0] if h.check_update(update)]
    assert len(matched_handlers) >= 1
    assert matched_handlers[0].callback == commands.status_handler

    # 2. Verify status_handler executes cleanly and safe_reply delivers in Threaded Root
    with patch.object(Message, "reply_text", new_callable=AsyncMock) as mock_reply:
        await commands.status_handler(update, MagicMock())
        mock_reply.assert_called_once()
        reply_text = mock_reply.call_args[0][0]
        assert "Assistant & Gateway Status Report" in reply_text
        assert "General Thread" in reply_text
        assert "Active Target Project:" in reply_text


@pytest.mark.asyncio
async def test_commands_other_bot_mention_ignored_cmd_01(tmp_db_path, tmp_path, monkeypatch):
    """[CMD-01 / EDGE-CMD-01] Commands directed at another bot (@OtherBot) MUST NOT be matched by CommandHandler."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "PROJECT_DIR", tmp_path)
    await db.init_db(tmp_db_path)

    import src.bot

    app = src.bot.build_application("123456:dummytoken")
    mock_bot_user = User(
        id=999, first_name="AntigravityBot", is_bot=True, username="AntigravityBot"
    )
    app.bot._bot_user = mock_bot_user
    monkeypatch.setattr(type(app.bot), "has_topics_enabled", True, raising=False)

    chat = Chat(id=777, type="supergroup", is_forum=True)
    user = User(id=123, first_name="Admin", is_bot=False)

    # Test 1: Update where bot is attached to update via set_bot
    msg_other = Message(
        message_id=601,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=user,
        text="  /status@OtherBot  ",
        message_thread_id=None,
    )
    update_other = Update(update_id=601, message=msg_other)
    update_other.set_bot(app.bot)

    # Status handler MUST NOT match
    status_handlers = [
        h for h in app.handlers[0] if getattr(h, "callback", None) == commands.status_handler
    ]
    assert len(status_handlers) == 1
    assert status_handlers[0].check_update(update_other) is None

    # Test 2: Case insensitive bot username matching
    msg_match_case = Message(
        message_id=602,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=user,
        text="/STATUS@antigravitybot",
        message_thread_id=None,
    )
    update_match_case = Update(update_id=602, message=msg_match_case)
    update_match_case.set_bot(app.bot)
    assert status_handlers[0].check_update(update_match_case) is not None

    # Test 3: Malformed bot mentions (multiple @ or empty mention)
    for bad_text in ("/status@", "/status@AntigravityBot@Extra", "/status@@"):
        bad_msg = Message(
            message_id=603,
            date=datetime.now(timezone.utc),
            chat=chat,
            from_user=user,
            text=bad_text,
            message_thread_id=None,
        )
        bad_update = Update(update_id=603, message=bad_msg)
        bad_update.set_bot(app.bot)
        assert status_handlers[0].check_update(bad_update) is None


@pytest.mark.asyncio
async def test_administrative_commands_in_threaded_root_cmd_01(tmp_db_path, tmp_path, monkeypatch):
    """[CMD-01] Ensure /help, /start, /quota, and /switch with whitespace and bot mentions match CommandHandler."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "PROJECT_DIR", tmp_path)
    await db.init_db(tmp_db_path)

    import src.bot

    app = src.bot.build_application("123456:dummytoken")
    mock_bot_user = User(
        id=999, first_name="AntigravityBot", is_bot=True, username="AntigravityBot"
    )
    app.bot._bot_user = mock_bot_user

    chat = Chat(id=777, type="supergroup", is_forum=True)
    user = User(id=123, first_name="Admin", is_bot=False)

    commands_to_test = [
        ("  /start@AntigravityBot  ", commands.start_handler),
        ("  /help@AntigravityBot  ", commands.help_handler),
        ("  /quota@AntigravityBot  ", commands.quota_handler),
        ("  /switch@AntigravityBot  ", commands.switch_handler),
    ]

    for text_cmd, expected_callback in commands_to_test:
        msg = Message(
            message_id=701,
            date=datetime.now(timezone.utc),
            chat=chat,
            from_user=user,
            text=text_cmd,
            message_thread_id=None,
        )
        update = Update(update_id=701, message=msg)
        update.set_bot(app.bot)

        matched = [h for h in app.handlers[0] if h.check_update(update)]
        assert len(matched) >= 1, f"Expected command {text_cmd} to match a handler"
        assert matched[0].callback == expected_callback, (
            f"Expected {expected_callback} for {text_cmd}"
        )


@pytest.mark.asyncio
async def test_command_arguments_preservation_cmd_01(tmp_db_path, tmp_path, monkeypatch):
    """[CMD-01] Ensure command arguments with extra whitespace and bot mentions are preserved in args."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "PROJECT_DIR", tmp_path)
    await db.init_db(tmp_db_path)

    import src.bot

    app = src.bot.build_application("123456:dummytoken")
    mock_bot_user = User(
        id=999, first_name="AntigravityBot", is_bot=True, username="AntigravityBot"
    )
    app.bot._bot_user = mock_bot_user

    chat = Chat(id=777, type="supergroup", is_forum=True)
    user = User(id=123, first_name="Admin", is_bot=False)

    msg = Message(
        message_id=801,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=user,
        text="   /model@AntigravityBot    flash    fast   ",
        message_thread_id=None,
    )
    update = Update(update_id=801, message=msg)
    update.set_bot(app.bot)

    model_handler = next(
        h for h in app.handlers[0] if getattr(h, "callback", None) == commands.model_handler
    )
    check_result = model_handler.check_update(update)
    assert check_result is not None
    args, filter_res = check_result
    assert args == ["flash", "fast"]


@pytest.mark.asyncio
async def test_new_handler_threaded_root_cmd_02(tmp_db_path, tmp_path, monkeypatch):
    """[CMD-02] Session creation command (/new) executed in Threaded Root creates new forum topic."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(config, "GATEWAY_DIR", tmp_path / ".gateway")
    await db.init_db(tmp_db_path)

    import src.bot
    from src.handlers import messages

    app = src.bot.build_application("123456:dummytoken")
    mock_bot_user = User(
        id=999, first_name="AntigravityBot", is_bot=True, username="AntigravityBot"
    )
    app.bot._bot_user = mock_bot_user
    monkeypatch.setattr(type(app.bot), "has_topics_enabled", True, raising=False)

    chat = Chat(id=777, type="supergroup", is_forum=True)
    user = User(id=123, first_name="Admin", is_bot=False)
    msg = Message(
        message_id=901,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=user,
        text="/new Feature Branch Refactor",
        message_thread_id=None,
    )
    msg.set_bot(app.bot)
    update = Update(update_id=901, message=msg)

    matched_handlers = [h for h in app.handlers[0] if h.check_update(update)]
    assert len(matched_handlers) >= 1
    new_handler_entry = matched_handlers[0]
    assert new_handler_entry.callback == commands.new_handler
    check_res = new_handler_entry.check_update(update)
    assert check_res is not None
    args, _ = check_res
    assert args == ["Feature", "Branch", "Refactor"]

    mock_topic = MagicMock()
    mock_topic.message_thread_id = 105
    context = MagicMock()
    context.args = args
    context.bot = MagicMock()
    context.bot.has_topics_enabled = True
    context.bot.create_forum_topic = AsyncMock(return_value=mock_topic)
    context.bot.send_message = AsyncMock()
    context.bot_data = {}

    with patch.object(Message, "reply_text", new_callable=AsyncMock) as mock_reply:
        await commands.new_handler(update, context)

        context.bot.create_forum_topic.assert_awaited_once_with(
            chat_id=777, name="Feature Branch Refactor"
        )

        saved = await db.get_topic(777, 105, db_path=tmp_db_path)
        assert saved is not None
        assert saved["topic_name"] == "Feature Branch Refactor"
        assert saved["workspace_path"] == str(tmp_path)

        mock_reply.assert_called_once()
        confirm_text = mock_reply.call_args[0][0]
        assert "New Topic Session" in confirm_text
        assert "Feature Branch Refactor" in confirm_text
        assert "created in the adjacent tab" in confirm_text

        context.bot.send_message.assert_called()
        welcome_call = context.bot.send_message.call_args_list[0]
        assert welcome_call.kwargs.get("message_thread_id") == 105
        assert "Feature Branch Refactor" in welcome_call.kwargs.get("text", "")

    with patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        fallback_msg = Message(
            message_id=902,
            date=datetime.now(timezone.utc),
            chat=chat,
            from_user=user,
            text="regular message in root",
            message_thread_id=None,
        )
        fallback_update = Update(update_id=902, message=fallback_msg)
        await messages.message_router(fallback_update, context)
        mock_dispatch.assert_not_called()


@pytest.mark.asyncio
async def test_new_handler_threaded_root_private_dm_cmd_02(tmp_db_path, tmp_path, monkeypatch):
    """[CMD-02] Session creation in private 1-on-1 DM with Threaded Mode active."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(config, "GATEWAY_DIR", tmp_path / ".gateway")
    await db.init_db(tmp_db_path)

    import src.bot

    app = src.bot.build_application("123456:dummytoken")
    mock_bot_user = User(
        id=999, first_name="AntigravityBot", is_bot=True, username="AntigravityBot"
    )
    app.bot._bot_user = mock_bot_user
    monkeypatch.setattr(type(app.bot), "has_topics_enabled", True, raising=False)
    monkeypatch.setattr(config, "ALLOW_DM_TOPICS", True)

    chat = Chat(id=123, type="private")
    user = User(id=123, first_name="Owner", is_bot=False)
    msg = Message(
        message_id=903,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=user,
        text="/new Feature Branch Refactor",
        message_thread_id=None,
    )
    msg.set_bot(app.bot)
    update = Update(update_id=903, message=msg)

    mock_topic = MagicMock()
    mock_topic.message_thread_id = 205
    context = MagicMock()
    context.args = ["Feature", "Branch", "Refactor"]
    context.bot = MagicMock()
    context.bot.has_topics_enabled = True
    context.bot.create_forum_topic = AsyncMock(return_value=mock_topic)
    context.bot.send_message = AsyncMock()
    context.bot_data = {}

    with patch.object(Message, "reply_text", new_callable=AsyncMock) as mock_reply:
        await commands.new_handler(update, context)

        context.bot.create_forum_topic.assert_awaited_once_with(
            chat_id=123, name="Feature Branch Refactor"
        )
        saved = await db.get_topic(123, 205, db_path=tmp_db_path)
        assert saved is not None
        assert saved["topic_name"] == "Feature Branch Refactor"

        mock_reply.assert_called_once()
        confirm_text = mock_reply.call_args[0][0]
        assert "New Topic Session" in confirm_text
        assert "Feature Branch Refactor" in confirm_text


@pytest.mark.asyncio
async def test_stop_handler_threaded_root_edge_cmd_02(tmp_db_path, tmp_path, monkeypatch):
    """[EDGE-CMD-02] Turn cancellation (/stop) in Threaded Root executes safely without active turns."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "PROJECT_DIR", tmp_path)
    await db.init_db(tmp_db_path)

    import src.bot

    app = src.bot.build_application("123456:dummytoken")
    mock_bot_user = User(
        id=999, first_name="AntigravityBot", is_bot=True, username="AntigravityBot"
    )
    app.bot._bot_user = mock_bot_user
    monkeypatch.setattr(type(app.bot), "has_topics_enabled", True, raising=False)

    chat = Chat(id=777, type="supergroup", is_forum=True)
    user = User(id=123, first_name="Admin", is_bot=False)
    msg = Message(
        message_id=904,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=user,
        text="/stop",
        message_thread_id=None,
    )
    msg.set_bot(app.bot)
    update = Update(update_id=904, message=msg)

    matched_handlers = [h for h in app.handlers[0] if h.check_update(update)]
    assert len(matched_handlers) >= 1
    assert matched_handlers[0].callback == commands.stop_handler

    with (
        patch("src.tasks.topic_queue.is_active", return_value=False) as mock_is_active,
        patch("src.tasks.topic_queue.drain", new=AsyncMock(return_value=0)) as mock_drain,
        patch.object(Message, "reply_text", new_callable=AsyncMock) as mock_reply,
    ):
        context = MagicMock()
        context.bot = app.bot
        await commands.stop_handler(update, context)

        mock_is_active.assert_called_once_with(0, chat_id=777)
        mock_drain.assert_awaited_once_with(0, chat_id=777)

        mock_reply.assert_called_once()
        reply_text = mock_reply.call_args[0][0]
        assert reply_text == "ℹ️ No active Turn is currently running."


@pytest.mark.asyncio
async def test_new_and_stop_handler_bot_mention_cmd_02_edge_cmd_02(
    tmp_db_path, tmp_path, monkeypatch
):
    """[CMD-02] and [EDGE-CMD-02] with bot mentions and surrounding whitespace in Threaded Root."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "PROJECT_DIR", tmp_path)
    await db.init_db(tmp_db_path)

    import src.bot

    app = src.bot.build_application("123456:dummytoken")
    mock_bot_user = User(
        id=999, first_name="AntigravityBot", is_bot=True, username="AntigravityBot"
    )
    app.bot._bot_user = mock_bot_user
    monkeypatch.setattr(type(app.bot), "has_topics_enabled", True, raising=False)

    chat = Chat(id=777, type="supergroup", is_forum=True)
    user = User(id=123, first_name="Admin", is_bot=False)

    msg_new = Message(
        message_id=905,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=user,
        text="   /new@AntigravityBot   Feature Branch Refactor   ",
        message_thread_id=None,
    )
    msg_new.set_bot(app.bot)
    update_new = Update(update_id=905, message=msg_new)

    new_handler_entry = next(
        h for h in app.handlers[0] if getattr(h, "callback", None) == commands.new_handler
    )
    check_new = new_handler_entry.check_update(update_new)
    assert check_new is not None
    args_new, _ = check_new
    assert args_new == ["Feature", "Branch", "Refactor"]

    msg_stop = Message(
        message_id=906,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=user,
        text="   /stop@AntigravityBot   ",
        message_thread_id=None,
    )
    msg_stop.set_bot(app.bot)
    update_stop = Update(update_id=906, message=msg_stop)

    stop_handler_entry = next(
        h for h in app.handlers[0] if getattr(h, "callback", None) == commands.stop_handler
    )
    check_stop = stop_handler_entry.check_update(update_stop)
    assert check_stop is not None


@pytest.mark.asyncio
async def test_status_handler_unauthorized_user_threaded_root_err_cmd_01(
    tmp_db_path, tmp_path, monkeypatch
):
    """[ERR-CMD-01] Unauthorized user command in Threaded Root rejected by check_auth."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {12345})
    monkeypatch.setattr(config, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(config, "GATEWAY_DIR", tmp_path / ".gateway")
    await db.init_db(tmp_db_path)

    import src.bot
    from src.auth import check_auth

    app = src.bot.build_application("123456:dummytoken")
    mock_bot_user = User(
        id=999, first_name="AntigravityBot", is_bot=True, username="AntigravityBot"
    )
    app.bot._bot_user = mock_bot_user
    monkeypatch.setattr(type(app.bot), "has_topics_enabled", True, raising=False)

    chat = Chat(id=777, type="supergroup", is_forum=True)
    unauthorized_user = User(id=99999, first_name="Attacker", is_bot=False)
    msg = Message(
        message_id=907,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=unauthorized_user,
        text="/status",
        message_thread_id=None,
    )
    msg.set_bot(app.bot)
    update = Update(update_id=907, message=msg)

    # 1. Verify check_auth fails closed
    assert check_auth(update) is False

    # 2. Verify status_handler returns immediately without replying or disclosing system information
    context = MagicMock()
    context.bot = app.bot
    with patch.object(Message, "reply_text", new_callable=AsyncMock) as mock_reply:
        await commands.status_handler(update, context)
        mock_reply.assert_not_called()


@pytest.mark.asyncio
async def test_new_handler_api_failure_threaded_root_err_cmd_02(tmp_db_path, tmp_path, monkeypatch):
    """[ERR-CMD-02] Telegram API failure during topic creation in Threaded Root handled gracefully."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(config, "GATEWAY_DIR", tmp_path / ".gateway")
    await db.init_db(tmp_db_path)

    import src.bot

    app = src.bot.build_application("123456:dummytoken")
    mock_bot_user = User(
        id=999, first_name="AntigravityBot", is_bot=True, username="AntigravityBot"
    )
    app.bot._bot_user = mock_bot_user
    monkeypatch.setattr(type(app.bot), "has_topics_enabled", True, raising=False)

    chat = Chat(id=777, type="supergroup", is_forum=True)
    user = User(id=123, first_name="Admin", is_bot=False)
    msg = Message(
        message_id=908,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=user,
        text="/new Invalid Topic Name",
        message_thread_id=None,
    )
    msg.set_bot(app.bot)
    update = Update(update_id=908, message=msg)

    context = MagicMock()
    context.args = ["Invalid", "Topic", "Name"]
    context.bot = MagicMock()
    context.bot.has_topics_enabled = True
    context.bot.create_forum_topic = AsyncMock(side_effect=BadRequest("TOPIC_NAME_INVALID"))
    context.bot_data = {}

    with patch.object(Message, "reply_text", new_callable=AsyncMock) as mock_reply:
        await commands.new_handler(update, context)

        mock_reply.assert_called_once()
        reply_text = mock_reply.call_args[0][0]
        assert "Invalid topic title" in reply_text

        # Verify no corrupt topic record in SQLite
        root_topic = await db.get_topic(777, 0, db_path=tmp_db_path)
        assert root_topic is None
        all_topics = await db.list_topics(777, db_path=tmp_db_path)
        assert len(all_topics) == 0


@pytest.mark.asyncio
async def test_new_handler_general_badrequest_threaded_root_err_cmd_02(
    tmp_db_path, tmp_path, monkeypatch
):
    """[ERR-CMD-02] General Telegram BadRequest during root topic creation notifies user and avoids corrupt topic."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(config, "GATEWAY_DIR", tmp_path / ".gateway")
    await db.init_db(tmp_db_path)

    chat = Chat(id=777, type="supergroup", is_forum=True)
    user = User(id=123, first_name="Admin", is_bot=False)
    msg = Message(
        message_id=909,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=user,
        text="/new Failing Topic",
        message_thread_id=None,
    )
    update = Update(update_id=909, message=msg)

    context = MagicMock()
    context.args = ["Failing", "Topic"]
    context.bot = MagicMock()
    context.bot.has_topics_enabled = True
    context.bot.create_forum_topic = AsyncMock(side_effect=BadRequest("Chat_admin_required"))
    context.bot_data = {}

    with patch.object(Message, "reply_text", new_callable=AsyncMock) as mock_reply:
        await commands.new_handler(update, context)

        mock_reply.assert_called_once()
        reply_text = mock_reply.call_args[0][0]
        assert "⚠️ Failed to create topic session" in reply_text

        # Verify no corrupt topic record in SQLite (not fallen back to flat DM in thread 0)
        root_topic = await db.get_topic(777, 0, db_path=tmp_db_path)
        assert root_topic is None
        all_topics = await db.list_topics(777, db_path=tmp_db_path)
        assert len(all_topics) == 0


@pytest.mark.asyncio
async def test_tittle_command_with_arguments_renames_topic_typo_01(
    tmp_db_path, tmp_path, monkeypatch
):
    """[TYPO-01] Command /tittle with arguments renames topic via sync_topic_title identically to /title.

    GIVEN an authorized user inside an active forum topic with thread_id = 44,
    AND the user sends command "/tittle Core Pipeline Refactor",
    WHEN the Telegram application processes the update via CommandHandler("tittle", commands.title_handler),
    THEN title_handler MUST extract the argument "Core Pipeline Refactor",
    AND sync_topic_title MUST be called with chat_id, thread_id = 44, title = "Core Pipeline Refactor", and bot,
    AND the topic name in SQLite and Telegram visual forum tab MUST be updated,
    AND a confirmation reply MUST be delivered to the user.
    """
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(config, "GATEWAY_DIR", tmp_path / ".gateway")
    await db.init_db(tmp_db_path)

    # Initial topic record
    await db.save_topic(
        chat_id=777,
        thread_id=44,
        topic_name="Initial Topic Name",
        db_path=tmp_db_path,
    )

    import src.bot
    from src.handlers import topics

    # 1. Verify BOT_COMMAND_ALIASES includes "tittle"
    assert "tittle" in topics.BOT_COMMAND_ALIASES, "BOT_COMMAND_ALIASES must include 'tittle'"

    # 2. Verify CommandHandler("tittle", commands.title_handler) is registered in build_application
    app = src.bot.build_application("123456:dummytoken")
    mock_bot_user = User(
        id=999, first_name="AntigravityBot", is_bot=True, username="AntigravityBot"
    )
    app.bot._bot_user = mock_bot_user

    chat = Chat(id=777, type="supergroup", is_forum=True)
    user = User(id=123, first_name="Admin", is_bot=False)
    msg = Message(
        message_id=4401,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=user,
        text="/tittle Core Pipeline Refactor",
        message_thread_id=44,
    )
    msg.set_bot(app.bot)
    update = Update(update_id=4401, message=msg)

    # Verify CommandHandler matches and extracts args
    matched_handlers = [
        h
        for h in app.handlers[0]
        if isinstance(h, src.bot.CommandHandler) and h.check_update(update)
    ]
    assert len(matched_handlers) >= 1, "No CommandHandler matched update for /tittle"
    tittle_handler_obj = matched_handlers[0]
    assert "tittle" in tittle_handler_obj.commands
    assert tittle_handler_obj.callback == commands.title_handler

    check_res = tittle_handler_obj.check_update(update)
    assert check_res is not None and check_res is not False
    extracted_args, _ = check_res
    assert extracted_args == ["Core", "Pipeline", "Refactor"]

    # 3. Execute title_handler with the update and context
    context = MagicMock()
    context.args = extracted_args
    context.bot = MagicMock()
    context.bot.edit_forum_topic = AsyncMock()

    with patch.object(Message, "reply_text", new_callable=AsyncMock) as mock_reply:
        await commands.title_handler(update, context)

        # Topic in SQLite updated
        topic = await db.get_topic(777, 44, db_path=tmp_db_path)
        assert topic is not None
        assert topic["topic_name"] == "Core Pipeline Refactor"

        # Telegram visual forum tab updated
        context.bot.edit_forum_topic.assert_called_once_with(777, 44, name="Core Pipeline Refactor")

        # Confirmation reply delivered to the user
        mock_reply.assert_called_once()
        reply_text = mock_reply.call_args[0][0]
        assert "Core Pipeline Refactor" in reply_text


@pytest.mark.asyncio
async def test_tittle_bare_registers_pending_action_typo_02(tmp_db_path, tmp_path, monkeypatch):
    """[TYPO-02] Bare /tittle command registers PENDING_TITLE_RENAME and emits ForceReply.

    GIVEN an authorized user inside an active forum topic with thread_id = 44,
    AND the user sends bare command "/tittle" without arguments,
    WHEN title_handler(update, context) executes,
    THEN PendingActionTracker.set_pending MUST register PENDING_TITLE_RENAME for (chat_id, 44),
    AND safe_reply MUST send a prompt with ForceReply(selective=True) asking for the new title,
    AND no database or Telegram API update MUST occur until the user replies.
    """
    from telegram import ForceReply
    from src.intake import PendingActionTracker, PENDING_TITLE_RENAME

    PendingActionTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(config, "GATEWAY_DIR", tmp_path / ".gateway")
    await db.init_db(tmp_db_path)

    # Pre-existing topic
    await db.save_topic(
        chat_id=777,
        thread_id=44,
        topic_name="Original Name",
        db_path=tmp_db_path,
    )

    import src.bot

    app = src.bot.build_application("123456:dummytoken")
    mock_bot_user = User(
        id=999, first_name="AntigravityBot", is_bot=True, username="AntigravityBot"
    )
    app.bot._bot_user = mock_bot_user

    chat = Chat(id=777, type="supergroup", is_forum=True)
    user = User(id=123, first_name="Admin", is_bot=False)
    msg = Message(
        message_id=4402,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=user,
        text="/tittle",
        message_thread_id=44,
    )
    msg.set_bot(app.bot)
    update = Update(update_id=4402, message=msg)

    # Verify CommandHandler matches bare /tittle
    matched_handlers = [
        h
        for h in app.handlers[0]
        if isinstance(h, src.bot.CommandHandler) and h.check_update(update)
    ]
    assert len(matched_handlers) >= 1, "No CommandHandler matched bare /tittle"
    tittle_handler_obj = matched_handlers[0]
    check_res = tittle_handler_obj.check_update(update)
    assert check_res is not None and check_res is not False
    extracted_args, _ = check_res
    assert extracted_args == []

    context = MagicMock()
    context.args = extracted_args
    context.bot = MagicMock()
    context.bot.edit_forum_topic = AsyncMock()

    with patch.object(Message, "reply_text", new_callable=AsyncMock) as mock_reply:
        await commands.title_handler(update, context)

        # ForceReply sent
        mock_reply.assert_called_once()
        reply_kwargs = mock_reply.call_args[1]
        reply_markup = reply_kwargs.get("reply_markup")
        assert isinstance(reply_markup, ForceReply)
        assert reply_markup.selective is True

        reply_text = mock_reply.call_args[0][0]
        assert "title" in reply_text.lower()

        # PENDING_TITLE_RENAME registered for (777, 44)
        assert PendingActionTracker.get_pending(777, 44) == PENDING_TITLE_RENAME

        # No database or Telegram API update until user replies
        topic = await db.get_topic(777, 44, db_path=tmp_db_path)
        assert topic is not None
        assert topic["topic_name"] == "Original Name"
        context.bot.edit_forum_topic.assert_not_called()


setattr(test_tittle_command_with_arguments_renames_topic_typo_01, "TYPO-01", True)
setattr(test_tittle_bare_registers_pending_action_typo_02, "TYPO-02", True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cmd_text,args,raw_thread_id",
    [
        ("/title Infrastructure Upgrades", ["Infrastructure", "Upgrades"], 0),
        ("/title Infrastructure Upgrades", ["Infrastructure", "Upgrades"], None),
        ("/tittle Infrastructure Upgrades", ["Infrastructure", "Upgrades"], 0),
        ("/tittle Infrastructure Upgrades", ["Infrastructure", "Upgrades"], None),
        ("/title", [], 0),
        ("/tittle", [], 0),
    ],
)
async def test_title_handler_root_rename_rejection_guard_root_rename_01(
    tmp_db_path, tmp_path, monkeypatch, cmd_text, args, raw_thread_id
):
    """[ROOT-RENAME-01] Command /title or /tittle invoked in thread_id == 0 is rejected with explanatory message.

    GIVEN a gateway instance with Threaded Mode active (is_threaded_mode(bot, chat) == True),
    AND an authorized user sends "/title Infrastructure Upgrades" (or "/tittle") in Threaded Root (thread_id == 0),
    WHEN title_handler(update, context) executes,
    THEN the handler MUST detect thread_id == 0 under Threaded Mode,
    AND safe_reply MUST deliver rejection notice "⚠️ Tab 'All' (Root) tidak dapat diubah namanya. Silakan jalankan /title <nama> di dalam tab topik yang bersangkutan.",
    AND PendingActionTracker.set_pending MUST NOT register pending action for thread_id = 0,
    AND sync_topic_title MUST NOT be invoked.
    """
    from src.intake import PendingActionTracker
    from src.handlers.messages import is_threaded_mode

    PendingActionTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(config, "GATEWAY_DIR", tmp_path / ".gateway")
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=0,
        topic_name="General",
        db_path=tmp_db_path,
    )

    import src.bot

    app = src.bot.build_application("123456:dummytoken")
    mock_bot_user = User(
        id=999, first_name="AntigravityBot", is_bot=True, username="AntigravityBot"
    )
    app.bot._bot_user = mock_bot_user
    monkeypatch.setattr(type(app.bot), "has_topics_enabled", True, raising=False)

    chat = Chat(id=777, type="supergroup", is_forum=True)
    user = User(id=123, first_name="Admin", is_bot=False)
    msg = Message(
        message_id=5001,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=user,
        text=cmd_text,
        message_thread_id=raw_thread_id,
    )
    msg.set_bot(app.bot)
    update = Update(update_id=5001, message=msg)

    # Verify is_threaded_mode returns True
    assert is_threaded_mode(app.bot, chat) is True

    mock_bot = MagicMock()
    mock_bot.has_topics_enabled = True
    mock_bot.edit_forum_topic = AsyncMock()

    context = MagicMock()
    context.args = args
    context.bot = mock_bot

    with (
        patch("src.handlers.commands.sync_topic_title", new_callable=AsyncMock) as mock_sync,
        patch.object(Message, "reply_text", new_callable=AsyncMock) as mock_reply,
    ):
        await commands.title_handler(update, context)

        # 1. safe_reply delivered rejection notice
        expected_notice = "⚠️ Tab 'All' (Root) tidak dapat diubah namanya. Silakan jalankan /title <nama> di dalam tab topik yang bersangkutan."
        mock_reply.assert_called_once()
        assert mock_reply.call_args[0][0] == expected_notice

        # 2. sync_topic_title must not be invoked
        mock_sync.assert_not_called()
        context.bot.edit_forum_topic.assert_not_called()

        # 3. PendingActionTracker.set_pending must not register pending action for thread_id = 0
        assert PendingActionTracker.get_pending(777, 0) is None

        # 4. DB topic for thread 0 preserved unchanged
        topic = await db.get_topic(777, 0, db_path=tmp_db_path)
        assert topic is not None
        assert topic["topic_name"] == "General"


@pytest.mark.asyncio
async def test_tittle_unauthorized_user_rejected_by_check_auth_err_typo_01(
    tmp_db_path, tmp_path, monkeypatch
):
    """[ERR-TYPO-01] Unauthorized user sending /tittle is rejected by check_auth.

    GIVEN a gateway configured with TELEGRAM_ALLOWED_USERS = {12345},
    AND an unauthorized user with user_id = 99999 sends "/tittle Malicious Rename",
    WHEN title_handler(update, context) executes,
    THEN check_auth(update) MUST return False,
    AND the handler MUST return immediately without replying or modifying any topic title.
    """
    from src.auth import check_auth
    from src.intake import PendingActionTracker

    PendingActionTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {12345})
    monkeypatch.setattr(config, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(config, "GATEWAY_DIR", tmp_path / ".gateway")
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=44,
        topic_name="Existing Topic",
        db_path=tmp_db_path,
    )

    import src.bot

    app = src.bot.build_application("123456:dummytoken")
    mock_bot_user = User(
        id=999, first_name="AntigravityBot", is_bot=True, username="AntigravityBot"
    )
    app.bot._bot_user = mock_bot_user

    chat = Chat(id=777, type="supergroup", is_forum=True)
    unauthorized_user = User(id=99999, first_name="Attacker", is_bot=False)
    msg = Message(
        message_id=5002,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=unauthorized_user,
        text="/tittle Malicious Rename",
        message_thread_id=44,
    )
    msg.set_bot(app.bot)
    update = Update(update_id=5002, message=msg)

    # 1. Verify check_auth fails closed
    assert check_auth(update) is False

    mock_bot = MagicMock()
    mock_bot.edit_forum_topic = AsyncMock()

    context = MagicMock()
    context.args = ["Malicious", "Rename"]
    context.bot = mock_bot

    with (
        patch("src.handlers.commands.sync_topic_title", new_callable=AsyncMock) as mock_sync,
        patch.object(Message, "reply_text", new_callable=AsyncMock) as mock_reply,
    ):
        await commands.title_handler(update, context)

        # Handler returned immediately without replying
        mock_reply.assert_not_called()
        mock_sync.assert_not_called()
        context.bot.edit_forum_topic.assert_not_called()

        # No pending action registered
        assert PendingActionTracker.get_pending(777, 44) is None

        # Topic unchanged in database
        topic = await db.get_topic(777, 44, db_path=tmp_db_path)
        assert topic is not None
        assert topic["topic_name"] == "Existing Topic"


setattr(test_title_handler_root_rename_rejection_guard_root_rename_01, "ROOT-RENAME-01", True)
setattr(test_tittle_unauthorized_user_rejected_by_check_auth_err_typo_01, "ERR-TYPO-01", True)


@pytest.mark.asyncio
async def test_tittle_forbidden_permission_failure_notifies_user_err_typo_02(
    tmp_db_path, tmp_path, monkeypatch
):
    """[ERR-TYPO-02] Command /tittle encountering Telegram Forbidden permission failure notifies user gracefully.

    GIVEN an authorized user in an active forum topic with thread_id = 44,
    AND the user sends "/tittle Autonomous Agent Pipeline",
    AND sync_topic_title encounters telegram.error.Forbidden("Not enough rights to edit forum topic"),
    WHEN title_handler(update, context) processes the rename,
    THEN the local SQLite database MUST still reflect the updated topic name,
    AND safe_reply MUST notify the user that Telegram permissions were insufficient to rename the visual tab,
    AND the handler MUST terminate cleanly without unhandled exceptions.
    """
    from telegram.error import Forbidden

    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(config, "GATEWAY_DIR", tmp_path / ".gateway")
    await db.init_db(tmp_db_path)

    # Initial topic record
    await db.save_topic(
        chat_id=777,
        thread_id=44,
        topic_name="Initial Topic Name",
        db_path=tmp_db_path,
    )

    import src.bot

    app = src.bot.build_application("123456:dummytoken")
    mock_bot_user = User(
        id=999, first_name="AntigravityBot", is_bot=True, username="AntigravityBot"
    )
    app.bot._bot_user = mock_bot_user

    chat = Chat(id=777, type="supergroup", is_forum=True)
    user = User(id=123, first_name="Admin", is_bot=False)
    msg = Message(
        message_id=4405,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=user,
        text="/tittle Autonomous Agent Pipeline",
        message_thread_id=44,
    )
    msg.set_bot(app.bot)
    update = Update(update_id=4405, message=msg)

    context = MagicMock()
    context.args = ["Autonomous", "Agent", "Pipeline"]
    context.bot = MagicMock()
    context.bot.edit_forum_topic = AsyncMock(
        side_effect=Forbidden("Not enough rights to edit forum topic")
    )

    with patch.object(Message, "reply_text", new_callable=AsyncMock) as mock_reply:
        await commands.title_handler(update, context)

        # 1. Local SQLite database reflects the updated topic name
        topic = await db.get_topic(777, 44, db_path=tmp_db_path)
        assert topic is not None
        assert topic["topic_name"] == "Autonomous Agent Pipeline"

        # 2. safe_reply notified user that Telegram permissions were insufficient to rename visual tab
        mock_reply.assert_called_once()
        reply_text = mock_reply.call_args[0][0]
        assert "permission" in reply_text.lower()
        assert "Autonomous Agent Pipeline" in reply_text


@pytest.mark.asyncio
async def test_tittle_forbidden_direct_exception_from_sync_notifies_user_err_typo_02(
    tmp_db_path, tmp_path, monkeypatch
):
    """[ERR-TYPO-02] Telegram Forbidden permission failure handled gracefully via sync_topic_title seam.

    GIVEN an authorized user in an active forum topic with thread_id = 44,
    AND the user sends "/tittle Autonomous Agent Pipeline",
    AND bot.edit_forum_topic encounters telegram.error.Forbidden("Not enough rights to edit forum topic"),
    WHEN title_handler(update, context) processes the rename,
    THEN sync_topic_title catches Forbidden and returns fallback TopicSyncResult,
    AND the local SQLite database MUST still reflect the updated topic name,
    AND safe_reply MUST notify the user that Telegram permissions were insufficient to rename the visual tab,
    AND the handler MUST terminate cleanly without unhandled exceptions.
    """
    from telegram.error import Forbidden

    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(config, "GATEWAY_DIR", tmp_path / ".gateway")
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=777,
        thread_id=44,
        topic_name="Initial Topic Name",
        db_path=tmp_db_path,
    )

    import src.bot

    app = src.bot.build_application("123456:dummytoken")
    mock_bot_user = User(
        id=999, first_name="AntigravityBot", is_bot=True, username="AntigravityBot"
    )
    app.bot._bot_user = mock_bot_user

    chat = Chat(id=777, type="supergroup", is_forum=True)
    user = User(id=123, first_name="Admin", is_bot=False)
    msg = Message(
        message_id=4407,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=user,
        text="/tittle Autonomous Agent Pipeline",
        message_thread_id=44,
    )
    msg.set_bot(app.bot)
    update = Update(update_id=4407, message=msg)

    context = MagicMock()
    context.args = ["Autonomous", "Agent", "Pipeline"]
    context.bot = MagicMock()
    context.bot.edit_forum_topic = AsyncMock(
        side_effect=Forbidden("Not enough rights to edit forum topic")
    )

    with patch.object(Message, "reply_text", new_callable=AsyncMock) as mock_reply:
        await commands.title_handler(update, context)

        # 1. Local SQLite database reflects the updated topic name
        topic = await db.get_topic(777, 44, db_path=tmp_db_path)
        assert topic is not None
        assert topic["topic_name"] == "Autonomous Agent Pipeline"

        # 2. safe_reply notified user that Telegram permissions were insufficient to rename visual tab
        mock_reply.assert_called_once()
        reply_text = mock_reply.call_args[0][0]
        assert "permission" in reply_text.lower()
        assert "Autonomous Agent Pipeline" in reply_text


test_title_handler_forbidden_sync_fallback_err_typo_02 = (
    test_tittle_forbidden_direct_exception_from_sync_notifies_user_err_typo_02
)


@pytest.mark.asyncio
async def test_tittle_excessive_length_and_control_chars_edge_typo_01(
    tmp_db_path, tmp_path, monkeypatch
):
    """[EDGE-TYPO-01] Command /tittle with excessive length and control characters sanitizes and truncates to 128 characters.

    GIVEN an authorized user in an active forum topic with thread_id = 44,
    AND the user sends "/tittle " + "A" * 150 + "\\x00\\x07",
    WHEN title_handler(update, context) executes,
    THEN control characters MUST be stripped from the title,
    AND the title MUST be truncated cleanly to 128 characters via truncate_topic_title,
    AND sync_topic_title MUST be invoked with the sanitized, truncated title,
    AND SQLite and Telegram visual forum tab MUST be updated with the sanitized title.
    """
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(config, "GATEWAY_DIR", tmp_path / ".gateway")
    await db.init_db(tmp_db_path)

    # Initial topic record
    await db.save_topic(
        chat_id=777,
        thread_id=44,
        topic_name="Initial Topic Name",
        db_path=tmp_db_path,
    )

    import src.bot

    app = src.bot.build_application("123456:dummytoken")
    mock_bot_user = User(
        id=999, first_name="AntigravityBot", is_bot=True, username="AntigravityBot"
    )
    app.bot._bot_user = mock_bot_user

    chat = Chat(id=777, type="supergroup", is_forum=True)
    user = User(id=123, first_name="Admin", is_bot=False)
    raw_payload = "A" * 150 + "\x00\x07"
    msg = Message(
        message_id=4406,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=user,
        text=f"/tittle {raw_payload}",
        message_thread_id=44,
    )
    msg.set_bot(app.bot)
    update = Update(update_id=4406, message=msg)

    context = MagicMock()
    context.args = [raw_payload]
    context.bot = MagicMock()
    context.bot.edit_forum_topic = AsyncMock()

    expected_sanitized_title = "A" * 128
    assert len(expected_sanitized_title) == 128

    with (
        patch(
            "src.handlers.commands.sync_topic_title", wraps=commands.sync_topic_title
        ) as spy_sync,
        patch.object(Message, "reply_text", new_callable=AsyncMock) as mock_reply,
    ):
        await commands.title_handler(update, context)

        # 1. sync_topic_title MUST be invoked with the sanitized, truncated title
        spy_sync.assert_awaited_once_with(777, 44, expected_sanitized_title, context.bot)

        # 2. SQLite updated with sanitized, truncated title
        topic = await db.get_topic(777, 44, db_path=tmp_db_path)
        assert topic is not None
        assert topic["topic_name"] == expected_sanitized_title
        assert len(topic["topic_name"]) == 128
        assert "\x00" not in topic["topic_name"]
        assert "\x07" not in topic["topic_name"]

        # 3. Telegram visual forum tab updated with sanitized title
        context.bot.edit_forum_topic.assert_awaited_once_with(
            777, 44, name=expected_sanitized_title
        )

        # 4. Confirmation reply delivered
        mock_reply.assert_called_once()
        reply_text = mock_reply.call_args[0][0]
        assert expected_sanitized_title in reply_text


setattr(test_tittle_forbidden_permission_failure_notifies_user_err_typo_02, "ERR-TYPO-02", True)
setattr(
    test_tittle_forbidden_direct_exception_from_sync_notifies_user_err_typo_02, "ERR-TYPO-02", True
)
setattr(test_tittle_excessive_length_and_control_chars_edge_typo_01, "EDGE-TYPO-01", True)


@pytest.mark.asyncio
async def test_duplicate_bare_tittle_command_refreshes_pending_action_edge_typo_02(
    tmp_db_path, tmp_path, monkeypatch
):
    """[EDGE-TYPO-02] Duplicate bare /tittle command in same thread updates pending action idempotently.

    GIVEN an authorized user in an active forum topic with thread_id = 44,
    AND PENDING_TITLE_RENAME is already registered for (chat_id, 44),
    AND the user issues a second bare "/tittle" command,
    WHEN title_handler(update, context) executes,
    THEN PendingActionTracker.set_pending MUST idempotently refresh the pending rename state with a renewed 5-minute TTL,
    AND safe_reply MUST re-send the ForceReply prompt without creating duplicate database records.
    """
    from telegram import ForceReply
    from src.intake import PendingActionTracker, PENDING_TITLE_RENAME

    PendingActionTracker.reset_default()
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(config, "GATEWAY_DIR", tmp_path / ".gateway")
    await db.init_db(tmp_db_path)

    chat_id = 777
    thread_id = 44

    # 1. Pre-existing forum topic record in SQLite
    await db.save_topic(
        chat_id=chat_id,
        thread_id=thread_id,
        topic_name="Original Name",
        db_path=tmp_db_path,
    )

    # 2. PENDING_TITLE_RENAME is already registered for (chat_id, 44) at t = 1000.0
    current_time = 1000.0
    tracker = PendingActionTracker.get_default()
    tracker.clock_fn = lambda: current_time
    PendingActionTracker.set_pending(chat_id, thread_id, PENDING_TITLE_RENAME)
    assert PendingActionTracker.get_pending(chat_id, thread_id) == PENDING_TITLE_RENAME

    # 3. Time advances by 200 seconds (t = 1200.0).
    # Without renewal, the pending action would expire at t = 1300.0 (300s TTL).
    current_time = 1200.0

    import src.bot

    app = src.bot.build_application("123456:dummytoken")
    mock_bot_user = User(
        id=999, first_name="AntigravityBot", is_bot=True, username="AntigravityBot"
    )
    app.bot._bot_user = mock_bot_user

    chat = Chat(id=chat_id, type="supergroup", is_forum=True)
    user = User(id=123, first_name="Admin", is_bot=False)
    msg = Message(
        message_id=4405,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=user,
        text="/tittle",
        message_thread_id=thread_id,
    )
    msg.set_bot(app.bot)
    update = Update(update_id=4405, message=msg)

    # Verify CommandHandler matches bare /tittle
    matched_handlers = [
        h
        for h in app.handlers[0]
        if isinstance(h, src.bot.CommandHandler) and h.check_update(update)
    ]
    assert len(matched_handlers) >= 1, "No CommandHandler matched bare /tittle"
    tittle_handler_obj = matched_handlers[0]
    check_res = tittle_handler_obj.check_update(update)
    assert check_res is not None and check_res is not False
    extracted_args, _ = check_res
    assert extracted_args == []

    context = MagicMock()
    context.args = extracted_args
    context.bot = MagicMock()
    context.bot.edit_forum_topic = AsyncMock()

    with (
        patch("src.handlers.commands.safe_reply", wraps=commands.safe_reply) as spy_safe_reply,
        patch.object(Message, "reply_text", new_callable=AsyncMock) as mock_reply,
    ):
        await commands.title_handler(update, context)

        # 4. safe_reply MUST re-send the ForceReply prompt
        spy_safe_reply.assert_called_once()
        mock_reply.assert_called_once()
        reply_kwargs = mock_reply.call_args[1]
        reply_markup = reply_kwargs.get("reply_markup")
        assert isinstance(reply_markup, ForceReply)
        assert reply_markup.selective is True
        reply_text = mock_reply.call_args[0][0]
        assert "title" in reply_text.lower()

        # 5. PendingActionTracker.set_pending MUST idempotently refresh the pending rename state with a renewed 5-minute TTL
        # At t = 1400.0 (400 seconds after initial registration, past original 300s TTL):
        # State MUST still be active because of renewed 5-minute TTL from t = 1200.0.
        current_time = 1400.0
        assert PendingActionTracker.get_pending(chat_id, thread_id) == PENDING_TITLE_RENAME

        # Verify no duplicate entries in tracking table
        matching_entries = [k for k in tracker._entries.keys() if k == (chat_id, thread_id)]
        assert len(matching_entries) == 1

        # At t = 1500.1 (300.1 seconds after the renewal at t = 1200.0):
        # State MUST now be expired.
        current_time = 1500.1
        assert PendingActionTracker.get_pending(chat_id, thread_id) is None

        # 6. Database records: without creating duplicate database records
        async with db.get_db_connection(tmp_db_path) as conn:
            async with conn.execute(
                "SELECT COUNT(*) as cnt FROM topics WHERE chat_id = ? AND thread_id = ?",
                (chat_id, thread_id),
            ) as cursor:
                row = await cursor.fetchone()
                assert row is not None and row["cnt"] == 1
            async with conn.execute("SELECT COUNT(*) as total FROM topics") as cursor:
                row = await cursor.fetchone()
                assert row is not None and row["total"] == 1

        topic = await db.get_topic(chat_id, thread_id, db_path=tmp_db_path)
        assert topic is not None
        assert topic["topic_name"] == "Original Name"

        # Telegram visual forum tab NOT modified
        context.bot.edit_forum_topic.assert_not_called()


setattr(
    test_duplicate_bare_tittle_command_refreshes_pending_action_edge_typo_02,
    "EDGE-TYPO-02",
    True,
)


@pytest.mark.parametrize("_scenario", ["CMD-NEW-01"])
@pytest.mark.asyncio
async def test_new_handler_flat_dm_session_refresh_cmd_new_01(_scenario, tmp_db_path, monkeypatch):
    """Scenario [CMD-NEW-01]: Command /new in Flat 1-on-1 DM executes Flat Session Refresh without calling create_forum_topic."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "ALLOW_DM_TOPICS", False)
    await db.init_db(tmp_db_path)

    chat_id = 123
    # Seed prior topic record at (chat_id, 0) with active conversation_id
    await db.save_topic(
        chat_id=chat_id,
        thread_id=0,
        topic_name="Old Session Name",
        workspace_path=str(config.PROJECT_DIR),
        conversation_id="conv-old-123",
        model="pro",
        last_synced_step_index=5,
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=0,
        text="/new Fast Prototyping Slice",
        args=["Fast", "Prototyping", "Slice"],
    )
    update.effective_chat.type = "private"
    update.effective_chat.is_forum = False

    with (
        patch("src.agentapi.delete_conversation", new_callable=AsyncMock) as mock_delete,
        patch("src.tasks.topic_queue.drain", new_callable=AsyncMock) as mock_drain,
    ):
        await commands.new_handler(update, context)

        # 1. create_forum_topic MUST NOT be called
        context.bot.create_forum_topic.assert_not_called()

        # 2. Previous turns drained on origin thread
        mock_drain.assert_awaited_once_with(0, chat_id=chat_id)

        # 3. Previous session state cleaned up via agentapi.delete_conversation
        mock_delete.assert_awaited_once_with("conv-old-123")

        # 4. db.save_topic state reset at (chat_id, 0)
        topic = await db.get_topic(chat_id, 0, db_path=tmp_db_path)
        assert topic is not None
        assert topic["topic_name"] == "Fast Prototyping Slice"
        assert topic["conversation_id"] is None
        assert topic["model"] == "pro"
        assert topic["last_synced_step_index"] == 0

        # 5. safe_reply confirmation delivered without advising adjacent tabs
        update.message.reply_text.assert_called_once()
        reply_text = update.message.reply_text.call_args[0][0]
        assert "Fast Prototyping Slice" in reply_text
        assert "Sesi baru dimulai" in reply_text
        assert "adjacent tab" not in reply_text.lower()
        assert "@botfather" not in reply_text.lower()


@pytest.mark.parametrize("_scenario", ["CMD-NEW-02"])
@pytest.mark.asyncio
async def test_new_handler_supergroup_forum_cmd_new_02(
    _scenario: str, tmp_db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scenario [CMD-NEW-02]: Command /new in Forum Supergroup creates forum topic tab and delivers welcome banner."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    chat_id = -1001234567890
    origin_thread = 0
    update, context = make_mock_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=origin_thread,
        text="/new Backend Microservice",
        args=["Backend", "Microservice"],
    )
    update.effective_chat.type = "supergroup"
    update.effective_chat.is_forum = True

    new_thread_id = 888
    mock_topic = MagicMock()
    mock_topic.message_thread_id = new_thread_id
    context.bot.create_forum_topic = AsyncMock(return_value=mock_topic)

    with patch("src.handlers.commands.deliver_text", new_callable=AsyncMock) as mock_deliver:
        await commands.new_handler(update, context)

        # 1. context.bot.create_forum_topic MUST be invoked with name="Backend Microservice"
        context.bot.create_forum_topic.assert_awaited_once_with(
            chat_id=chat_id, name="Backend Microservice"
        )

        # 2. db.save_topic MUST save new topic record with returned message_thread_id
        topic = await db.get_topic(chat_id, new_thread_id, db_path=tmp_db_path)
        assert topic is not None
        assert topic["topic_name"] == "Backend Microservice"
        assert topic["conversation_id"] is None
        assert topic["workspace_path"] == str(config.PROJECT_DIR)

        # 3. deliver_text MUST deliver the welcome message into the new forum topic thread
        mock_deliver.assert_awaited_once()
        bot_arg, target_chat_id, target_thread_id, welcome_text = mock_deliver.call_args[0]
        assert bot_arg == context.bot
        assert target_chat_id == chat_id
        assert target_thread_id == new_thread_id
        assert "Backend Microservice" in welcome_text
        assert "New Session Ready" in welcome_text

        # 4. A confirmation reply MUST be sent to the user in the origin thread
        update.message.reply_text.assert_called_once()
        confirm_text = update.message.reply_text.call_args[0][0]
        assert "Backend Microservice" in confirm_text
        assert "adjacent tab" in confirm_text


@pytest.mark.parametrize("_scenario", ["EDGE-CMD-NEW-01"])
@pytest.mark.asyncio
async def test_new_handler_flat_dm_bare_new_edge_cmd_new_01(_scenario, tmp_db_path, monkeypatch):
    """Scenario [EDGE-CMD-NEW-01]: Bare /new command in Flat DM assigns default session name and refreshes state."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "ALLOW_DM_TOPICS", False)
    await db.init_db(tmp_db_path)

    chat_id = 123
    update, context = make_mock_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=0,
        text="/new",
        args=[],
    )
    update.effective_chat.type = "private"
    update.effective_chat.is_forum = False

    expected_default_title = f"{config.PROJECT_DIR.name} (New Session)"

    with (
        patch("src.agentapi.delete_conversation", new_callable=AsyncMock) as mock_delete,
        patch("src.tasks.topic_queue.drain", new_callable=AsyncMock) as mock_drain,
    ):
        await commands.new_handler(update, context)

        context.bot.create_forum_topic.assert_not_called()
        mock_drain.assert_awaited_once_with(0, chat_id=chat_id)
        mock_delete.assert_not_called()

        topic = await db.get_topic(chat_id, 0, db_path=tmp_db_path)
        assert topic is not None
        assert topic["topic_name"] == expected_default_title
        assert topic["conversation_id"] is None

        update.message.reply_text.assert_called_once()
        reply_text = update.message.reply_text.call_args[0][0]
        assert expected_default_title in reply_text
        assert "Sesi baru dimulai" in reply_text
        assert "adjacent tab" not in reply_text.lower()
        assert "@botfather" not in reply_text.lower()


@pytest.mark.parametrize("_scenario", ["ERR-CMD-NEW-01"])
@pytest.mark.parametrize(
    "deletion_error",
    [
        RuntimeError("ConnectRPC 503 Service Unavailable"),
        ConnectionError("Network connection reset by peer"),
    ],
)
@pytest.mark.asyncio
async def test_new_handler_flat_dm_upstream_deletion_failure_err_cmd_new_01(
    _scenario: str,
    deletion_error: Exception,
    tmp_db_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Scenario [ERR-CMD-NEW-01]: Upstream deletion failure during Flat Session Refresh does not block session reset."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "ALLOW_DM_TOPICS", False)
    await db.init_db(tmp_db_path)

    chat_id = 123
    await db.save_topic(
        chat_id=chat_id,
        thread_id=0,
        topic_name="Previous Session",
        workspace_path=str(config.PROJECT_DIR),
        conversation_id="conv-failing-123",
        model=config.DEFAULT_MODEL,
        last_synced_step_index=1,
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=0,
        text="/new Fresh Start",
        args=["Fresh", "Start"],
    )
    update.effective_chat.type = "private"
    update.effective_chat.is_forum = False

    with (
        patch(
            "src.agentapi.delete_conversation",
            side_effect=deletion_error,
        ),
        patch("src.tasks.topic_queue.drain", new_callable=AsyncMock) as mock_drain,
        caplog.at_level(logging.WARNING),
    ):
        await commands.new_handler(update, context)

        context.bot.create_forum_topic.assert_not_called()
        mock_drain.assert_awaited_once_with(0, chat_id=chat_id)

        # Deletion failure MUST be caught and logged as warning
        assert any(
            "Failed to delete old conversation conv-failing-123 on flat reset" in record.message
            for record in caplog.records
            if record.levelno == logging.WARNING
        )

        # Reset MUST proceed despite deletion failure
        topic = await db.get_topic(chat_id, 0, db_path=tmp_db_path)
        assert topic is not None
        assert topic["topic_name"] == "Fresh Start"
        assert topic["conversation_id"] is None

        # Confirmation MUST be delivered successfully
        update.message.reply_text.assert_called_once()
        reply_text = update.message.reply_text.call_args[0][0]
        assert "Fresh Start" in reply_text
        assert "Sesi baru dimulai" in reply_text


@pytest.mark.parametrize("_scenario", ["EDGE-CMD-NEW-02"])
@pytest.mark.asyncio
async def test_new_handler_flat_dm_control_chars_edge_cmd_new_02(
    _scenario, tmp_db_path, monkeypatch
):
    """Scenario [EDGE-CMD-NEW-02]: Title with control characters or excessive length in Flat DM is sanitized and truncated."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "ALLOW_DM_TOPICS", False)
    await db.init_db(tmp_db_path)

    chat_id = 123
    dirty_title = "Dirty\x00Title\x1fWith\nNewlines " + ("X" * 150)
    update, context = make_mock_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=0,
        text=f"/new {dirty_title}",
        args=[dirty_title],
    )
    update.effective_chat.type = "private"
    update.effective_chat.is_forum = False

    with patch("src.tasks.topic_queue.drain", new_callable=AsyncMock):
        await commands.new_handler(update, context)

        topic = await db.get_topic(chat_id, 0, db_path=tmp_db_path)
        assert topic is not None
        assert "\x00" not in topic["topic_name"]
        assert "\x1f" not in topic["topic_name"]
        assert "\n" not in topic["topic_name"]
        assert len(topic["topic_name"]) <= 128
        assert topic["conversation_id"] is None


@pytest.mark.parametrize("_scenario", ["EDGE-CMD-NEW-03"])
@pytest.mark.asyncio
async def test_new_handler_flat_dm_drains_running_turn_edge_cmd_new_03(
    _scenario, tmp_db_path, monkeypatch
):
    """Scenario [EDGE-CMD-NEW-03]: Concurrent running turn in Flat DM is drained before resetting conversation state."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "ALLOW_DM_TOPICS", False)
    await db.init_db(tmp_db_path)

    chat_id = 123
    await db.save_topic(
        chat_id=chat_id,
        thread_id=0,
        topic_name="Active Working Topic",
        workspace_path=str(config.PROJECT_DIR),
        conversation_id="conv-active-789",
        model=config.DEFAULT_MODEL,
        last_synced_step_index=2,
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=0,
        text="/new Fresh Task",
        args=["Fresh", "Task"],
    )
    update.effective_chat.type = "private"
    update.effective_chat.is_forum = False

    with (
        patch("src.tasks.topic_queue.drain", new_callable=AsyncMock) as mock_drain,
        patch("src.agentapi.delete_conversation", new_callable=AsyncMock) as mock_delete,
    ):
        await commands.new_handler(update, context)

        mock_drain.assert_awaited_once_with(0, chat_id=chat_id)
        mock_delete.assert_awaited_once_with("conv-active-789")

        topic = await db.get_topic(chat_id, 0, db_path=tmp_db_path)
        assert topic is not None
        assert topic["topic_name"] == "Fresh Task"
        assert topic["conversation_id"] is None


@pytest.mark.asyncio
async def test_scenario_bind_01_bare_bind_inspection(tmp_db_path, tmp_path, monkeypatch):
    """[BIND-01] Bare /bind inspects active Target Project, Home Anchor, and containment roots without DB mutation."""
    user_home = tmp_path / "home"
    ws_root = user_home / "agy-workspaces"
    marketing_dir = ws_root / "marketing"
    marketing_dir.mkdir(parents=True, exist_ok=True)
    allowed_var_www = tmp_path / "var_www"
    allowed_var_www.mkdir(parents=True, exist_ok=True)
    home_anchor = tmp_path / "default_anchor"
    home_anchor.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_anchor)
    monkeypatch.setattr(config, "ALLOWED_WORKSPACE_ROOTS", (allowed_var_www,))
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    await db.init_db(tmp_db_path)

    # Pre-populate Topic 42 bound to marketing directory
    await db.save_topic(
        chat_id=-1001,
        thread_id=42,
        topic_name="Marketing Topic",
        workspace_path=str(marketing_dir.resolve()),
        conversation_id="conv-mkt-42",
        model="gemini-3.8-flash",
        last_synced_step_index=3,
        db_path=tmp_db_path,
    )

    # 1. Bare /bind in Topic 42
    update_42, context_42 = make_mock_update(user_id=123, chat_id=-1001, thread_id=42, text="/bind")
    await commands.bind_handler(update_42, context_42)

    update_42.message.reply_text.assert_called_once()
    reply_42 = update_42.message.reply_text.call_args[0][0]

    resolved_marketing = str(marketing_dir.resolve())
    assert resolved_marketing in reply_42
    assert str(home_anchor.resolve()) in reply_42 or str(home_anchor) in reply_42
    assert str(ws_root.resolve()) in reply_42 or str(ws_root) in reply_42
    assert str(allowed_var_www.resolve()) in reply_42 or str(allowed_var_www) in reply_42
    assert "/bind" in reply_42

    # Verify state.db was not mutated and conversation_id was not reset
    topic_after_42 = await db.get_topic(-1001, 42, db_path=tmp_db_path)
    assert topic_after_42 is not None
    assert topic_after_42["conversation_id"] == "conv-mkt-42"
    assert topic_after_42["last_synced_step_index"] == 3

    # 2. Bare /bind in 1-on-1 Flat DM (chat_id=500, thread_id=0) not yet registered
    update_500, context_500 = make_mock_update(user_id=123, chat_id=500, thread_id=0, text="/bind")
    update_500.effective_chat.type = "private"
    update_500.effective_chat.is_forum = False
    await commands.bind_handler(update_500, context_500)

    update_500.message.reply_text.assert_called_once()
    reply_500 = update_500.message.reply_text.call_args[0][0]
    assert str(home_anchor.resolve()) in reply_500 or str(home_anchor) in reply_500

    # Verify no extraneous row inserted into state.db
    assert await db.get_topic(500, 0, db_path=tmp_db_path) is None


setattr(test_scenario_bind_01_bare_bind_inspection, "BIND-01", True)


@pytest.mark.asyncio
async def test_scenario_bind_02_topic_rebind_atomic_reset_and_status(
    tmp_db_path, tmp_path, monkeypatch
):
    """[BIND-02] Switching a Forum Topic to a different Target Project resets Session state atomically and updates /status."""
    from src.intake import PendingDirectiveTracker

    user_home = tmp_path / "home"
    ws_root = user_home / "agy-workspaces"
    backend_dir = ws_root / "backend"
    backend_dir.mkdir(parents=True, exist_ok=True)
    identity_dir = backend_dir / ".agents" / "identity"
    identity_dir.mkdir(parents=True, exist_ok=True)
    (identity_dir / "SOUL.md").write_text(
        "---\nname: Backend Lead\narchetype: Systems Architect\n---\n",
        encoding="utf-8",
    )

    home_anchor = tmp_path / "default_anchor"
    home_anchor.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_anchor)
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    await db.init_db(tmp_db_path)

    # GIVEN Topic (-1001, 50) bound to PROJECT_DIR with active session and pending directive
    await db.save_topic(
        chat_id=-1001,
        thread_id=50,
        topic_name="Backend Discussion",
        workspace_path=str(home_anchor),
        conversation_id="conv-old",
        model="claude-sonnet-4-6",
        last_synced_step_index=5,
        effort="high",
        db_path=tmp_db_path,
    )
    PendingDirectiveTracker.set_pending(-1001, 50, "/test")
    assert PendingDirectiveTracker.get_pending(-1001, 50) is not None

    # WHEN user invokes /bind backend
    update_bind, context_bind = make_mock_update(
        user_id=123,
        chat_id=-1001,
        thread_id=50,
        text="/bind backend",
        args=["backend"],
    )
    await commands.bind_handler(update_bind, context_bind)

    update_bind.message.reply_text.assert_called_once()

    # THEN db.bind_topic_workspace updated workspace_path and atomically reset session
    topic_after = await db.get_topic(-1001, 50, db_path=tmp_db_path)
    assert topic_after is not None
    assert topic_after["workspace_path"] == str(backend_dir.resolve())
    assert topic_after["conversation_id"] is None
    assert topic_after["last_synced_step_index"] == 0
    assert topic_after["topic_name"] == "Backend Discussion"
    assert topic_after["model"] == "claude-sonnet-4-6"
    assert topic_after["effort"] == "high"

    # AND PendingDirectiveTracker is cleared
    assert PendingDirectiveTracker.get_pending(-1001, 50) is None

    # AND invoking /status in Topic 50 displays "backend", its path, project_id, and Agent Profile
    update_status, context_status = make_mock_update(
        user_id=123,
        chat_id=-1001,
        thread_id=50,
        text="/status",
    )
    await commands.status_handler(update_status, context_status)
    update_status.message.reply_text.assert_called_once()
    status_reply = update_status.message.reply_text.call_args[0][0]

    assert "backend" in status_reply
    assert str(backend_dir.resolve()) in status_reply
    assert "Backend Lead" in status_reply


setattr(test_scenario_bind_02_topic_rebind_atomic_reset_and_status, "BIND-02", True)


@pytest.mark.asyncio
async def test_bind_handler_mid_turn_queue_guard_per_topic_isolation_EDGE_BIND_02(
    tmp_db_path, tmp_path, monkeypatch
):
    """[EDGE-BIND-02]: Mid-turn guard isolates per-topic blocking without blocking concurrent idle topics.

    GIVEN Topic A (-1001, 42) with an active running turn in TopicQueue (or queued in TopicQueue),
    while Topic B (-1001, 43) is completely idle:
    WHEN /bind is executed in Topic A,
    THEN it MUST be rejected with a busy notice without mutating DB state.
    AND WHEN /bind is executed in Topic B,
    THEN it MUST succeed immediately.
    """
    from src.tasks import TopicQueue, _TopicQueueBuffer, QueuedTurn

    user_home = tmp_path / "home"
    ws_root = user_home / "agy-workspaces"
    marketing_dir = ws_root / "marketing"
    marketing_dir.mkdir(parents=True, exist_ok=True)

    home_anchor = tmp_path / "default_anchor"
    home_anchor.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_anchor)
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    await db.init_db(tmp_db_path)

    # Setup Topic A (42) and Topic B (43) both bound to home_anchor
    await db.save_topic(
        chat_id=-1001,
        thread_id=42,
        topic_name="Topic A",
        workspace_path=str(home_anchor),
        conversation_id="conv-topic-a",
        model="flash",
        last_synced_step_index=5,
        effort="medium",
        db_path=tmp_db_path,
    )
    await db.save_topic(
        chat_id=-1001,
        thread_id=43,
        topic_name="Topic B",
        workspace_path=str(home_anchor),
        conversation_id="conv-topic-b",
        model="flash",
        last_synced_step_index=8,
        effort="medium",
        db_path=tmp_db_path,
    )

    # Dedicated TopicQueue instance to test seam directly
    test_queue = TopicQueue(max_concurrent=2)
    monkeypatch.setattr("src.handlers.commands.topic_queue", test_queue)

    # Phase 1: Topic A has an actively running turn in TopicQueue
    mock_active_task = MagicMock(spec=asyncio.Task)
    mock_active_task.done.return_value = False
    test_queue._active_tasks[(-1001, 42)] = mock_active_task

    assert test_queue.is_active(42, chat_id=-1001) is True
    assert test_queue.is_active(43, chat_id=-1001) is False

    # WHEN /bind marketing is invoked in Topic A
    update_a, context_a = make_mock_update(
        user_id=123,
        chat_id=-1001,
        thread_id=42,
        text="/bind marketing",
        args=["marketing"],
    )
    update_a.effective_chat.is_forum = True
    await commands.bind_handler(update_a, context_a)

    # THEN Topic A is rejected with busy notice
    update_a.message.reply_text.assert_called_once()
    reply_a = update_a.message.reply_text.call_args[0][0]
    assert "Cannot switch target project while a turn is actively running or queued" in reply_a

    # AND DB state for Topic A is untouched
    topic_a = await db.get_topic(-1001, 42, db_path=tmp_db_path)
    assert topic_a is not None
    assert topic_a["workspace_path"] == str(home_anchor)
    assert topic_a["conversation_id"] == "conv-topic-a"
    assert topic_a["last_synced_step_index"] == 5

    # WHEN /bind marketing is invoked in idle Topic B
    update_b, context_b = make_mock_update(
        user_id=123,
        chat_id=-1001,
        thread_id=43,
        text="/bind marketing",
        args=["marketing"],
    )
    update_b.effective_chat.is_forum = True
    await commands.bind_handler(update_b, context_b)

    # THEN Topic B succeeds immediately
    update_b.message.reply_text.assert_called_once()
    reply_b = update_b.message.reply_text.call_args[0][0]
    assert "Bound Topic to Target Project" in reply_b
    assert "marketing" in reply_b

    # AND Topic B DB state is updated
    topic_b = await db.get_topic(-1001, 43, db_path=tmp_db_path)
    assert topic_b is not None
    assert topic_b["workspace_path"] == str(marketing_dir.resolve())
    assert topic_b["conversation_id"] is None
    assert topic_b["last_synced_step_index"] == 0

    # Phase 2: Topic A now has only a queued turn (not running in _active_tasks)
    test_queue._active_tasks.clear()
    assert test_queue.is_active(42, chat_id=-1001) is False

    q_a = _TopicQueueBuffer()
    await q_a.put(MagicMock(spec=QueuedTurn))
    test_queue._queues[(-1001, 42)] = q_a
    assert test_queue.queue_size(42, chat_id=-1001) == 1

    # WHEN /bind marketing is invoked in queued Topic A
    update_a_queued, context_a_queued = make_mock_update(
        user_id=123,
        chat_id=-1001,
        thread_id=42,
        text="/bind marketing",
        args=["marketing"],
    )
    update_a_queued.effective_chat.is_forum = True
    await commands.bind_handler(update_a_queued, context_a_queued)

    # THEN Topic A is again rejected with busy notice and DB is unchanged
    update_a_queued.message.reply_text.assert_called_once()
    reply_a_queued = update_a_queued.message.reply_text.call_args[0][0]
    assert (
        "Cannot switch target project while a turn is actively running or queued" in reply_a_queued
    )

    topic_a_still_unchanged = await db.get_topic(-1001, 42, db_path=tmp_db_path)
    assert topic_a_still_unchanged is not None
    assert topic_a_still_unchanged["workspace_path"] == str(home_anchor)
    assert topic_a_still_unchanged["conversation_id"] == "conv-topic-a"


setattr(
    test_bind_handler_mid_turn_queue_guard_per_topic_isolation_EDGE_BIND_02,
    "EDGE-BIND-02",
    True,
)


@pytest.mark.asyncio
async def test_bind_handler_flat_dm_trajectory_reset_preserves_model_effort_EDGE_BIND_03(
    tmp_db_path, tmp_path, monkeypatch
):
    """[EDGE-BIND-03]: Switching Target Project in Flat DM preserves active model and effort while resetting session trajectory.

    GIVEN an authorized 1-on-1 Flat DM (chat_id=303, thread_id=0) currently bound to PROJECT_DIR
    with model="claude-opus-4-6-thinking", effort="high", conversation_id="conv-flat-prior",
    and last_synced_step_index=15:
    WHEN the user sends /bind analytics,
    THEN db.bind_topic_workspace MUST update workspace_path to analytics,
    conversation_id MUST reset to None, last_synced_step_index MUST reset to 0,
    and model="claude-opus-4-6-thinking" and effort="high" (and reasoning_effort="high")
    MUST be preserved in state.db.
    """
    from src.intake import PendingDirectiveTracker

    user_home = tmp_path / "home"
    ws_root = user_home / "agy-workspaces"
    analytics_dir = ws_root / "analytics"
    analytics_dir.mkdir(parents=True, exist_ok=True)

    home_anchor = tmp_path / "default_anchor"
    home_anchor.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_anchor)
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    await db.init_db(tmp_db_path)

    # GIVEN 1-on-1 Flat DM (chat_id=303, thread_id=0)
    await db.save_topic(
        chat_id=303,
        thread_id=0,
        topic_name="General",
        workspace_path=str(home_anchor),
        conversation_id="conv-flat-prior",
        model="claude-opus-4-6-thinking",
        last_synced_step_index=15,
        effort="high",
        db_path=tmp_db_path,
    )
    PendingDirectiveTracker.set_pending(303, 0, "/test-directive")
    assert PendingDirectiveTracker.get_pending(303, 0) is not None

    topic_prior = await db.get_topic(303, 0, db_path=tmp_db_path)
    assert topic_prior is not None
    assert topic_prior["model"] == "claude-opus-4-6-thinking"
    assert topic_prior["effort"] == "high"
    assert topic_prior["conversation_id"] == "conv-flat-prior"
    assert topic_prior["last_synced_step_index"] == 15

    # WHEN user sends /bind analytics in Flat DM
    update_dm, context_dm = make_mock_update(
        user_id=123,
        chat_id=303,
        thread_id=0,
        text="/bind analytics",
        args=["analytics"],
    )
    update_dm.effective_chat.is_forum = False
    await commands.bind_handler(update_dm, context_dm)

    # THEN reply confirms binding and trajectory reset
    update_dm.message.reply_text.assert_called_once()
    confirm_text = update_dm.message.reply_text.call_args[0][0]
    assert "analytics" in confirm_text
    assert "Session trajectory has been reset" in confirm_text

    # AND in state.db, workspace_path is updated, conversation_id is reset to None, step index is 0
    # AND model and effort remain intact
    topic_after = await db.get_topic(303, 0, db_path=tmp_db_path)
    assert topic_after is not None
    assert topic_after["workspace_path"] == str(analytics_dir.resolve())
    assert topic_after["conversation_id"] is None
    assert topic_after["last_synced_step_index"] == 0
    assert topic_after["model"] == "claude-opus-4-6-thinking"
    assert topic_after["effort"] == "high"

    # AND PendingDirectiveTracker is cleared
    assert PendingDirectiveTracker.get_pending(303, 0) is None

    # ALSO test variant with model="flash" and effort="high"
    await db.save_topic(
        chat_id=304,
        thread_id=0,
        topic_name="General",
        workspace_path=str(home_anchor),
        conversation_id="conv-flat-flash",
        model="flash",
        last_synced_step_index=7,
        effort="high",
        db_path=tmp_db_path,
    )
    update_dm2, context_dm2 = make_mock_update(
        user_id=123,
        chat_id=304,
        thread_id=0,
        text="/bind analytics",
        args=["analytics"],
    )
    update_dm2.effective_chat.is_forum = False
    await commands.bind_handler(update_dm2, context_dm2)

    topic_after2 = await db.get_topic(304, 0, db_path=tmp_db_path)
    assert topic_after2 is not None
    assert topic_after2["workspace_path"] == str(analytics_dir.resolve())
    assert topic_after2["conversation_id"] is None
    assert topic_after2["last_synced_step_index"] == 0
    assert topic_after2["model"] == "flash"
    assert topic_after2["effort"] == "high"


setattr(
    test_bind_handler_flat_dm_trajectory_reset_preserves_model_effort_EDGE_BIND_03,
    "EDGE-BIND-03",
    True,
)


@pytest.mark.asyncio
async def test_scenario_bind_03_flat_dm_binding_isolation(tmp_db_path, tmp_path, monkeypatch):
    """[BIND-03] 1-on-1 Flat DM /bind isolates Target Project per user chat_id without affecting other users or topics."""
    from src.intake import PendingDirectiveTracker

    user_home = tmp_path / "home"
    ws_root = user_home / "agy-workspaces"
    mobile_dir = ws_root / "mobile"
    mobile_dir.mkdir(parents=True, exist_ok=True)
    beta_dir = ws_root / "beta"
    beta_dir.mkdir(parents=True, exist_ok=True)

    home_anchor = tmp_path / "default_anchor"
    home_anchor.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_anchor)
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {101, 202})
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    await db.init_db(tmp_db_path)

    # Pre-populate Supergroup Forum Topic (-1001, 42)
    await db.save_topic(
        chat_id=-1001,
        thread_id=42,
        topic_name="Supergroup Topic",
        workspace_path=str(home_anchor),
        conversation_id="conv-sg-42",
        model="gemini-3.8-flash",
        last_synced_step_index=4,
        effort="medium",
        db_path=tmp_db_path,
    )

    # Pre-populate User 101 Flat DM (101, 0)
    await db.save_topic(
        chat_id=101,
        thread_id=0,
        topic_name="General",
        workspace_path=str(home_anchor),
        conversation_id="conv-user-101",
        model="gemini-3.8-flash",
        last_synced_step_index=5,
        effort="high",
        db_path=tmp_db_path,
    )
    PendingDirectiveTracker.set_pending(101, 0, "/test")

    # Pre-populate User 202 Flat DM (202, 0)
    await db.save_topic(
        chat_id=202,
        thread_id=0,
        topic_name="General",
        workspace_path=str(home_anchor),
        conversation_id="conv-user-202",
        model="claude-sonnet-4-6",
        last_synced_step_index=8,
        effort="medium",
        db_path=tmp_db_path,
    )
    PendingDirectiveTracker.set_pending(202, 0, "/review")

    # 1. User 101 invokes /bind mobile in 1-on-1 Flat DM
    update_101, context_101 = make_mock_update(
        user_id=101,
        chat_id=101,
        thread_id=0,
        text="/bind mobile",
        args=["mobile"],
    )
    update_101.effective_chat.type = "private"
    update_101.effective_chat.is_forum = False
    context_101.bot_data = {"has_topics_enabled": True}

    await commands.bind_handler(update_101, context_101)

    update_101.message.reply_text.assert_called_once()
    reply_101 = update_101.message.reply_text.call_args[0][0]
    assert "mobile" in reply_101
    assert "Bound Topic to Target Project" in reply_101 or "Bound" in reply_101

    # Verify User 101 record updated and session reset
    t101 = await db.get_topic(101, 0, db_path=tmp_db_path)
    assert t101 is not None
    assert t101["workspace_path"] == str(mobile_dir.resolve())
    assert t101["conversation_id"] is None
    assert t101["last_synced_step_index"] == 0
    assert t101["model"] == "gemini-3.8-flash"
    assert t101["effort"] == "high"
    assert PendingDirectiveTracker.get_pending(101, 0) is None

    # Verify User 202 record completely untouched
    t202 = await db.get_topic(202, 0, db_path=tmp_db_path)
    assert t202 is not None
    assert t202["workspace_path"] == str(home_anchor)
    assert t202["conversation_id"] == "conv-user-202"
    assert t202["last_synced_step_index"] == 8
    assert t202["model"] == "claude-sonnet-4-6"
    assert t202["effort"] == "medium"
    assert PendingDirectiveTracker.get_pending(202, 0) == "/review"

    # Verify Supergroup Topic (-1001, 42) completely untouched
    tsg = await db.get_topic(-1001, 42, db_path=tmp_db_path)
    assert tsg is not None
    assert tsg["workspace_path"] == str(home_anchor)
    assert tsg["conversation_id"] == "conv-sg-42"
    assert tsg["last_synced_step_index"] == 4

    # 2. User 202 invokes /bind beta in 1-on-1 Flat DM
    update_202, context_202 = make_mock_update(
        user_id=202,
        chat_id=202,
        thread_id=0,
        text="/bind beta",
        args=["beta"],
    )
    update_202.effective_chat.type = "private"
    update_202.effective_chat.is_forum = False
    context_202.bot_data = {"has_topics_enabled": True}

    await commands.bind_handler(update_202, context_202)

    update_202.message.reply_text.assert_called_once()
    reply_202 = update_202.message.reply_text.call_args[0][0]
    assert "beta" in reply_202

    # Verify User 202 record updated independently
    t202_after = await db.get_topic(202, 0, db_path=tmp_db_path)
    assert t202_after is not None
    assert t202_after["workspace_path"] == str(beta_dir.resolve())
    assert t202_after["conversation_id"] is None
    assert t202_after["last_synced_step_index"] == 0
    assert t202_after["model"] == "claude-sonnet-4-6"
    assert t202_after["effort"] == "medium"
    assert PendingDirectiveTracker.get_pending(202, 0) is None

    # Verify User 101 still isolated and unchanged by user 202's binding
    t101_after = await db.get_topic(101, 0, db_path=tmp_db_path)
    assert t101_after is not None
    assert t101_after["workspace_path"] == str(mobile_dir.resolve())
    assert t101_after["conversation_id"] is None
    assert t101_after["last_synced_step_index"] == 0


setattr(test_scenario_bind_03_flat_dm_binding_isolation, "BIND-03", True)


@pytest.mark.asyncio
async def test_scenario_edge_bind_01_idempotent_rebind_preserves_conversation(
    tmp_db_path, tmp_path, monkeypatch
):
    """[EDGE-BIND-01] Re-binding to the already active resolved Target Project is an idempotent no-op preserving conversation_id."""
    user_home = tmp_path / "home"
    ws_root = user_home / "agy-workspaces"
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

    # 1. Supergroup Topic (-1001, 42) bound to backend with active conversation_id
    await db.save_topic(
        chat_id=-1001,
        thread_id=42,
        topic_name="Backend Systems",
        workspace_path=str(backend_dir.resolve()),
        conversation_id="conv-live-123",
        model="claude-sonnet-4-6",
        last_synced_step_index=12,
        effort="high",
        db_path=tmp_db_path,
    )

    # WHEN user invokes /bind with full path
    update_full, context_full = make_mock_update(
        user_id=123,
        chat_id=-1001,
        thread_id=42,
        text=f"/bind {backend_dir.resolve()}",
        args=[str(backend_dir.resolve())],
    )
    await commands.bind_handler(update_full, context_full)

    update_full.message.reply_text.assert_called_once()
    reply_full = update_full.message.reply_text.call_args[0][0]
    assert "already bound to Target Project" in reply_full
    assert "backend" in reply_full

    topic_after = await db.get_topic(-1001, 42, db_path=tmp_db_path)
    assert topic_after is not None
    assert topic_after["conversation_id"] == "conv-live-123"
    assert topic_after["last_synced_step_index"] == 12
    assert topic_after["workspace_path"] == str(backend_dir.resolve())
    assert topic_after["model"] == "claude-sonnet-4-6"
    assert topic_after["effort"] == "high"

    # WHEN user invokes /bind with shorthand name
    update_short, context_short = make_mock_update(
        user_id=123,
        chat_id=-1001,
        thread_id=42,
        text="/bind backend",
        args=["backend"],
    )
    await commands.bind_handler(update_short, context_short)

    update_short.message.reply_text.assert_called_once()
    reply_short = update_short.message.reply_text.call_args[0][0]
    assert "already bound to Target Project" in reply_short

    topic_after_short = await db.get_topic(-1001, 42, db_path=tmp_db_path)
    assert topic_after_short is not None
    assert topic_after_short["conversation_id"] == "conv-live-123"
    assert topic_after_short["last_synced_step_index"] == 12

    # WHEN user invokes /bind with tilde and trailing slash
    update_tilde, context_tilde = make_mock_update(
        user_id=123,
        chat_id=-1001,
        thread_id=42,
        text="/bind ~/agy-workspaces/backend/",
        args=["~/agy-workspaces/backend/"],
    )
    await commands.bind_handler(update_tilde, context_tilde)

    update_tilde.message.reply_text.assert_called_once()
    reply_tilde = update_tilde.message.reply_text.call_args[0][0]
    assert "already bound to Target Project" in reply_tilde

    topic_after_tilde = await db.get_topic(-1001, 42, db_path=tmp_db_path)
    assert topic_after_tilde is not None
    assert topic_after_tilde["conversation_id"] == "conv-live-123"
    assert topic_after_tilde["last_synced_step_index"] == 12

    # 2. Flat DM idempotent re-bind: chat_id=101, thread_id=0
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123, 101})
    await db.save_topic(
        chat_id=101,
        thread_id=0,
        topic_name="General",
        workspace_path=str(backend_dir.resolve()),
        conversation_id="conv-dm-live-456",
        model="gemini-3.8-flash",
        last_synced_step_index=7,
        effort="medium",
        db_path=tmp_db_path,
    )

    update_dm, context_dm = make_mock_update(
        user_id=101,
        chat_id=101,
        thread_id=0,
        text="/bind backend",
        args=["backend"],
    )
    update_dm.effective_chat.type = "private"
    update_dm.effective_chat.is_forum = False

    await commands.bind_handler(update_dm, context_dm)

    update_dm.message.reply_text.assert_called_once()
    reply_dm = update_dm.message.reply_text.call_args[0][0]
    assert "already bound to Target Project" in reply_dm
    assert "backend" in reply_dm

    dm_after = await db.get_topic(101, 0, db_path=tmp_db_path)
    assert dm_after is not None
    assert dm_after["conversation_id"] == "conv-dm-live-456"
    assert dm_after["last_synced_step_index"] == 7
    assert dm_after["workspace_path"] == str(backend_dir.resolve())


setattr(test_scenario_edge_bind_01_idempotent_rebind_preserves_conversation, "EDGE-BIND-01", True)


@pytest.mark.asyncio
async def test_scenario_err_bind_03_queued_turn_blocks_bind(tmp_db_path, tmp_path, monkeypatch):
    """[ERR-BIND-03] Queued Turn in Topic Queue blocks /bind even before subprocess execution starts."""
    import time
    from src.intake import IngestedPrompt
    from src.tasks import QueuedTurn, TopicQueue

    user_home = tmp_path / "home"
    ws_root = user_home / "agy-workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)
    marketing_dir = ws_root / "marketing"
    marketing_dir.mkdir(parents=True, exist_ok=True)
    new_proj_dir = ws_root / "new-proj"
    assert not new_proj_dir.exists()

    home_anchor = tmp_path / "default_anchor"
    home_anchor.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_anchor)
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    await db.init_db(tmp_db_path)

    # Topic (-1001, 42) initially bound to home_anchor with active conversation coordinates
    await db.save_topic(
        chat_id=-1001,
        thread_id=42,
        topic_name="Marketing Operations",
        workspace_path=str(home_anchor),
        conversation_id="conv-pre-existing-42",
        model="gemini-3.8-flash",
        last_synced_step_index=5,
        effort="high",
        db_path=tmp_db_path,
    )

    # 1. GIVEN Topic (-1001, 42) where topic_queue.is_active is False but queue_size == 1
    # WHEN authorized user sends /bind marketing in Topic 42
    update_mkt, context_mkt = make_mock_update(
        user_id=123,
        chat_id=-1001,
        thread_id=42,
        text="/bind marketing",
        args=["marketing"],
    )

    with (
        patch.object(commands.topic_queue, "is_active", return_value=False) as mock_active_mkt,
        patch.object(commands.topic_queue, "queue_size", return_value=1) as mock_qsize_mkt,
    ):
        await commands.bind_handler(update_mkt, context_mkt)
        mock_active_mkt.assert_called_with(42, chat_id=-1001)
        mock_qsize_mkt.assert_called_with(42, chat_id=-1001)

    # THEN rejected with busy notice
    update_mkt.message.reply_text.assert_called_once()
    reply_mkt = update_mkt.message.reply_text.call_args[0][0]
    assert (
        "Cannot switch target project while a turn is actively running or queued in this topic"
        in reply_mkt
    )

    # AND state.db is NOT modified (conversation_id and workspace_path preserved)
    topic_after_mkt = await db.get_topic(-1001, 42, db_path=tmp_db_path)
    assert topic_after_mkt is not None
    assert topic_after_mkt["workspace_path"] == str(home_anchor)
    assert topic_after_mkt["conversation_id"] == "conv-pre-existing-42"
    assert topic_after_mkt["last_synced_step_index"] == 5

    # 2. WHEN authorized user sends /bind new-proj --create in Topic 42
    update_create, context_create = make_mock_update(
        user_id=123,
        chat_id=-1001,
        thread_id=42,
        text="/bind new-proj --create",
        args=["new-proj", "--create"],
    )

    with (
        patch.object(commands.topic_queue, "is_active", return_value=False) as mock_active_create,
        patch.object(commands.topic_queue, "queue_size", return_value=1) as mock_qsize_create,
    ):
        await commands.bind_handler(update_create, context_create)
        mock_active_create.assert_called_with(42, chat_id=-1001)
        mock_qsize_create.assert_called_with(42, chat_id=-1001)

    # THEN rejected with busy notice
    update_create.message.reply_text.assert_called_once()
    reply_create = update_create.message.reply_text.call_args[0][0]
    assert (
        "Cannot switch target project while a turn is actively running or queued in this topic"
        in reply_create
    )

    # AND directory MUST NOT be created on disk
    assert not new_proj_dir.exists()

    # AND state.db remains untouched
    topic_after_create = await db.get_topic(-1001, 42, db_path=tmp_db_path)
    assert topic_after_create is not None
    assert topic_after_create["workspace_path"] == str(home_anchor)
    assert topic_after_create["conversation_id"] == "conv-pre-existing-42"
    assert topic_after_create["last_synced_step_index"] == 5

    # 3. Integrated verification with real TopicQueue instance with queued turn prior to execution
    real_queue = TopicQueue(max_concurrent=1)
    prompt = IngestedPrompt(
        chat_id=-1001,
        thread_id=42,
        user_message_id=555,
        prompt="enqueued turn waiting on semaphore",
        files=(),
    )
    turn = QueuedTurn(prompt=prompt, enqueued_at=time.time(), initial_position=1)
    q = real_queue._get_or_create_queue((-1001, 42))
    await q.put(turn)

    assert real_queue.is_active(42, chat_id=-1001) is False
    assert real_queue.queue_size(42, chat_id=-1001) == 1

    monkeypatch.setattr(commands, "topic_queue", real_queue)

    update_real, context_real = make_mock_update(
        user_id=123,
        chat_id=-1001,
        thread_id=42,
        text="/bind marketing",
        args=["marketing"],
    )
    await commands.bind_handler(update_real, context_real)

    update_real.message.reply_text.assert_called_once()
    reply_real = update_real.message.reply_text.call_args[0][0]
    assert (
        "Cannot switch target project while a turn is actively running or queued in this topic"
        in reply_real
    )

    # Verify queue remains untouched
    assert real_queue.queue_size(42, chat_id=-1001) == 1
    assert real_queue.is_active(42, chat_id=-1001) is False

    # Verify state.db remains untouched
    topic_after_real = await db.get_topic(-1001, 42, db_path=tmp_db_path)
    assert topic_after_real is not None
    assert topic_after_real["workspace_path"] == str(home_anchor)
    assert topic_after_real["conversation_id"] == "conv-pre-existing-42"


setattr(test_scenario_err_bind_03_queued_turn_blocks_bind, "ERR-BIND-03", True)
setattr(test_scenario_err_bind_03_queued_turn_blocks_bind, "ERR_BIND_03", True)


@pytest.mark.asyncio
async def test_scenario_gate_01_missing_contained_dir_pauses_behind_confirmation_gate(
    tmp_db_path, tmp_path, monkeypatch
):
    """[GATE-01] Missing contained directory pauses behind Confirmation Gate without creating filesystem folders."""
    from src.workspace import PendingBindTracker

    user_home = tmp_path / "home"
    ws_root = user_home / "agy-workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)
    new_campaign_dir = ws_root / "new-campaign"
    assert not new_campaign_dir.exists()

    home_anchor = tmp_path / "default_anchor"
    home_anchor.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_anchor)
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    await db.init_db(tmp_db_path)

    # Initial topic state in Topic (chat_id=-1001, thread_id=55)
    await db.save_topic(
        chat_id=-1001,
        thread_id=55,
        topic_name="Campaign Topic",
        workspace_path=str(home_anchor),
        conversation_id="conv-initial-55",
        model="claude-sonnet-4-6",
        last_synced_step_index=2,
        db_path=tmp_db_path,
    )

    # Authorized user 123 invokes /bind new-campaign
    update, context = make_mock_update(
        user_id=123,
        chat_id=-1001,
        thread_id=55,
        text="/bind new-campaign",
        args=["new-campaign"],
    )

    await commands.bind_handler(update, context)

    # THEN ${WORKSPACE_ROOT}/new-campaign MUST NOT be created on disk
    assert not new_campaign_dir.exists()

    # AND state.db MUST NOT be mutated
    topic_after = await db.get_topic(-1001, 55, db_path=tmp_db_path)
    assert topic_after is not None
    assert topic_after["workspace_path"] == str(home_anchor)
    assert topic_after["conversation_id"] == "conv-initial-55"
    assert topic_after["last_synced_step_index"] == 2

    # AND safe_reply MUST deliver a Confirmation Gate message naming the resolved target path
    # with inline buttons [📁 Buat Folder & Bind] (bind_confirm:<token>) and [❌ Batal] (bind_cancel:<token>)
    update.message.reply_text.assert_called_once()
    reply_text = update.message.reply_text.call_args[0][0]
    kwargs = update.message.reply_text.call_args[1]
    assert str(new_campaign_dir.resolve()) in reply_text

    reply_markup = kwargs.get("reply_markup")
    assert reply_markup is not None
    assert isinstance(reply_markup, InlineKeyboardMarkup)
    assert len(reply_markup.inline_keyboard) >= 1
    buttons = reply_markup.inline_keyboard[0]
    confirm_btn = next((b for b in buttons if "Buat Folder" in b.text or "📁" in b.text), None)
    cancel_btn = next((b for b in buttons if "Batal" in b.text or "❌" in b.text), None)
    assert confirm_btn is not None
    assert cancel_btn is not None

    assert confirm_btn.callback_data.startswith("bind_confirm:")
    assert cancel_btn.callback_data.startswith("bind_cancel:")

    # Each button callback_data at most 64 bytes UTF-8
    assert len(confirm_btn.callback_data.encode("utf-8")) <= 64
    assert len(cancel_btn.callback_data.encode("utf-8")) <= 64

    token = confirm_btn.callback_data.split(":", 1)[1]
    assert cancel_btn.callback_data.split(":", 1)[1] == token

    # AND PendingBindTracker MUST record (chat_id=-1001, thread_id=55, user_id=123, target_path)
    pending_req = PendingBindTracker.get(token)
    assert pending_req is not None
    assert pending_req.chat_id == -1001
    assert pending_req.thread_id == 55
    assert pending_req.user_id == 123
    assert pending_req.target_path == new_campaign_dir.resolve()


setattr(
    test_scenario_gate_01_missing_contained_dir_pauses_behind_confirmation_gate, "GATE-01", True
)


@pytest.mark.asyncio
async def test_scenario_gate_02_confirming_confirmation_gate_creates_dir_and_binds_topic(
    tmp_db_path, tmp_path, monkeypatch
):
    """[GATE-02] Confirming Confirmation Gate creates directory, binds Topic, and resets Session coordinates."""
    import stat
    from src.workspace import PendingBindTracker

    user_home = tmp_path / "home"
    ws_root = user_home / "agy-workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)
    new_campaign_dir = ws_root / "new-campaign"
    assert not new_campaign_dir.exists()

    home_anchor = tmp_path / "default_anchor"
    home_anchor.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_anchor)
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    await db.init_db(tmp_db_path)

    # GIVEN Topic 55 previously bound to PROJECT_DIR with conversation_id="conv-old"
    await db.save_topic(
        chat_id=-1001,
        thread_id=55,
        topic_name="Campaign Topic",
        workspace_path=str(home_anchor),
        conversation_id="conv-old",
        model="claude-sonnet-4-6",
        last_synced_step_index=3,
        db_path=tmp_db_path,
    )

    # Active PendingBindRequest for (chat_id=-1001, thread_id=55, user_id=123, target_path=${WORKSPACE_ROOT}/new-campaign)
    req = PendingBindTracker.register(
        chat_id=-1001,
        thread_id=55,
        user_id=123,
        target_path=new_campaign_dir.resolve(),
    )

    # WHEN user 123 taps [📁 Buat Folder & Bind] in Topic 55 while no Turn is active or queued
    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=-1001)
    query = MagicMock()
    query.data = f"bind_confirm:{req.token}"
    query.message = MagicMock(spec=Message)
    query.message.message_thread_id = 55
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock()
    update.callback_query = query
    context = MagicMock()

    await commands.bind_callback_handler(update, context)

    # THEN ${WORKSPACE_ROOT}/new-campaign MUST be created on disk with mode 0755
    assert new_campaign_dir.exists()
    assert new_campaign_dir.is_dir()
    mode = stat.S_IMODE(new_campaign_dir.stat().st_mode)
    assert oct(mode) == oct(0o755)

    # AND Topic 55 in state.db MUST update workspace_path to ${WORKSPACE_ROOT}/new-campaign
    # with conversation_id=None and last_synced_step_index=0
    topic_after = await db.get_topic(-1001, 55, db_path=tmp_db_path)
    assert topic_after is not None
    assert topic_after["workspace_path"] == str(new_campaign_dir.resolve())
    assert topic_after["conversation_id"] is None
    assert topic_after["last_synced_step_index"] == 0

    # AND the confirmation message MUST be updated via query.edit_message_text confirming the new binding
    query.edit_message_text.assert_called_once()
    edited_text = query.edit_message_text.call_args[0][0]
    assert "new-campaign" in edited_text
    assert str(new_campaign_dir.resolve()) in edited_text
    query.answer.assert_called()


setattr(
    test_scenario_gate_02_confirming_confirmation_gate_creates_dir_and_binds_topic, "GATE-02", True
)


@pytest.mark.asyncio
async def test_scenario_err_bind_01_unauthorized_and_root_barrier(
    tmp_db_path, tmp_path, monkeypatch
):
    """[ERR-BIND-01] Unauthorized user or Forum Supergroup Threaded Root /bind invocations are rejected."""
    user_home = tmp_path / "home"
    ws_root = user_home / "agy-workspaces"
    home_anchor = tmp_path / "default_anchor"
    marketing_dir = ws_root / "marketing"
    home_anchor.mkdir(parents=True, exist_ok=True)
    ws_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_anchor)
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    await db.init_db(tmp_db_path)

    # 1. Unauthorized user (user_id=99999) invoking /bind marketing
    update_unauth_arg, context_unauth_arg = make_mock_update(
        user_id=99999,
        chat_id=-1001,
        thread_id=42,
        text="/bind marketing",
        args=["marketing"],
    )
    await commands.bind_handler(update_unauth_arg, context_unauth_arg)
    update_unauth_arg.message.reply_text.assert_not_called()
    assert await db.get_topic(-1001, 42, db_path=tmp_db_path) is None
    assert not marketing_dir.exists()

    # 2. Unauthorized user invoking bare /bind
    update_unauth_bare, context_unauth_bare = make_mock_update(
        user_id=99999,
        chat_id=-1001,
        thread_id=42,
        text="/bind",
        args=[],
    )
    await commands.bind_handler(update_unauth_bare, context_unauth_bare)
    update_unauth_bare.message.reply_text.assert_not_called()
    assert await db.get_topic(-1001, 42, db_path=tmp_db_path) is None

    # 3. Authorized user in Forum Supergroup Threaded Root (chat.is_forum=True, thread_id=0) invoking /bind marketing
    update_root_arg, context_root_arg = make_mock_update(
        user_id=123,
        chat_id=-1001,
        thread_id=0,
        text="/bind marketing",
        args=["marketing"],
    )
    update_root_arg.effective_chat.type = "supergroup"
    update_root_arg.effective_chat.is_forum = True
    await commands.bind_handler(update_root_arg, context_root_arg)

    update_root_arg.message.reply_text.assert_called_once()
    reply_root_arg = update_root_arg.message.reply_text.call_args[0][0]
    assert "Topic tab" in reply_root_arg or "Topic" in reply_root_arg
    assert "/new" in reply_root_arg
    assert await db.get_topic(-1001, 0, db_path=tmp_db_path) is None
    assert not marketing_dir.exists()

    # 4. Authorized user in Forum Supergroup Threaded Root (message_thread_id is None) invoking bare /bind
    update_root_bare, context_root_bare = make_mock_update(
        user_id=123,
        chat_id=-1001,
        thread_id=0,
        text="/bind",
        args=[],
    )
    update_root_bare.message.message_thread_id = None
    update_root_bare.effective_chat.type = "supergroup"
    update_root_bare.effective_chat.is_forum = True
    await commands.bind_handler(update_root_bare, context_root_bare)

    update_root_bare.message.reply_text.assert_called_once()
    reply_root_bare = update_root_bare.message.reply_text.call_args[0][0]
    assert "Topic tab" in reply_root_bare or "Topic" in reply_root_bare
    assert "/new" in reply_root_bare
    assert await db.get_topic(-1001, 0, db_path=tmp_db_path) is None


setattr(test_scenario_err_bind_01_unauthorized_and_root_barrier, "ERR-BIND-01", True)
setattr(test_scenario_err_bind_01_unauthorized_and_root_barrier, "ERR_BIND_01", True)


@pytest.mark.asyncio
async def test_scenario_err_bind_02_lock_single_project_and_malformed_arguments(
    tmp_db_path, tmp_path, monkeypatch
):
    """[ERR-BIND-02] LOCK_SINGLE_PROJECT=true and malformed /bind CLI arguments fail closed."""
    user_home = tmp_path / "home"
    ws_root = user_home / "agy-workspaces"
    home_anchor = tmp_path / "default_anchor"
    marketing_dir = ws_root / "marketing"
    home_anchor.mkdir(parents=True, exist_ok=True)
    ws_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_anchor)
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    # 1. LOCK_SINGLE_PROJECT=True with /bind marketing
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", True)
    update_lock_arg, context_lock_arg = make_mock_update(
        user_id=123,
        chat_id=-1001,
        thread_id=42,
        text="/bind marketing",
        args=["marketing"],
    )
    await commands.bind_handler(update_lock_arg, context_lock_arg)
    update_lock_arg.message.reply_text.assert_called_once()
    reply_lock_arg = update_lock_arg.message.reply_text.call_args[0][0]
    assert "Single-Project" in reply_lock_arg
    assert config.PROJECT_DIR.name in reply_lock_arg or str(home_anchor) in reply_lock_arg
    assert await db.get_topic(-1001, 42, db_path=tmp_db_path) is None
    assert not marketing_dir.exists()

    # 2. LOCK_SINGLE_PROJECT=True with bare /bind
    update_lock_bare, context_lock_bare = make_mock_update(
        user_id=123,
        chat_id=-1001,
        thread_id=42,
        text="/bind",
        args=[],
    )
    await commands.bind_handler(update_lock_bare, context_lock_bare)
    update_lock_bare.message.reply_text.assert_called_once()
    reply_lock_bare = update_lock_bare.message.reply_text.call_args[0][0]
    assert "Single-Project" in reply_lock_bare
    assert await db.get_topic(-1001, 42, db_path=tmp_db_path) is None

    # 3. LOCK_SINGLE_PROJECT=False with malformed arguments
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    malformed_cases = [
        ("/bind --create", ["--create"]),
        ("/bind --unknown foo", ["--unknown", "foo"]),
        ('/bind "unclosed quote', ['"unclosed', "quote"]),
        ("/bind foo bar", ["foo", "bar"]),
        ('/bind ""', ['""']),
        ('/bind "   "', ['"   "']),
        ("/bind", [""]),
        ("/bind", ["   "]),
    ]

    for raw_cmd, cmd_args in malformed_cases:
        update_bad, context_bad = make_mock_update(
            user_id=123,
            chat_id=-1001,
            thread_id=42,
            text=raw_cmd,
            args=cmd_args,
        )
        await commands.bind_handler(update_bad, context_bad)
        update_bad.message.reply_text.assert_called_once()
        reply_bad = update_bad.message.reply_text.call_args[0][0]
        assert "Invalid `/bind` Syntax" in reply_bad, (
            f"Failed on case {raw_cmd!r} with args {cmd_args!r}: expected syntax error, got: {reply_bad!r}"
        )
        assert "Active Target Project" not in reply_bad
        assert await db.get_topic(-1001, 42, db_path=tmp_db_path) is None
        assert not (ws_root / "foo").exists()
        assert not (ws_root / "--create").exists()
        assert not (ws_root / "--unknown").exists()


setattr(test_scenario_err_bind_02_lock_single_project_and_malformed_arguments, "ERR-BIND-02", True)
setattr(test_scenario_err_bind_02_lock_single_project_and_malformed_arguments, "ERR_BIND_02", True)


@pytest.mark.asyncio
async def test_scenario_gate_03_explicit_create_flag_provisions_dir_and_binds_one_step(
    tmp_db_path, tmp_path, monkeypatch
):
    """[GATE-03] Explicit --create flag provisions missing contained directory and binds in one step."""
    import os
    import stat
    from src.workspace import PendingBindTracker

    user_home = tmp_path / "home"
    ws_root = user_home / "agy-workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)

    home_anchor = tmp_path / "default_anchor"
    home_anchor.mkdir(parents=True, exist_ok=True)

    brand_new_dir = ws_root / "brand-new"
    micro_dir = ws_root / "team" / "micro"
    nested_proj_dir = ws_root / "nested proj"
    another_proj_dir = ws_root / "another proj"

    assert not brand_new_dir.exists()
    assert not micro_dir.exists()
    assert not nested_proj_dir.exists()
    assert not another_proj_dir.exists()

    monkeypatch.setattr(config, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_anchor)
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    await db.init_db(tmp_db_path)

    old_umask = os.umask(0o027)
    try:
        for tid, tname in [(60, "Topic 60"), (61, "Topic 61"), (62, "Topic 62"), (63, "Topic 63")]:
            await db.save_topic(
                chat_id=-1001,
                thread_id=tid,
                topic_name=tname,
                workspace_path=str(home_anchor),
                conversation_id=f"conv-{tid}",
                model="gemini-2.5-flash",
                last_synced_step_index=5,
                db_path=tmp_db_path,
            )

        # 1. /bind brand-new --create in Topic 60 (path then flag)
        update_60, context_60 = make_mock_update(
            user_id=123,
            chat_id=-1001,
            thread_id=60,
            text="/bind brand-new --create",
            args=["brand-new", "--create"],
        )
        await commands.bind_handler(update_60, context_60)

        # 2. /bind --create team/micro in Topic 61 (flag then path)
        update_61, context_61 = make_mock_update(
            user_id=123,
            chat_id=-1001,
            thread_id=61,
            text="/bind --create team/micro",
            args=["--create", "team/micro"],
        )
        await commands.bind_handler(update_61, context_61)

        # 3. /bind "nested proj" --create in Topic 62 (quoted path then flag)
        update_62, context_62 = make_mock_update(
            user_id=123,
            chat_id=-1001,
            thread_id=62,
            text='/bind "nested proj" --create',
            args=['"nested proj"', "--create"],
        )
        await commands.bind_handler(update_62, context_62)

        # 4. /bind --create "another proj" in Topic 63 (flag then quoted path)
        update_63, context_63 = make_mock_update(
            user_id=123,
            chat_id=-1001,
            thread_id=63,
            text='/bind --create "another proj"',
            args=["--create", '"another proj"'],
        )
        await commands.bind_handler(update_63, context_63)

        cases = [
            (60, update_60, brand_new_dir, "brand-new"),
            (61, update_61, micro_dir, "micro"),
            (62, update_62, nested_proj_dir, "nested proj"),
            (63, update_63, another_proj_dir, "another proj"),
        ]

        for tid, update_mock, expected_dir, expected_name in cases:
            # Directory created on disk with mode 0755
            assert expected_dir.exists()
            assert expected_dir.is_dir()
            mode = stat.S_IMODE(expected_dir.stat().st_mode)
            assert oct(mode) == oct(0o755)

            # Reply confirms binding without presenting Confirmation Gate inline buttons
            update_mock.message.reply_text.assert_called_once()
            reply_text = update_mock.message.reply_text.call_args[0][0]
            kwargs = update_mock.message.reply_text.call_args[1]
            assert "Bound Topic to Target Project" in reply_text
            assert expected_name in reply_text
            assert str(expected_dir.resolve()) in reply_text
            reply_markup = kwargs.get("reply_markup")
            assert reply_markup is None

            # state.db updated with workspace_path and reset coordinates
            topic = await db.get_topic(-1001, tid, db_path=tmp_db_path)
            assert topic is not None
            assert topic["workspace_path"] == str(expected_dir.resolve())
            assert topic["conversation_id"] is None
            assert topic["last_synced_step_index"] == 0
            assert PendingBindTracker.get_pending(-1001, tid) is None

        # Containment violation: /bind ../outside --create is rejected
        update_escape, context_escape = make_mock_update(
            user_id=123,
            chat_id=-1001,
            thread_id=60,
            text="/bind ../outside --create",
            args=["../outside", "--create"],
        )
        await commands.bind_handler(update_escape, context_escape)
        update_escape.message.reply_text.assert_called_once()
        reply_escape = update_escape.message.reply_text.call_args[0][0]
        assert "Workspace binding rejected" in reply_escape
        assert not (ws_root.parent / "outside").exists()

        # OSError handling during mkdir: leaves state.db untouched
        failing_dir = ws_root / "fail-dir"
        update_fail, context_fail = make_mock_update(
            user_id=123,
            chat_id=-1001,
            thread_id=60,
            text="/bind fail-dir --create",
            args=["fail-dir", "--create"],
        )
        with patch("pathlib.Path.mkdir", side_effect=PermissionError("Permission denied")):
            await commands.bind_handler(update_fail, context_fail)
        update_fail.message.reply_text.assert_called_once()
        reply_fail = update_fail.message.reply_text.call_args[0][0]
        assert "Failed to create directory" in reply_fail
        assert not failing_dir.exists()
    finally:
        os.umask(old_umask)


setattr(
    test_scenario_gate_03_explicit_create_flag_provisions_dir_and_binds_one_step, "GATE-03", True
)
setattr(
    test_scenario_gate_03_explicit_create_flag_provisions_dir_and_binds_one_step, "GATE_03", True
)


@pytest.mark.asyncio
async def test_scenario_edge_gate_01_cancel_button_dismisses_confirmation_gate_cleanly(
    tmp_db_path, tmp_path, monkeypatch
):
    """[EDGE-GATE-01] Cancel button dismisses Confirmation Gate cleanly without filesystem or DB mutation."""
    from src.workspace import PendingBindTracker

    user_home = tmp_path / "home"
    ws_root = user_home / "agy-workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)
    typo_dir = ws_root / "typo-dir"
    assert not typo_dir.exists()

    home_anchor = tmp_path / "default_anchor"
    home_anchor.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_anchor)
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=-1001,
        thread_id=55,
        topic_name="Original Topic",
        workspace_path=str(home_anchor),
        conversation_id="conv-orig-55",
        model="claude-sonnet-4-6",
        last_synced_step_index=2,
        db_path=tmp_db_path,
    )

    pending_req = PendingBindTracker.register(
        chat_id=-1001,
        thread_id=55,
        user_id=123,
        target_path=typo_dir.resolve(),
    )
    token = pending_req.token
    assert PendingBindTracker.get(token) is not None

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=-1001)
    query = MagicMock()
    query.data = f"bind_cancel:{token}"
    query.message = MagicMock(spec=Message)
    query.message.message_thread_id = 55
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock()
    update.callback_query = query
    context = MagicMock()

    await commands.bind_callback_handler(update, context)

    # THEN the pending token MUST be removed from PendingBindTracker
    assert PendingBindTracker.get(token) is None

    # AND ${WORKSPACE_ROOT}/typo-dir MUST NOT exist on disk
    assert not typo_dir.exists()

    # AND state.db MUST remain unchanged
    topic_after = await db.get_topic(-1001, 55, db_path=tmp_db_path)
    assert topic_after is not None
    assert topic_after["workspace_path"] == str(home_anchor)
    assert topic_after["conversation_id"] == "conv-orig-55"
    assert topic_after["last_synced_step_index"] == 2

    # AND the Confirmation Gate message MUST be edited to indicate cancellation
    query.edit_message_text.assert_called_once()
    edited_text = query.edit_message_text.call_args[0][0]
    assert "dibatalkan" in edited_text.lower()
    query.answer.assert_called_once()

    # Second click on already consumed/cancelled token answers as expired/not found
    query2 = MagicMock()
    query2.data = f"bind_cancel:{token}"
    query2.message = MagicMock(spec=Message)
    query2.answer = AsyncMock()
    update2 = MagicMock(spec=Update)
    update2.effective_user = MagicMock(spec=User, id=123)
    update2.effective_chat = MagicMock(spec=Chat, id=-1001)
    update2.callback_query = query2
    await commands.bind_callback_handler(update2, context)
    query2.answer.assert_called_once()
    ans_text2 = (
        query2.answer.call_args[0][0]
        if query2.answer.call_args[0]
        else query2.answer.call_args[1].get("text", "")
    )
    assert "tidak ditemukan" in ans_text2.lower() or "kedaluwarsa" in ans_text2.lower()


setattr(
    test_scenario_edge_gate_01_cancel_button_dismisses_confirmation_gate_cleanly,
    "EDGE-GATE-01",
    True,
)
setattr(
    test_scenario_edge_gate_01_cancel_button_dismisses_confirmation_gate_cleanly,
    "EDGE_GATE_01",
    True,
)


@pytest.mark.asyncio
async def test_scenario_err_gate_03_permission_error_and_containment_violation_leaves_db_untouched(
    tmp_db_path, tmp_path, monkeypatch, caplog
):
    """[ERR-GATE-03] PermissionError during mkdir or --create containment violation leaves State Database untouched."""
    from src.workspace import PendingBindTracker

    user_home = tmp_path / "home"
    ws_root = user_home / "agy-workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)

    home_anchor = tmp_path / "default_anchor"
    home_anchor.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_anchor)
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    await db.init_db(tmp_db_path)

    # Initial topic state in Topic 55
    await db.save_topic(
        chat_id=-1001,
        thread_id=55,
        topic_name="Perm Topic",
        workspace_path=str(home_anchor),
        conversation_id="conv-initial-55",
        model="claude-sonnet-4-6",
        last_synced_step_index=4,
        db_path=tmp_db_path,
    )

    # --- Subcase 1: Confirmation Gate confirm where Path.mkdir raises PermissionError ---
    ro_target = ws_root / "ro-campaign"
    req_1 = PendingBindTracker.register(
        chat_id=-1001,
        thread_id=55,
        user_id=123,
        target_path=ro_target.resolve(),
    )

    update_1 = MagicMock(spec=Update)
    update_1.effective_user = MagicMock(spec=User, id=123)
    update_1.effective_chat = MagicMock(spec=Chat, id=-1001)
    query_1 = MagicMock()
    query_1.data = f"bind_confirm:{req_1.token}"
    query_1.message = MagicMock(spec=Message)
    query_1.message.message_thread_id = 55
    query_1.answer = AsyncMock()
    query_1.edit_message_text = AsyncMock()
    update_1.callback_query = query_1
    context_1 = MagicMock()

    with caplog.at_level(logging.WARNING):
        with patch.object(Path, "mkdir", side_effect=PermissionError("Read-only filesystem")):
            await commands.bind_callback_handler(update_1, context_1)

    # state.db MUST remain completely unmodified
    topic_after_1 = await db.get_topic(-1001, 55, db_path=tmp_db_path)
    assert topic_after_1 is not None
    assert topic_after_1["workspace_path"] == str(home_anchor)
    assert topic_after_1["conversation_id"] == "conv-initial-55"
    assert topic_after_1["last_synced_step_index"] == 4

    # PermissionError MUST be caught, logged, and reported to the user
    query_1.answer.assert_called_once()
    ans_text_1 = (
        query_1.answer.call_args[0][0]
        if query_1.answer.call_args[0]
        else query_1.answer.call_args[1].get("text", "")
    )
    assert "Failed to create directory" in ans_text_1 or "Read-only filesystem" in ans_text_1
    assert query_1.answer.call_args[1].get("show_alert") is True

    query_1.edit_message_text.assert_called_once()
    edit_text_1 = query_1.edit_message_text.call_args[0][0]
    assert "Failed to create directory" in edit_text_1 or "Read-only filesystem" in edit_text_1

    assert any("Failed to create directory" in record.message for record in caplog.records)
    assert not ro_target.exists()

    # --- Subcase 2: Unwritable parent directory on real filesystem (no mock) ---
    unwritable_parent = ws_root / "unwritable_parent"
    unwritable_parent.mkdir(parents=True, exist_ok=True)
    unwritable_parent.chmod(0o555)
    real_ro_child = unwritable_parent / "child_proj"

    req_2 = PendingBindTracker.register(
        chat_id=-1001,
        thread_id=55,
        user_id=123,
        target_path=real_ro_child.resolve(),
    )

    update_2 = MagicMock(spec=Update)
    update_2.effective_user = MagicMock(spec=User, id=123)
    update_2.effective_chat = MagicMock(spec=Chat, id=-1001)
    query_2 = MagicMock()
    query_2.data = f"bind_confirm:{req_2.token}"
    query_2.message = MagicMock(spec=Message)
    query_2.message.message_thread_id = 55
    query_2.answer = AsyncMock()
    query_2.edit_message_text = AsyncMock()
    update_2.callback_query = query_2
    context_2 = MagicMock()

    try:
        await commands.bind_callback_handler(update_2, context_2)

        # state.db MUST remain untouched
        topic_after_2 = await db.get_topic(-1001, 55, db_path=tmp_db_path)
        assert topic_after_2 is not None
        assert topic_after_2["workspace_path"] == str(home_anchor)
        assert topic_after_2["conversation_id"] == "conv-initial-55"
        assert topic_after_2["last_synced_step_index"] == 4

        # User notified of permission failure
        query_2.answer.assert_called_once()
        ans_text_2 = (
            query_2.answer.call_args[0][0]
            if query_2.answer.call_args[0]
            else query_2.answer.call_args[1].get("text", "")
        )
        assert "Failed to create directory" in ans_text_2 or "Permission denied" in ans_text_2
        assert query_2.answer.call_args[1].get("show_alert") is True
        assert not real_ro_child.exists()
    finally:
        unwritable_parent.chmod(0o755)

    # --- Subcase 3: Containment violation /bind /etc/evil --create rejects before touching filesystem ---
    evil_path = Path("/etc/evil")
    update_3, context_3 = make_mock_update(
        user_id=123,
        chat_id=-1001,
        thread_id=55,
        text="/bind /etc/evil --create",
        args=["/etc/evil", "--create"],
    )
    await commands.bind_handler(update_3, context_3)

    update_3.message.reply_text.assert_called_once()
    reply_text_3 = update_3.message.reply_text.call_args[0][0]
    assert "Workspace binding rejected" in reply_text_3
    assert not evil_path.exists()

    topic_after_3 = await db.get_topic(-1001, 55, db_path=tmp_db_path)
    assert topic_after_3 is not None
    assert topic_after_3["workspace_path"] == str(home_anchor)
    assert topic_after_3["conversation_id"] == "conv-initial-55"
    assert topic_after_3["last_synced_step_index"] == 4

    # --- Subcase 4: /bind new-dir --create where mkdir raises PermissionError ---
    ro_cli_target = ws_root / "ro-cli-campaign"
    update_4, context_4 = make_mock_update(
        user_id=123,
        chat_id=-1001,
        thread_id=55,
        text="/bind ro-cli-campaign --create",
        args=["ro-cli-campaign", "--create"],
    )
    with patch.object(Path, "mkdir", side_effect=PermissionError("Read-only filesystem")):
        await commands.bind_handler(update_4, context_4)

    update_4.message.reply_text.assert_called_once()
    reply_text_4 = update_4.message.reply_text.call_args[0][0]
    assert "Failed to create directory" in reply_text_4
    assert not ro_cli_target.exists()

    topic_after_4 = await db.get_topic(-1001, 55, db_path=tmp_db_path)
    assert topic_after_4 is not None
    assert topic_after_4["workspace_path"] == str(home_anchor)
    assert topic_after_4["conversation_id"] == "conv-initial-55"
    assert topic_after_4["last_synced_step_index"] == 4


setattr(
    test_scenario_err_gate_03_permission_error_and_containment_violation_leaves_db_untouched,
    "ERR-GATE-03",
    True,
)
setattr(
    test_scenario_err_gate_03_permission_error_and_containment_violation_leaves_db_untouched,
    "ERR_GATE_03",
    True,
)


@pytest.mark.asyncio
async def test_scenario_err_gate_04_telegram_api_errors_caught_gracefully_without_rollback(
    tmp_db_path, tmp_path, monkeypatch, caplog
):
    """[ERR-GATE-04] Telegram API errors when deleting or editing Confirmation Gate message are caught gracefully."""
    from src.workspace import PendingBindTracker

    user_home = tmp_path / "home"
    ws_root = user_home / "agy-workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)

    home_anchor = tmp_path / "default_anchor"
    home_anchor.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_anchor)
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    await db.init_db(tmp_db_path)

    # Initial topic state in Topic 55
    await db.save_topic(
        chat_id=-1001,
        thread_id=55,
        topic_name="Telegram Err Topic",
        workspace_path=str(home_anchor),
        conversation_id="conv-initial-55",
        model="claude-sonnet-4-6",
        last_synced_step_index=3,
        db_path=tmp_db_path,
    )

    # --- Subcase 1: query.edit_message_text raises BadRequest during confirmation ---
    target_dir_1 = ws_root / "campaign-bad-request"
    req_1 = PendingBindTracker.register(
        chat_id=-1001,
        thread_id=55,
        user_id=123,
        target_path=target_dir_1.resolve(),
    )
    token_1 = req_1.token

    update_1 = MagicMock(spec=Update)
    update_1.effective_user = MagicMock(spec=User, id=123)
    update_1.effective_chat = MagicMock(spec=Chat, id=-1001)
    query_1 = MagicMock()
    query_1.data = f"bind_confirm:{token_1}"
    query_1.message = MagicMock(spec=Message)
    query_1.message.message_thread_id = 55
    query_1.answer = AsyncMock()
    query_1.edit_message_text = AsyncMock(side_effect=BadRequest("Message to edit not found"))
    update_1.callback_query = query_1
    context_1 = MagicMock()

    caplog.clear()
    with caplog.at_level(logging.WARNING):
        # Must not raise exception
        await commands.bind_callback_handler(update_1, context_1)

    # Directory MUST be created
    assert target_dir_1.exists()
    assert target_dir_1.is_dir()

    # state.db MUST NOT be rolled back — Topic 55 MUST be bound to target_dir_1
    topic_after_1 = await db.get_topic(-1001, 55, db_path=tmp_db_path)
    assert topic_after_1 is not None
    assert topic_after_1["workspace_path"] == str(target_dir_1.resolve())
    assert topic_after_1["conversation_id"] is None
    assert topic_after_1["last_synced_step_index"] == 0

    # Token MUST be consumed (no orphaned tokens)
    assert PendingBindTracker.get(token_1) is None

    # Warning MUST be logged
    assert any("Failed to edit confirmation message" in record.message for record in caplog.records)

    # query.answer was still attempted
    query_1.answer.assert_called()

    # --- Subcase 2: query.edit_message_text raises TelegramError during confirmation ---
    target_dir_2 = ws_root / "campaign-network-err"
    req_2 = PendingBindTracker.register(
        chat_id=-1001,
        thread_id=55,
        user_id=123,
        target_path=target_dir_2.resolve(),
    )
    token_2 = req_2.token

    update_2 = MagicMock(spec=Update)
    update_2.effective_user = MagicMock(spec=User, id=123)
    update_2.effective_chat = MagicMock(spec=Chat, id=-1001)
    query_2 = MagicMock()
    query_2.data = f"bind_confirm:{token_2}"
    query_2.message = MagicMock(spec=Message)
    query_2.message.message_thread_id = 55
    query_2.answer = AsyncMock()
    query_2.edit_message_text = AsyncMock(side_effect=TelegramError("Network unreachable"))
    update_2.callback_query = query_2
    context_2 = MagicMock()

    caplog.clear()
    with caplog.at_level(logging.WARNING):
        await commands.bind_callback_handler(update_2, context_2)

    assert target_dir_2.exists()
    topic_after_2 = await db.get_topic(-1001, 55, db_path=tmp_db_path)
    assert topic_after_2 is not None
    assert topic_after_2["workspace_path"] == str(target_dir_2.resolve())
    assert topic_after_2["conversation_id"] is None
    assert topic_after_2["last_synced_step_index"] == 0
    assert PendingBindTracker.get(token_2) is None
    assert any("Failed to edit confirmation message" in record.message for record in caplog.records)

    # --- Subcase 3: query.answer raises TelegramError during confirmation ---
    target_dir_3 = ws_root / "campaign-ans-err"
    req_3 = PendingBindTracker.register(
        chat_id=-1001,
        thread_id=55,
        user_id=123,
        target_path=target_dir_3.resolve(),
    )
    token_3 = req_3.token

    update_3 = MagicMock(spec=Update)
    update_3.effective_user = MagicMock(spec=User, id=123)
    update_3.effective_chat = MagicMock(spec=Chat, id=-1001)
    query_3 = MagicMock()
    query_3.data = f"bind_confirm:{token_3}"
    query_3.message = MagicMock(spec=Message)
    query_3.message.message_thread_id = 55
    query_3.answer = AsyncMock(side_effect=TelegramError("Query is too old"))
    query_3.edit_message_text = AsyncMock()
    update_3.callback_query = query_3
    context_3 = MagicMock()

    caplog.clear()
    with caplog.at_level(logging.WARNING):
        await commands.bind_callback_handler(update_3, context_3)

    assert target_dir_3.exists()
    topic_after_3 = await db.get_topic(-1001, 55, db_path=tmp_db_path)
    assert topic_after_3 is not None
    assert topic_after_3["workspace_path"] == str(target_dir_3.resolve())
    assert topic_after_3["conversation_id"] is None
    assert topic_after_3["last_synced_step_index"] == 0
    assert PendingBindTracker.get(token_3) is None
    assert any("Failed to answer callback query" in record.message for record in caplog.records)

    # --- Subcase 4: Telegram errors during bind_cancel ---
    target_dir_4 = ws_root / "campaign-cancel-err"
    req_4 = PendingBindTracker.register(
        chat_id=-1001,
        thread_id=55,
        user_id=123,
        target_path=target_dir_4.resolve(),
    )
    token_4 = req_4.token

    update_4 = MagicMock(spec=Update)
    update_4.effective_user = MagicMock(spec=User, id=123)
    update_4.effective_chat = MagicMock(spec=Chat, id=-1001)
    query_4 = MagicMock()
    query_4.data = f"bind_cancel:{token_4}"
    query_4.message = MagicMock(spec=Message)
    query_4.message.message_thread_id = 55
    query_4.answer = AsyncMock(side_effect=TelegramError("Network timeout"))
    query_4.edit_message_text = AsyncMock(side_effect=BadRequest("Message to edit not found"))
    update_4.callback_query = query_4
    context_4 = MagicMock()

    caplog.clear()
    with caplog.at_level(logging.WARNING):
        await commands.bind_callback_handler(update_4, context_4)

    assert not target_dir_4.exists()
    assert PendingBindTracker.get(token_4) is None
    assert any(
        "Failed to answer cancel callback query" in record.message for record in caplog.records
    )
    assert any("Failed to edit cancel message" in record.message for record in caplog.records)


setattr(
    test_scenario_err_gate_04_telegram_api_errors_caught_gracefully_without_rollback,
    "ERR-GATE-04",
    True,
)
setattr(
    test_scenario_err_gate_04_telegram_api_errors_caught_gracefully_without_rollback,
    "ERR_GATE_04",
    True,
)


@pytest.mark.asyncio
async def test_scenario_err_gate_05_lock_single_project_at_callback_rejects(
    tmp_db_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[ERR-GATE-05] LOCK_SINGLE_PROJECT=True at callback execution time rejects pending confirmation token."""
    from src.workspace import PendingBindTracker

    user_home = tmp_path / "home"
    ws_root = user_home / "agy-workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)
    marketing_campaign_dir = ws_root / "marketing-campaign"
    assert not marketing_campaign_dir.exists()

    home_anchor = tmp_path / "default_anchor"
    home_anchor.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_anchor)
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=-1001,
        thread_id=55,
        topic_name="Initial Topic",
        workspace_path=str(home_anchor),
        conversation_id="conv-initial-55",
        model="claude-sonnet-4-6",
        last_synced_step_index=3,
        db_path=tmp_db_path,
    )

    # 1. Register active PendingBindRequest when LOCK_SINGLE_PROJECT was False
    req = PendingBindTracker.register(
        chat_id=-1001,
        thread_id=55,
        user_id=123,
        target_path=marketing_campaign_dir.resolve(),
    )
    token = req.token
    assert PendingBindTracker.get(token) is not None

    # 2. Toggle LOCK_SINGLE_PROJECT to True before user clicks confirm
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", True)

    # 3. User 123 clicks [📁 Buat Folder & Bind]
    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=123)
    update.effective_chat = MagicMock(spec=Chat, id=-1001)
    query = MagicMock()
    query.data = f"bind_confirm:{token}"
    query.message = MagicMock(spec=Message)
    query.message.message_thread_id = 55
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock()
    update.callback_query = query
    context = MagicMock()

    await commands.bind_callback_handler(update, context)

    # 4. Token MUST be consumed and invalidated
    assert PendingBindTracker.get(token) is None

    # 5. Filesystem MUST remain untouched
    assert not marketing_campaign_dir.exists()

    # 6. State DB MUST remain untouched
    topic_after = await db.get_topic(-1001, 55, db_path=tmp_db_path)
    assert topic_after is not None
    assert topic_after["workspace_path"] == str(home_anchor)
    assert topic_after["conversation_id"] == "conv-initial-55"
    assert topic_after["last_synced_step_index"] == 3

    # 7. User MUST receive an actionable Single-Project Mode notice
    query.answer.assert_called_once()
    ans_text = (
        query.answer.call_args[0][0]
        if query.answer.call_args[0]
        else query.answer.call_args[1].get("text", "")
    )
    assert "Single-Project" in ans_text
    assert query.answer.call_args[1].get("show_alert") is True

    query.edit_message_text.assert_called_once()
    edited_text = query.edit_message_text.call_args[0][0]
    assert "Single-Project Mode Active" in edited_text
    assert home_anchor.name in edited_text
    assert str(home_anchor) in edited_text
    assert "/bind" in edited_text
    assert "/new" in edited_text
    assert query.edit_message_text.call_args[1].get("parse_mode") == ParseMode.MARKDOWN

    # 8. Re-attempting callback with consumed token fails-closed
    query.reset_mock()
    await commands.bind_callback_handler(update, context)
    assert not marketing_campaign_dir.exists()
    query.answer.assert_called_once()
    retry_ans = (
        query.answer.call_args[0][0]
        if query.answer.call_args[0]
        else query.answer.call_args[1].get("text", "")
    )
    assert "sudah diproses" in retry_ans.lower() or "kedaluwarsa" in retry_ans.lower()
    assert query.answer.call_args[1].get("show_alert") is True


setattr(test_scenario_err_gate_05_lock_single_project_at_callback_rejects, "ERR-GATE-05", True)
setattr(test_scenario_err_gate_05_lock_single_project_at_callback_rejects, "ERR_GATE_05", True)


@pytest.mark.asyncio
async def test_scenario_err_gate_01_unauthorized_wrong_user_wrong_topic_or_malformed_token_rejected_safely(
    tmp_db_path, tmp_path, monkeypatch
):
    """[ERR-GATE-01] Confirmation Gate rejects unauthorized users, wrong users, wrong topics, or malformed tokens, keeping request intact."""
    from src.workspace import PendingBindTracker

    user_home = tmp_path / "home"
    ws_root = user_home / "agy-workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)
    target_dir = ws_root / "campaign-err-01"
    assert not target_dir.exists()

    home_anchor = tmp_path / "default_anchor"
    home_anchor.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_anchor)
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {111, 222})
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=-1001,
        thread_id=10,
        topic_name="Topic 10",
        workspace_path=str(home_anchor),
        conversation_id="conv-10",
        last_synced_step_index=2,
        db_path=tmp_db_path,
    )

    req = PendingBindTracker.register(
        chat_id=-1001,
        thread_id=10,
        user_id=111,
        target_path=target_dir.resolve(),
    )
    token = req.token
    assert PendingBindTracker.get(token) is not None

    context = MagicMock()

    # 1. User 222 (authorized in config, but not the initiator 111) clicks confirm
    update_user_222 = MagicMock(spec=Update)
    update_user_222.effective_user = MagicMock(spec=User, id=222)
    update_user_222.effective_chat = MagicMock(spec=Chat, id=-1001)
    query_222 = MagicMock()
    query_222.data = f"bind_confirm:{token}"
    query_222.message = MagicMock(spec=Message)
    query_222.message.message_thread_id = 10
    query_222.answer = AsyncMock()
    query_222.edit_message_text = AsyncMock()
    update_user_222.callback_query = query_222

    await commands.bind_callback_handler(update_user_222, context)

    query_222.answer.assert_called_once()
    ans_text_222 = (
        query_222.answer.call_args[0][0]
        if query_222.answer.call_args[0]
        else query_222.answer.call_args[1].get("text", "")
    )
    assert "inisiator" in ans_text_222.lower() or "akses ditolak" in ans_text_222.lower()
    assert query_222.answer.call_args[1].get("show_alert") is True
    query_222.edit_message_text.assert_not_called()
    assert not target_dir.exists()
    assert PendingBindTracker.get(token) is not None

    # 2. Unauthorized user 999 (not in TELEGRAM_ALLOWED_USERS) clicks confirm
    update_unauth = MagicMock(spec=Update)
    update_unauth.effective_user = MagicMock(spec=User, id=999)
    update_unauth.effective_chat = MagicMock(spec=Chat, id=-1001)
    query_unauth = MagicMock()
    query_unauth.data = f"bind_confirm:{token}"
    query_unauth.message = MagicMock(spec=Message)
    query_unauth.message.message_thread_id = 10
    query_unauth.answer = AsyncMock()
    query_unauth.edit_message_text = AsyncMock()
    update_unauth.callback_query = query_unauth

    await commands.bind_callback_handler(update_unauth, context)

    query_unauth.answer.assert_called_once()
    ans_text_unauth = (
        query_unauth.answer.call_args[0][0]
        if query_unauth.answer.call_args[0]
        else query_unauth.answer.call_args[1].get("text", "")
    )
    assert "izin" in ans_text_unauth.lower() or "akses ditolak" in ans_text_unauth.lower()
    assert query_unauth.answer.call_args[1].get("show_alert") is True
    query_unauth.edit_message_text.assert_not_called()
    assert not target_dir.exists()
    assert PendingBindTracker.get(token) is not None

    # 3. Callback query carrying malformed / nonexistent token
    malformed_queries = [
        "bind_confirm:malformed_fake_token_123",
        "bind_confirm:",
        "bind_confirm:   ",
        "bind_confirm:token:extra:colons",
        "bind_confirm:token with spaces",
        "bind_confirm:token\x00null",
    ]
    for bad_data in malformed_queries:
        update_bad = MagicMock(spec=Update)
        update_bad.effective_user = MagicMock(spec=User, id=111)
        update_bad.effective_chat = MagicMock(spec=Chat, id=-1001)
        query_bad = MagicMock()
        query_bad.data = bad_data
        query_bad.message = MagicMock(spec=Message)
        query_bad.message.message_thread_id = 10
        query_bad.answer = AsyncMock()
        query_bad.edit_message_text = AsyncMock()
        update_bad.callback_query = query_bad

        await commands.bind_callback_handler(update_bad, context)

        query_bad.answer.assert_called_once()
        ans_bad = (
            query_bad.answer.call_args[0][0]
            if query_bad.answer.call_args[0]
            else query_bad.answer.call_args[1].get("text", "")
        )
        assert (
            "tidak valid" in ans_bad.lower()
            or "tidak ditemukan" in ans_bad.lower()
            or "kedaluwarsa" in ans_bad.lower()
        )
        query_bad.edit_message_text.assert_not_called()
        assert not target_dir.exists()
        assert PendingBindTracker.get(token) is not None

    # 3b. Missing effective_user, missing effective_chat, or missing query.message
    for missing_variant in ("user", "chat", "message"):
        update_missing = MagicMock(spec=Update)
        update_missing.effective_user = (
            MagicMock(spec=User, id=111) if missing_variant != "user" else None
        )
        update_missing.effective_chat = (
            MagicMock(spec=Chat, id=-1001) if missing_variant != "chat" else None
        )
        query_missing = MagicMock()
        query_missing.data = f"bind_confirm:{token}"
        query_missing.answer = AsyncMock()
        query_missing.edit_message_text = AsyncMock()
        if missing_variant != "message":
            query_missing.message = MagicMock(spec=Message)
            query_missing.message.message_thread_id = 10
        else:
            query_missing.message = None
        update_missing.callback_query = query_missing

        await commands.bind_callback_handler(update_missing, context)

        query_missing.answer.assert_called_once()
        ans_missing = (
            query_missing.answer.call_args[0][0]
            if query_missing.answer.call_args[0]
            else query_missing.answer.call_args[1].get("text", "")
        )
        assert (
            "akses ditolak" in ans_missing.lower()
            or "izin" in ans_missing.lower()
            or "topik" in ans_missing.lower()
        )
        query_missing.edit_message_text.assert_not_called()
        assert not target_dir.exists()
        assert PendingBindTracker.get(token) is not None

    # 4. Callback query with wrong topic thread (thread_id=99 instead of 10)
    update_wrong_topic = MagicMock(spec=Update)
    update_wrong_topic.effective_user = MagicMock(spec=User, id=111)
    update_wrong_topic.effective_chat = MagicMock(spec=Chat, id=-1001)
    query_wrong_topic = MagicMock()
    query_wrong_topic.data = f"bind_confirm:{token}"
    query_wrong_topic.message = MagicMock(spec=Message)
    query_wrong_topic.message.message_thread_id = 99
    query_wrong_topic.answer = AsyncMock()
    query_wrong_topic.edit_message_text = AsyncMock()
    update_wrong_topic.callback_query = query_wrong_topic

    await commands.bind_callback_handler(update_wrong_topic, context)

    query_wrong_topic.answer.assert_called_once()
    ans_wrong_topic = (
        query_wrong_topic.answer.call_args[0][0]
        if query_wrong_topic.answer.call_args[0]
        else query_wrong_topic.answer.call_args[1].get("text", "")
    )
    assert "topik" in ans_wrong_topic.lower()
    assert PendingBindTracker.get(token) is not None

    # 5. state.db must remain untouched
    topic_mid = await db.get_topic(-1001, 10, db_path=tmp_db_path)
    assert topic_mid is not None
    assert topic_mid["workspace_path"] == str(home_anchor)
    assert topic_mid["conversation_id"] == "conv-10"
    assert topic_mid["last_synced_step_index"] == 2

    # 6. Now authorized user 111 confirms properly in topic 10
    update_valid = MagicMock(spec=Update)
    update_valid.effective_user = MagicMock(spec=User, id=111)
    update_valid.effective_chat = MagicMock(spec=Chat, id=-1001)
    query_valid = MagicMock()
    query_valid.data = f"bind_confirm:{token}"
    query_valid.message = MagicMock(spec=Message)
    query_valid.message.message_thread_id = 10
    query_valid.answer = AsyncMock()
    query_valid.edit_message_text = AsyncMock()
    update_valid.callback_query = query_valid

    await commands.bind_callback_handler(update_valid, context)

    assert target_dir.exists()
    assert target_dir.is_dir()
    assert PendingBindTracker.get(token) is None

    topic_final = await db.get_topic(-1001, 10, db_path=tmp_db_path)
    assert topic_final is not None
    assert topic_final["workspace_path"] == str(target_dir.resolve())
    assert topic_final["conversation_id"] is None
    assert topic_final["last_synced_step_index"] == 0
    query_valid.edit_message_text.assert_called_once()


setattr(
    test_scenario_err_gate_01_unauthorized_wrong_user_wrong_topic_or_malformed_token_rejected_safely,
    "ERR-GATE-01",
    True,
)
setattr(
    test_scenario_err_gate_01_unauthorized_wrong_user_wrong_topic_or_malformed_token_rejected_safely,
    "ERR_GATE_01",
    True,
)


@pytest.mark.asyncio
async def test_scenario_err_gate_02_mid_turn_start_blocks_confirmation_callback_preserving_request(
    tmp_db_path, tmp_path, monkeypatch
):
    """[ERR-GATE-02] Turn running or queued mid-turn re-checks TopicQueue.is_topic_busy, rejects, and preserves request."""
    import time
    from src.workspace import PendingBindTracker
    from src.tasks import TopicQueue, QueuedTurn, IngestedPrompt

    user_home = tmp_path / "home"
    ws_root = user_home / "agy-workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)
    target_dir = ws_root / "campaign-mid-turn"
    assert not target_dir.exists()

    home_anchor = tmp_path / "default_anchor"
    home_anchor.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_anchor)
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {111})
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=-1001,
        thread_id=10,
        topic_name="Topic 10",
        workspace_path=str(home_anchor),
        conversation_id="conv-10",
        last_synced_step_index=3,
        db_path=tmp_db_path,
    )

    req = PendingBindTracker.register(
        chat_id=-1001,
        thread_id=10,
        user_id=111,
        target_path=target_dir.resolve(),
    )
    token = req.token
    assert PendingBindTracker.get(token) is not None

    # TopicQueue has an active or queued Turn for (-1001, 10)
    real_queue = TopicQueue(max_concurrent=1)
    prompt = IngestedPrompt(
        chat_id=-1001,
        thread_id=10,
        user_message_id=777,
        prompt="enqueued mid-turn task",
        files=(),
    )
    turn = QueuedTurn(prompt=prompt, enqueued_at=time.time(), initial_position=1)
    q = real_queue._get_or_create_queue((-1001, 10))
    await q.put(turn)

    assert real_queue.is_topic_busy(10, chat_id=-1001) is True

    monkeypatch.setattr(commands, "topic_queue", real_queue)

    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=111)
    update.effective_chat = MagicMock(spec=Chat, id=-1001)
    query = MagicMock()
    query.data = f"bind_confirm:{token}"
    query.message = MagicMock(spec=Message)
    query.message.message_thread_id = 10
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock()
    update.callback_query = query
    context = MagicMock()

    # WHEN user 111 clicks confirm while Turn is in topic_queue
    await commands.bind_callback_handler(update, context)

    # THEN bind_callback_handler MUST reject with a busy notice
    query.answer.assert_called_once()
    ans_text = (
        query.answer.call_args[0][0]
        if query.answer.call_args[0]
        else query.answer.call_args[1].get("text", "")
    )
    assert "actively running or queued" in ans_text.lower() or "turn" in ans_text.lower()
    assert query.answer.call_args[1].get("show_alert") is True
    query.edit_message_text.assert_not_called()

    # AND directory MUST NOT be created
    assert not target_dir.exists()

    # AND state.db MUST NOT be modified
    topic_mid = await db.get_topic(-1001, 10, db_path=tmp_db_path)
    assert topic_mid is not None
    assert topic_mid["workspace_path"] == str(home_anchor)
    assert topic_mid["conversation_id"] == "conv-10"
    assert topic_mid["last_synced_step_index"] == 3

    # AND pending request MUST remain untouched in PendingBindTracker
    pending_still = PendingBindTracker.get(token)
    assert pending_still is not None
    assert pending_still.token == token
    assert pending_still.user_id == 111

    # WHEN the turn finishes (queue emptied and idle)
    await q.get()
    q.task_done()
    assert real_queue.is_topic_busy(10, chat_id=-1001) is False

    # WHEN user 111 clicks confirm again
    update_after = MagicMock(spec=Update)
    update_after.effective_user = MagicMock(spec=User, id=111)
    update_after.effective_chat = MagicMock(spec=Chat, id=-1001)
    query_after = MagicMock()
    query_after.data = f"bind_confirm:{token}"
    query_after.message = MagicMock(spec=Message)
    query_after.message.message_thread_id = 10
    query_after.answer = AsyncMock()
    query_after.edit_message_text = AsyncMock()
    update_after.callback_query = query_after

    await commands.bind_callback_handler(update_after, context)

    # THEN directory is created
    assert target_dir.exists()
    assert target_dir.is_dir()

    # AND state.db is updated
    topic_final = await db.get_topic(-1001, 10, db_path=tmp_db_path)
    assert topic_final is not None
    assert topic_final["workspace_path"] == str(target_dir.resolve())
    assert topic_final["conversation_id"] is None
    assert topic_final["last_synced_step_index"] == 0

    # AND pending request is now consumed
    assert PendingBindTracker.get(token) is None
    query_after.edit_message_text.assert_called_once()

    # Mid-turn busy check in thread 0 (flat DM)
    target_dir_0 = ws_root / "campaign-mid-turn-0"
    await db.save_topic(
        chat_id=-1001,
        thread_id=0,
        topic_name="Flat DM",
        workspace_path=str(home_anchor),
        conversation_id="conv-0",
        last_synced_step_index=1,
        db_path=tmp_db_path,
    )
    req_0 = PendingBindTracker.register(
        chat_id=-1001,
        thread_id=0,
        user_id=111,
        target_path=target_dir_0.resolve(),
    )
    token_0 = req_0.token

    prompt_0 = IngestedPrompt(
        chat_id=-1001,
        thread_id=0,
        user_message_id=888,
        prompt="enqueued mid-turn task in thread 0",
        files=(),
    )
    turn_0 = QueuedTurn(prompt=prompt_0, enqueued_at=time.time(), initial_position=1)
    q_0 = real_queue._get_or_create_queue((-1001, 0))
    await q_0.put(turn_0)
    assert real_queue.is_topic_busy(0, chat_id=-1001) is True

    update_0 = MagicMock(spec=Update)
    update_0.effective_user = MagicMock(spec=User, id=111)
    update_0.effective_chat = MagicMock(spec=Chat, id=-1001)
    query_0 = MagicMock()
    query_0.data = f"bind_confirm:{token_0}"
    query_0.message = MagicMock(spec=Message)
    query_0.message.message_thread_id = 0
    query_0.answer = AsyncMock()
    query_0.edit_message_text = AsyncMock()
    update_0.callback_query = query_0

    await commands.bind_callback_handler(update_0, context)

    query_0.answer.assert_called_once()
    ans_0 = (
        query_0.answer.call_args[0][0]
        if query_0.answer.call_args[0]
        else query_0.answer.call_args[1].get("text", "")
    )
    assert "actively running or queued" in ans_0.lower() or "turn" in ans_0.lower()
    assert not target_dir_0.exists()
    assert PendingBindTracker.get(token_0) is not None

    await q_0.get()
    q_0.task_done()
    assert real_queue.is_topic_busy(0, chat_id=-1001) is False

    await commands.bind_callback_handler(update_0, context)
    assert target_dir_0.exists()
    assert PendingBindTracker.get(token_0) is None


setattr(
    test_scenario_err_gate_02_mid_turn_start_blocks_confirmation_callback_preserving_request,
    "ERR-GATE-02",
    True,
)
setattr(
    test_scenario_err_gate_02_mid_turn_start_blocks_confirmation_callback_preserving_request,
    "ERR_GATE_02",
    True,
)


@pytest.mark.asyncio
async def test_scenario_err_gate_01_bot_data_injection_and_fallback(
    tmp_db_path, tmp_path, monkeypatch
):
    """[ERR-GATE-01] bind_callback_handler respects bot_data dependencies or falls back cleanly."""
    from src.workspace import PendingBindTracker
    from src.tasks import TopicQueue

    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {111})
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    await db.init_db(tmp_db_path)

    custom_tracker = MagicMock(spec=PendingBindTracker)
    custom_tracker.get.return_value = None
    custom_tracker.is_consumed.return_value = False

    custom_tq = MagicMock(spec=TopicQueue)
    custom_tq.is_topic_busy.return_value = False

    ctx_injected = MagicMock()
    ctx_injected.bot_data = {
        "pending_bind_tracker": custom_tracker,
        "topic_queue": custom_tq,
    }

    update_inj = MagicMock(spec=Update)
    update_inj.effective_user = MagicMock(spec=User, id=111)
    update_inj.effective_chat = MagicMock(spec=Chat, id=-1001)
    query_inj = MagicMock()
    query_inj.data = "bind_confirm:custom_token_123"
    query_inj.message = MagicMock(spec=Message)
    query_inj.message.message_thread_id = 10
    query_inj.answer = AsyncMock()
    update_inj.callback_query = query_inj

    await commands.bind_callback_handler(update_inj, ctx_injected)

    custom_tracker.get.assert_called_once_with("custom_token_123")
    query_inj.answer.assert_called_once()

    ctx_empty = MagicMock()
    ctx_empty.bot_data = {}
    query_inj.answer.reset_mock()

    await commands.bind_callback_handler(update_inj, ctx_empty)
    query_inj.answer.assert_called_once()
    ans_text = (
        query_inj.answer.call_args[0][0]
        if query_inj.answer.call_args[0]
        else query_inj.answer.call_args[1].get("text", "")
    )
    assert "tidak ditemukan" in ans_text.lower() or "kedaluwarsa" in ans_text.lower()


setattr(test_scenario_err_gate_01_bot_data_injection_and_fallback, "ERR-GATE-01", True)
setattr(test_scenario_err_gate_01_bot_data_injection_and_fallback, "ERR_GATE_01", True)


@pytest.mark.asyncio
async def test_scenario_edge_gate_02_rapid_concurrent_duplicate_clicks(
    tmp_db_path, tmp_path, monkeypatch
):
    """[EDGE-GATE-02] Rapid concurrent duplicate clicks on confirm button execute atomically once."""
    from src.workspace import PendingBindTracker

    user_home = tmp_path / "home"
    ws_root = user_home / "agy-workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)
    concurrent_dir = ws_root / "concurrent-campaign"
    assert not concurrent_dir.exists()

    home_anchor = tmp_path / "default_anchor"
    home_anchor.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_anchor)
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=-1001,
        thread_id=55,
        topic_name="Concurrent Topic",
        workspace_path=str(home_anchor),
        conversation_id="conv-initial-55",
        last_synced_step_index=2,
        db_path=tmp_db_path,
    )

    PendingBindTracker.clear()
    req = PendingBindTracker.register(
        chat_id=-1001,
        thread_id=55,
        user_id=123,
        target_path=concurrent_dir.resolve(),
    )

    update1 = MagicMock(spec=Update)
    update1.effective_user = MagicMock(spec=User, id=123)
    update1.effective_chat = MagicMock(spec=Chat, id=-1001)
    query1 = MagicMock()
    query1.data = f"bind_confirm:{req.token}"
    query1.message = MagicMock(spec=Message)
    query1.message.message_thread_id = 55
    query1.answer = AsyncMock()
    query1.edit_message_text = AsyncMock()
    update1.callback_query = query1
    context1 = MagicMock()

    update2 = MagicMock(spec=Update)
    update2.effective_user = MagicMock(spec=User, id=123)
    update2.effective_chat = MagicMock(spec=Chat, id=-1001)
    query2 = MagicMock()
    query2.data = f"bind_confirm:{req.token}"
    query2.message = MagicMock(spec=Message)
    query2.message.message_thread_id = 55
    query2.answer = AsyncMock()
    query2.edit_message_text = AsyncMock()
    update2.callback_query = query2
    context2 = MagicMock()

    await asyncio.gather(
        commands.bind_callback_handler(update1, context1),
        commands.bind_callback_handler(update2, context2),
    )

    assert concurrent_dir.exists()
    assert concurrent_dir.is_dir()

    topic_after = await db.get_topic(-1001, 55, db_path=tmp_db_path)
    assert topic_after is not None
    assert topic_after["workspace_path"] == str(concurrent_dir.resolve())
    assert topic_after["conversation_id"] is None
    assert topic_after["last_synced_step_index"] == 0

    edit_calls = query1.edit_message_text.call_count + query2.edit_message_text.call_count
    assert edit_calls == 1

    all_answers = []
    for q in (query1, query2):
        for call in q.answer.call_args_list:
            text = call[0][0] if call[0] else call[1].get("text", "")
            kwargs = call[1]
            all_answers.append((text, kwargs.get("show_alert", False)))

    success_answers = [
        ans for ans in all_answers if "Direktori dibuat" in ans[0] or "Bound Topic" in ans[0]
    ]
    already_processed_answers = [
        ans
        for ans in all_answers
        if "sudah diproses" in ans[0].lower()
        or "already processed" in ans[0].lower()
        or "kedaluwarsa" in ans[0].lower()
    ]

    assert len(success_answers) == 1
    assert len(already_processed_answers) == 1
    assert already_processed_answers[0][1] is True

    # Subsequent click on already consumed token is also cleanly rejected as already processed
    update3 = MagicMock(spec=Update)
    update3.effective_user = MagicMock(spec=User, id=123)
    update3.effective_chat = MagicMock(spec=Chat, id=-1001)
    query3 = MagicMock()
    query3.data = f"bind_confirm:{req.token}"
    query3.message = MagicMock(spec=Message)
    query3.message.message_thread_id = 55
    query3.answer = AsyncMock()
    query3.edit_message_text = AsyncMock()
    update3.callback_query = query3
    context3 = MagicMock()

    await commands.bind_callback_handler(update3, context3)
    query3.answer.assert_called_once()
    ans3_text = (
        query3.answer.call_args[0][0]
        if query3.answer.call_args[0]
        else query3.answer.call_args[1].get("text", "")
    )
    assert "sudah diproses" in ans3_text.lower() or "already processed" in ans3_text.lower()
    assert query3.answer.call_args[1].get("show_alert") is True
    query3.edit_message_text.assert_not_called()


setattr(test_scenario_edge_gate_02_rapid_concurrent_duplicate_clicks, "EDGE-GATE-02", True)
setattr(test_scenario_edge_gate_02_rapid_concurrent_duplicate_clicks, "EDGE_GATE_02", True)


@pytest.mark.asyncio
async def test_scenario_edge_gate_03_confirmation_gate_token_expires_after_ttl(
    tmp_db_path, tmp_path, monkeypatch
):
    """[EDGE-GATE-03] Confirmation Gate token expires after 5-minute TTL, purging from memory and rejecting safely."""
    from src.workspace import PendingBindTracker

    user_home = tmp_path / "home"
    ws_root = user_home / "agy-workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)
    expired_dir = ws_root / "expired-campaign"
    assert not expired_dir.exists()

    home_anchor = tmp_path / "default_anchor"
    home_anchor.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_anchor)
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=-1001,
        thread_id=55,
        topic_name="TTL Topic",
        workspace_path=str(home_anchor),
        conversation_id="conv-initial-55",
        last_synced_step_index=2,
        db_path=tmp_db_path,
    )

    current_time = 1000.0

    def fake_clock() -> float:
        return current_time

    tracker = PendingBindTracker(ttl=300.0, clock_fn=fake_clock)
    PendingBindTracker.set_default(tracker)

    try:
        req = PendingBindTracker.register(
            chat_id=-1001,
            thread_id=55,
            user_id=123,
            target_path=expired_dir.resolve(),
        )
        assert PendingBindTracker.get(req.token) is not None

        # Exceed TTL: T0 + 301 seconds
        current_time = 1301.0

        update = MagicMock(spec=Update)
        update.effective_user = MagicMock(spec=User, id=123)
        update.effective_chat = MagicMock(spec=Chat, id=-1001)
        query = MagicMock()
        query.data = f"bind_confirm:{req.token}"
        query.message = MagicMock(spec=Message)
        query.message.message_thread_id = 55
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        update.callback_query = query
        context = MagicMock()

        await commands.bind_callback_handler(update, context)

        assert PendingBindTracker.get(req.token) is None
        assert req.token not in tracker._requests

        assert not expired_dir.exists()

        topic_after = await db.get_topic(-1001, 55, db_path=tmp_db_path)
        assert topic_after is not None
        assert topic_after["workspace_path"] == str(home_anchor)
        assert topic_after["conversation_id"] == "conv-initial-55"
        assert topic_after["last_synced_step_index"] == 2

        query.edit_message_text.assert_not_called()

        query.answer.assert_called_once()
        ans_text = (
            query.answer.call_args[0][0]
            if query.answer.call_args[0]
            else query.answer.call_args[1].get("text", "")
        )
        assert "kedaluwarsa" in ans_text.lower() or "expired" in ans_text.lower()
        assert "/bind" in ans_text
        assert query.answer.call_args[1].get("show_alert") is True
    finally:
        PendingBindTracker.reset_default()


setattr(test_scenario_edge_gate_03_confirmation_gate_token_expires_after_ttl, "EDGE-GATE-03", True)
setattr(test_scenario_edge_gate_03_confirmation_gate_token_expires_after_ttl, "EDGE_GATE_03", True)


@pytest.mark.asyncio
async def test_scenario_newdir_01_supergroup_new_with_dir_flag(
    tmp_db_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[NEWDIR-01] Forum Supergroup /new --dir creates new topic bound to target directory regardless of flag placement."""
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

    # 1. Flag placed after title: /new Feature Alpha --dir backend
    update_1, context_1 = make_mock_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=0,
        text="/new Feature Alpha --dir backend",
        args=["Feature", "Alpha", "--dir", "backend"],
    )
    update_1.effective_chat.type = "supergroup"
    update_1.effective_chat.is_forum = True

    mock_topic_1 = MagicMock()
    mock_topic_1.message_thread_id = 701
    context_1.bot.create_forum_topic = AsyncMock(return_value=mock_topic_1)

    with patch("src.handlers.commands.deliver_text", new_callable=AsyncMock) as mock_deliver_1:
        await commands.new_handler(update_1, context_1)

        context_1.bot.create_forum_topic.assert_awaited_once_with(
            chat_id=chat_id, name="Feature Alpha"
        )
        topic_1 = await db.get_topic(chat_id, 701, db_path=tmp_db_path)
        assert topic_1 is not None
        assert topic_1["topic_name"] == "Feature Alpha"
        assert topic_1["workspace_path"] == str(backend_dir.resolve())
        assert topic_1["conversation_id"] is None
        assert topic_1["last_synced_step_index"] == 0

        mock_deliver_1.assert_awaited_once()
        welcome_text_1 = mock_deliver_1.call_args[0][3]
        assert "Feature Alpha" in welcome_text_1
        assert "backend" in welcome_text_1
        assert str(backend_dir.resolve()) in welcome_text_1

        update_1.message.reply_text.assert_called_once()
        confirm_text_1 = update_1.message.reply_text.call_args[0][0]
        assert "Feature Alpha" in confirm_text_1
        assert "backend" in confirm_text_1
        assert "adjacent tab" in confirm_text_1

    # 2. Flag placed before title: /new --dir backend Refactor Auth
    update_2, context_2 = make_mock_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=50,
        text="/new --dir backend Refactor Auth",
        args=["--dir", "backend", "Refactor", "Auth"],
    )
    update_2.effective_chat.type = "supergroup"
    update_2.effective_chat.is_forum = True

    mock_topic_2 = MagicMock()
    mock_topic_2.message_thread_id = 702
    context_2.bot.create_forum_topic = AsyncMock(return_value=mock_topic_2)

    with patch("src.handlers.commands.deliver_text", new_callable=AsyncMock) as mock_deliver_2:
        await commands.new_handler(update_2, context_2)

        context_2.bot.create_forum_topic.assert_awaited_once_with(
            chat_id=chat_id, name="Refactor Auth"
        )
        topic_2 = await db.get_topic(chat_id, 702, db_path=tmp_db_path)
        assert topic_2 is not None
        assert topic_2["topic_name"] == "Refactor Auth"
        assert topic_2["workspace_path"] == str(backend_dir.resolve())
        assert topic_2["conversation_id"] is None
        assert topic_2["last_synced_step_index"] == 0

        mock_deliver_2.assert_awaited_once()
        welcome_text_2 = mock_deliver_2.call_args[0][3]
        assert "Refactor Auth" in welcome_text_2
        assert "backend" in welcome_text_2
        assert str(backend_dir.resolve()) in welcome_text_2


setattr(test_scenario_newdir_01_supergroup_new_with_dir_flag, "NEWDIR-01", True)
setattr(test_scenario_newdir_01_supergroup_new_with_dir_flag, "NEWDIR_01", True)


@pytest.mark.asyncio
async def test_scenario_newdir_02_flat_dm_new_with_dir_flag(
    tmp_db_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[NEWDIR-02] 1-on-1 Flat DM /new --dir performs Flat Session Refresh bound to target directory."""
    user_home = tmp_path / "home"
    ws_root = user_home / "agy-workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)
    mobile_dir = ws_root / "mobile"
    mobile_dir.mkdir(parents=True, exist_ok=True)

    home_anchor = tmp_path / "default_anchor"
    home_anchor.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_anchor)
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {101})
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    monkeypatch.setattr(config, "ALLOW_DM_TOPICS", False)
    await db.init_db(tmp_db_path)

    chat_id = 101
    await db.save_topic(
        chat_id=chat_id,
        thread_id=0,
        topic_name="Old Session Name",
        workspace_path=str(home_anchor),
        conversation_id="conv-prev",
        model="gemini-2.5-flash",
        last_synced_step_index=8,
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(
        user_id=101,
        chat_id=chat_id,
        thread_id=0,
        text="/new Sprint 42 --dir ~/agy-workspaces/mobile",
        args=["Sprint", "42", "--dir", "~/agy-workspaces/mobile"],
    )
    update.effective_chat.type = "private"
    update.effective_chat.is_forum = False

    with (
        patch("src.agentapi.delete_conversation", new_callable=AsyncMock) as mock_delete,
        patch("src.tasks.topic_queue.drain", new_callable=AsyncMock) as mock_drain,
    ):
        await commands.new_handler(update, context)

        # 1. create_forum_topic MUST NOT be called
        context.bot.create_forum_topic.assert_not_called()

        # 2. Previous turns drained on thread 0
        mock_drain.assert_awaited_once_with(0, chat_id=chat_id)

        # 3. Previous session deleted
        mock_delete.assert_awaited_once_with("conv-prev")

        # 4. State updated in state.db
        topic = await db.get_topic(chat_id, 0, db_path=tmp_db_path)
        assert topic is not None
        assert topic["topic_name"] == "Sprint 42"
        assert topic["workspace_path"] == str(mobile_dir.resolve())
        assert topic["conversation_id"] is None
        assert topic["last_synced_step_index"] == 0

        # 5. Confirmation reply
        update.message.reply_text.assert_called_once()
        reply_text = update.message.reply_text.call_args[0][0]
        assert "Sprint 42" in reply_text
        assert "mobile" in reply_text
        assert "Sesi baru dimulai" in reply_text


setattr(test_scenario_newdir_02_flat_dm_new_with_dir_flag, "NEWDIR-02", True)
setattr(test_scenario_newdir_02_flat_dm_new_with_dir_flag, "NEWDIR_02", True)


@pytest.mark.asyncio
async def test_scenario_newdir_03_create_flag_provisions_dir_before_topic_creation(
    tmp_db_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[NEWDIR-03] /new --dir with --create provisions new contained directory with mode 0755 before topic creation or flat reset."""
    import os
    import stat

    user_home = tmp_path / "home"
    ws_root = user_home / "agy-workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)

    home_anchor = tmp_path / "default_anchor"
    home_anchor.mkdir(parents=True, exist_ok=True)

    new_service_dir = ws_root / "new-service"
    team_proto_dir = ws_root / "team" / "proto"
    fresh_app_dir = ws_root / "fresh-app"

    assert not new_service_dir.exists()
    assert not team_proto_dir.exists()
    assert not fresh_app_dir.exists()

    monkeypatch.setattr(config, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_anchor)
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    monkeypatch.setattr(config, "ALLOW_DM_TOPICS", False)
    await db.init_db(tmp_db_path)

    chat_id = -1001234567890

    old_umask = os.umask(0o027)
    try:
        # 1. Forum Supergroup: /new Microservice --dir new-service --create
        update_1, context_1 = make_mock_update(
            user_id=123,
            chat_id=chat_id,
            thread_id=0,
            text="/new Microservice --dir new-service --create",
            args=["Microservice", "--dir", "new-service", "--create"],
        )
        update_1.effective_chat.type = "supergroup"
        update_1.effective_chat.is_forum = True

        mock_topic_1 = MagicMock()
        mock_topic_1.message_thread_id = 801
        context_1.bot.create_forum_topic = AsyncMock(return_value=mock_topic_1)

        with patch("src.handlers.commands.deliver_text", new_callable=AsyncMock) as mock_deliver_1:
            await commands.new_handler(update_1, context_1)

            # Directory must be created on disk with mode 0755 before topic creation
            assert new_service_dir.exists()
            assert new_service_dir.is_dir()
            mode_1 = stat.S_IMODE(new_service_dir.stat().st_mode)
            assert oct(mode_1) == oct(0o755)

            context_1.bot.create_forum_topic.assert_awaited_once_with(
                chat_id=chat_id, name="Microservice"
            )
            topic_1 = await db.get_topic(chat_id, 801, db_path=tmp_db_path)
            assert topic_1 is not None
            assert topic_1["topic_name"] == "Microservice"
            assert topic_1["workspace_path"] == str(new_service_dir.resolve())
            assert topic_1["conversation_id"] is None
            assert topic_1["last_synced_step_index"] == 0

            mock_deliver_1.assert_awaited_once()
            welcome_text_1 = mock_deliver_1.call_args[0][3]
            assert "Microservice" in welcome_text_1
            assert "new-service" in welcome_text_1
            assert str(new_service_dir.resolve()) in welcome_text_1

        # 2. Forum Supergroup: /new --create --dir team/proto Prototype (alternative flag order)
        update_2, context_2 = make_mock_update(
            user_id=123,
            chat_id=chat_id,
            thread_id=50,
            text="/new --create --dir team/proto Prototype",
            args=["--create", "--dir", "team/proto", "Prototype"],
        )
        update_2.effective_chat.type = "supergroup"
        update_2.effective_chat.is_forum = True

        mock_topic_2 = MagicMock()
        mock_topic_2.message_thread_id = 802
        context_2.bot.create_forum_topic = AsyncMock(return_value=mock_topic_2)

        with patch("src.handlers.commands.deliver_text", new_callable=AsyncMock) as mock_deliver_2:
            await commands.new_handler(update_2, context_2)

            assert team_proto_dir.exists()
            assert team_proto_dir.is_dir()
            mode_2 = stat.S_IMODE(team_proto_dir.stat().st_mode)
            assert oct(mode_2) == oct(0o755)

            context_2.bot.create_forum_topic.assert_awaited_once_with(
                chat_id=chat_id, name="Prototype"
            )
            topic_2 = await db.get_topic(chat_id, 802, db_path=tmp_db_path)
            assert topic_2 is not None
            assert topic_2["topic_name"] == "Prototype"
            assert topic_2["workspace_path"] == str(team_proto_dir.resolve())
            assert topic_2["conversation_id"] is None
            assert topic_2["last_synced_step_index"] == 0

            mock_deliver_2.assert_awaited_once()
            welcome_text_2 = mock_deliver_2.call_args[0][3]
            assert "Prototype" in welcome_text_2
            assert "proto" in welcome_text_2
            assert str(team_proto_dir.resolve()) in welcome_text_2

        # 3. Flat DM: /new --dir=fresh-app --create Standalone App
        dm_chat_id = 123
        await db.save_topic(
            chat_id=dm_chat_id,
            thread_id=0,
            topic_name="Previous Session",
            workspace_path=str(home_anchor),
            conversation_id="conv-old-dm",
            model="gemini-2.5-flash",
            last_synced_step_index=4,
            db_path=tmp_db_path,
        )

        update_3, context_3 = make_mock_update(
            user_id=123,
            chat_id=dm_chat_id,
            thread_id=0,
            text="/new --dir=fresh-app --create Standalone App",
            args=["--dir=fresh-app", "--create", "Standalone", "App"],
        )
        update_3.effective_chat.type = "private"
        update_3.effective_chat.is_forum = False

        with (
            patch("src.agentapi.delete_conversation", new_callable=AsyncMock) as mock_delete_3,
            patch("src.tasks.topic_queue.drain", new_callable=AsyncMock) as mock_drain_3,
        ):
            await commands.new_handler(update_3, context_3)

            assert fresh_app_dir.exists()
            assert fresh_app_dir.is_dir()
            mode_3 = stat.S_IMODE(fresh_app_dir.stat().st_mode)
            assert oct(mode_3) == oct(0o755)

            context_3.bot.create_forum_topic.assert_not_called()
            mock_drain_3.assert_awaited_once_with(0, chat_id=dm_chat_id)
            mock_delete_3.assert_awaited_once_with("conv-old-dm")

            topic_3 = await db.get_topic(dm_chat_id, 0, db_path=tmp_db_path)
            assert topic_3 is not None
            assert topic_3["topic_name"] == "Standalone App"
            assert topic_3["workspace_path"] == str(fresh_app_dir.resolve())
            assert topic_3["conversation_id"] is None
            assert topic_3["last_synced_step_index"] == 0
    finally:
        os.umask(old_umask)


setattr(
    test_scenario_newdir_03_create_flag_provisions_dir_before_topic_creation,
    "NEWDIR-03",
    True,
)
setattr(
    test_scenario_newdir_03_create_flag_provisions_dir_before_topic_creation,
    "NEWDIR_03",
    True,
)


@pytest.mark.asyncio
async def test_scenario_edge_newdir_01_dir_without_title_and_flat_dm_preservation(
    tmp_db_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[EDGE-NEWDIR-01] /new --dir without title derives topic title with ForceReply and Flat DM preserves existing custom binding."""
    from telegram import ForceReply
    from src.intake import PendingActionTracker, PENDING_TITLE_RENAME

    user_home = tmp_path / "home"
    ws_root = user_home / "agy-workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)

    marketing_dir = ws_root / "marketing"
    marketing_dir.mkdir(parents=True, exist_ok=True)

    home_anchor = tmp_path / "default_anchor"
    home_anchor.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_anchor)
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {101, 102, 123})
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    monkeypatch.setattr(config, "ALLOW_DM_TOPICS", False)
    await db.init_db(tmp_db_path)

    action_tracker = PendingActionTracker()

    # Part A: Supergroup invocation /new --dir marketing without title
    chat_id = -1001234567890
    update_1, context_1 = make_mock_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=0,
        text="/new --dir marketing",
        args=["--dir", "marketing"],
    )
    update_1.effective_chat.type = "supergroup"
    update_1.effective_chat.is_forum = True
    context_1.bot_data = {"action_tracker": action_tracker}

    mock_topic_1 = MagicMock()
    mock_topic_1.message_thread_id = 901
    context_1.bot.create_forum_topic = AsyncMock(return_value=mock_topic_1)
    context_1.bot.send_message = AsyncMock()

    with patch("src.handlers.commands.deliver_text", new_callable=AsyncMock) as mock_deliver_1:
        await commands.new_handler(update_1, context_1)

        # Supergroup topic name defaults cleanly to "marketing (New Session)"
        context_1.bot.create_forum_topic.assert_awaited_once_with(
            chat_id=chat_id, name="marketing (New Session)"
        )
        topic_1 = await db.get_topic(chat_id, 901, db_path=tmp_db_path)
        assert topic_1 is not None
        assert topic_1["topic_name"] == "marketing (New Session)"
        assert topic_1["workspace_path"] == str(marketing_dir.resolve())
        assert topic_1["conversation_id"] is None
        assert topic_1["last_synced_step_index"] == 0

        # Triggers ForceReply for custom title
        context_1.bot.send_message.assert_awaited_once()
        call_kwargs = context_1.bot.send_message.call_args[1]
        assert call_kwargs.get("chat_id") == chat_id
        assert call_kwargs.get("message_thread_id") == 901
        assert isinstance(call_kwargs.get("reply_markup"), ForceReply)
        assert action_tracker.get_pending(chat_id, 901) == PENDING_TITLE_RENAME

        mock_deliver_1.assert_awaited_once()
        welcome_text_1 = mock_deliver_1.call_args[0][3]
        assert "marketing (New Session)" in welcome_text_1
        assert "marketing" in welcome_text_1
        assert str(marketing_dir.resolve()) in welcome_text_1

    # Part B: Flat DM user already bound to marketing sends /new Next Campaign (no --dir)
    flat_chat_id = 101
    await db.save_topic(
        chat_id=flat_chat_id,
        thread_id=0,
        topic_name="Old Campaign",
        workspace_path=str(marketing_dir.resolve()),
        conversation_id="conv-marketing-prev",
        model="gemini-2.5-flash",
        last_synced_step_index=7,
        db_path=tmp_db_path,
    )

    update_2, context_2 = make_mock_update(
        user_id=101,
        chat_id=flat_chat_id,
        thread_id=0,
        text="/new Next Campaign",
        args=["Next", "Campaign"],
    )
    update_2.effective_chat.type = "private"
    update_2.effective_chat.is_forum = False

    with (
        patch("src.agentapi.delete_conversation", new_callable=AsyncMock) as mock_delete_2,
        patch("src.tasks.topic_queue.drain", new_callable=AsyncMock) as mock_drain_2,
    ):
        await commands.new_handler(update_2, context_2)

        # Forum topic MUST NOT be created in Flat DM
        context_2.bot.create_forum_topic.assert_not_called()

        # Drains turns and cleans old conversation
        mock_drain_2.assert_awaited_once_with(0, chat_id=flat_chat_id)
        mock_delete_2.assert_awaited_once_with("conv-marketing-prev")

        # Flat DM session refresh MUST preserve existing custom workspace_path
        topic_2 = await db.get_topic(flat_chat_id, 0, db_path=tmp_db_path)
        assert topic_2 is not None
        assert topic_2["topic_name"] == "Next Campaign"
        assert topic_2["workspace_path"] == str(marketing_dir.resolve())
        assert topic_2["conversation_id"] is None
        assert topic_2["last_synced_step_index"] == 0
        assert topic_2["model"] == "gemini-2.5-flash"

        update_2.message.reply_text.assert_called_once()
        reply_text_2 = update_2.message.reply_text.call_args[0][0]
        assert "Next Campaign" in reply_text_2
        assert "marketing" in reply_text_2

    # Part C: Flat DM bare /new without title and without --dir preserves custom binding
    flat_chat_id_3 = 102
    await db.save_topic(
        chat_id=flat_chat_id_3,
        thread_id=0,
        topic_name="Brand Launch",
        workspace_path=str(marketing_dir.resolve()),
        conversation_id="conv-brand",
        model="gemini-2.5-pro",
        last_synced_step_index=3,
        db_path=tmp_db_path,
    )

    update_3, context_3 = make_mock_update(
        user_id=102,
        chat_id=flat_chat_id_3,
        thread_id=0,
        text="/new",
        args=[],
    )
    update_3.effective_chat.type = "private"
    update_3.effective_chat.is_forum = False

    with (
        patch("src.agentapi.delete_conversation", new_callable=AsyncMock),
        patch("src.tasks.topic_queue.drain", new_callable=AsyncMock),
    ):
        await commands.new_handler(update_3, context_3)

        topic_3 = await db.get_topic(flat_chat_id_3, 0, db_path=tmp_db_path)
        assert topic_3 is not None
        assert topic_3["topic_name"] == "marketing (New Session)"
        assert topic_3["workspace_path"] == str(marketing_dir.resolve())
        assert topic_3["conversation_id"] is None
        assert topic_3["last_synced_step_index"] == 0
        assert topic_3["model"] == "gemini-2.5-pro"


setattr(
    test_scenario_edge_newdir_01_dir_without_title_and_flat_dm_preservation,
    "EDGE-NEWDIR-01",
    True,
)
setattr(
    test_scenario_edge_newdir_01_dir_without_title_and_flat_dm_preservation,
    "EDGE_NEWDIR_01",
    True,
)


@pytest.mark.asyncio
async def test_scenario_err_newdir_01_out_of_bounds_and_missing_dir_fail_closed(
    tmp_db_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[ERR-NEWDIR-01] Out-of-bounds --dir or missing directory without --create fails closed without orphaned topics or session loss."""
    user_home = tmp_path / "home"
    ws_root = user_home / "agy-workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)

    home_anchor = tmp_path / "default_anchor"
    home_anchor.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_anchor)
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {101, 123})
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    monkeypatch.setattr(config, "ALLOW_DM_TOPICS", False)
    await db.init_db(tmp_db_path)

    supergroup_chat_id = -1001234567890
    supergroup_thread_id = 50
    await db.save_topic(
        chat_id=supergroup_chat_id,
        thread_id=supergroup_thread_id,
        topic_name="Active Supergroup Session",
        workspace_path=str(home_anchor),
        conversation_id="conv-keep",
        model="gemini-2.5-pro",
        last_synced_step_index=4,
        db_path=tmp_db_path,
    )

    flat_chat_id = 101
    await db.save_topic(
        chat_id=flat_chat_id,
        thread_id=0,
        topic_name="Active Flat Session",
        workspace_path=str(home_anchor),
        conversation_id="conv-keep",
        model="gemini-2.5-flash",
        last_synced_step_index=5,
        db_path=tmp_db_path,
    )

    # 1. Supergroup out-of-bounds: /new Bad Task --dir ../../etc
    update_sg_oob, context_sg_oob = make_mock_update(
        user_id=123,
        chat_id=supergroup_chat_id,
        thread_id=supergroup_thread_id,
        text="/new Bad Task --dir ../../etc",
        args=["Bad", "Task", "--dir", "../../etc"],
    )
    update_sg_oob.effective_chat.type = "supergroup"
    update_sg_oob.effective_chat.is_forum = True

    with (
        patch("src.agentapi.delete_conversation", new_callable=AsyncMock) as mock_delete,
        patch("src.tasks.topic_queue.drain", new_callable=AsyncMock) as mock_drain,
    ):
        await commands.new_handler(update_sg_oob, context_sg_oob)

        context_sg_oob.bot.create_forum_topic.assert_not_called()
        mock_drain.assert_not_called()
        mock_delete.assert_not_called()

        topic_sg = await db.get_topic(supergroup_chat_id, supergroup_thread_id, db_path=tmp_db_path)
        assert topic_sg is not None
        assert topic_sg["conversation_id"] == "conv-keep"

        update_sg_oob.message.reply_text.assert_called_once()
        reply_oob = update_sg_oob.message.reply_text.call_args[0][0]
        assert "Workspace binding rejected" in reply_oob

    # Supergroup out-of-bounds: /new Fail --dir /etc
    update_sg_etc, context_sg_etc = make_mock_update(
        user_id=123,
        chat_id=supergroup_chat_id,
        thread_id=supergroup_thread_id,
        text="/new Fail --dir /etc",
        args=["Fail", "--dir", "/etc"],
    )
    update_sg_etc.effective_chat.type = "supergroup"
    update_sg_etc.effective_chat.is_forum = True

    with (
        patch("src.agentapi.delete_conversation", new_callable=AsyncMock) as mock_delete,
        patch("src.tasks.topic_queue.drain", new_callable=AsyncMock) as mock_drain,
    ):
        await commands.new_handler(update_sg_etc, context_sg_etc)

        context_sg_etc.bot.create_forum_topic.assert_not_called()
        mock_drain.assert_not_called()
        mock_delete.assert_not_called()

        topic_sg = await db.get_topic(supergroup_chat_id, supergroup_thread_id, db_path=tmp_db_path)
        assert topic_sg is not None
        assert topic_sg["conversation_id"] == "conv-keep"

        update_sg_etc.message.reply_text.assert_called_once()
        reply_etc = update_sg_etc.message.reply_text.call_args[0][0]
        assert "Workspace binding rejected" in reply_etc

    # 2. Supergroup missing directory without --create: /new Typo Task --dir missing-dir
    missing_dir = ws_root / "missing-dir"
    assert not missing_dir.exists()

    update_sg_missing, context_sg_missing = make_mock_update(
        user_id=123,
        chat_id=supergroup_chat_id,
        thread_id=supergroup_thread_id,
        text="/new Typo Task --dir missing-dir",
        args=["Typo", "Task", "--dir", "missing-dir"],
    )
    update_sg_missing.effective_chat.type = "supergroup"
    update_sg_missing.effective_chat.is_forum = True

    with (
        patch("src.agentapi.delete_conversation", new_callable=AsyncMock) as mock_delete,
        patch("src.tasks.topic_queue.drain", new_callable=AsyncMock) as mock_drain,
    ):
        await commands.new_handler(update_sg_missing, context_sg_missing)

        context_sg_missing.bot.create_forum_topic.assert_not_called()
        mock_drain.assert_not_called()
        mock_delete.assert_not_called()

        assert not missing_dir.exists()

        topic_sg = await db.get_topic(supergroup_chat_id, supergroup_thread_id, db_path=tmp_db_path)
        assert topic_sg is not None
        assert topic_sg["conversation_id"] == "conv-keep"

        update_sg_missing.message.reply_text.assert_called_once()
        reply_missing = update_sg_missing.message.reply_text.call_args[0][0]
        assert "does not exist" in reply_missing
        assert "--create" in reply_missing
        assert "/new Typo Task --dir missing-dir --create" in reply_missing

    # 3. Flat DM out-of-bounds: /new Bad Task --dir ../../etc
    update_flat_oob, context_flat_oob = make_mock_update(
        user_id=101,
        chat_id=flat_chat_id,
        thread_id=0,
        text="/new Bad Task --dir ../../etc",
        args=["Bad", "Task", "--dir", "../../etc"],
    )
    update_flat_oob.effective_chat.type = "private"
    update_flat_oob.effective_chat.is_forum = False

    with (
        patch("src.agentapi.delete_conversation", new_callable=AsyncMock) as mock_delete,
        patch("src.tasks.topic_queue.drain", new_callable=AsyncMock) as mock_drain,
    ):
        await commands.new_handler(update_flat_oob, context_flat_oob)

        context_flat_oob.bot.create_forum_topic.assert_not_called()
        mock_drain.assert_not_called()
        mock_delete.assert_not_called()

        topic_flat = await db.get_topic(flat_chat_id, 0, db_path=tmp_db_path)
        assert topic_flat is not None
        assert topic_flat["conversation_id"] == "conv-keep"

        update_flat_oob.message.reply_text.assert_called_once()
        reply_flat_oob = update_flat_oob.message.reply_text.call_args[0][0]
        assert "Workspace binding rejected" in reply_flat_oob

    # 4. Flat DM missing directory without --create: /new Typo Task --dir missing-dir
    update_flat_missing, context_flat_missing = make_mock_update(
        user_id=101,
        chat_id=flat_chat_id,
        thread_id=0,
        text="/new Typo Task --dir missing-dir",
        args=["Typo", "Task", "--dir", "missing-dir"],
    )
    update_flat_missing.effective_chat.type = "private"
    update_flat_missing.effective_chat.is_forum = False

    with (
        patch("src.agentapi.delete_conversation", new_callable=AsyncMock) as mock_delete,
        patch("src.tasks.topic_queue.drain", new_callable=AsyncMock) as mock_drain,
    ):
        await commands.new_handler(update_flat_missing, context_flat_missing)

        context_flat_missing.bot.create_forum_topic.assert_not_called()
        mock_drain.assert_not_called()
        mock_delete.assert_not_called()

        assert not missing_dir.exists()

        topic_flat = await db.get_topic(flat_chat_id, 0, db_path=tmp_db_path)
        assert topic_flat is not None
        assert topic_flat["conversation_id"] == "conv-keep"

        update_flat_missing.message.reply_text.assert_called_once()
        reply_flat_missing = update_flat_missing.message.reply_text.call_args[0][0]
        assert "does not exist" in reply_flat_missing
        assert "--create" in reply_flat_missing
        assert "/new Typo Task --dir missing-dir --create" in reply_flat_missing

    # 5. Supergroup symlink escaping WORKSPACE_ROOT
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir(parents=True, exist_ok=True)
    symlink_escape = ws_root / "symlink_escape"
    symlink_escape.symlink_to(outside_dir)

    update_sg_symlink, context_sg_symlink = make_mock_update(
        user_id=123,
        chat_id=supergroup_chat_id,
        thread_id=supergroup_thread_id,
        text="/new Escape Symlink --dir symlink_escape",
        args=["Escape", "Symlink", "--dir", "symlink_escape"],
    )
    update_sg_symlink.effective_chat.type = "supergroup"
    update_sg_symlink.effective_chat.is_forum = True

    with (
        patch("src.agentapi.delete_conversation", new_callable=AsyncMock) as mock_delete,
        patch("src.tasks.topic_queue.drain", new_callable=AsyncMock) as mock_drain,
    ):
        await commands.new_handler(update_sg_symlink, context_sg_symlink)
        context_sg_symlink.bot.create_forum_topic.assert_not_called()
        mock_drain.assert_not_called()
        mock_delete.assert_not_called()
        update_sg_symlink.message.reply_text.assert_called_once()
        assert "Workspace binding rejected" in update_sg_symlink.message.reply_text.call_args[0][0]

    # 6. Flat DM symlink escaping WORKSPACE_ROOT
    update_flat_symlink, context_flat_symlink = make_mock_update(
        user_id=101,
        chat_id=flat_chat_id,
        thread_id=0,
        text="/new Escape Symlink --dir symlink_escape",
        args=["Escape", "Symlink", "--dir", "symlink_escape"],
    )
    update_flat_symlink.effective_chat.type = "private"
    update_flat_symlink.effective_chat.is_forum = False

    with (
        patch("src.agentapi.delete_conversation", new_callable=AsyncMock) as mock_delete,
        patch("src.tasks.topic_queue.drain", new_callable=AsyncMock) as mock_drain,
    ):
        await commands.new_handler(update_flat_symlink, context_flat_symlink)
        context_flat_symlink.bot.create_forum_topic.assert_not_called()
        mock_drain.assert_not_called()
        mock_delete.assert_not_called()
        update_flat_symlink.message.reply_text.assert_called_once()
        assert "Workspace binding rejected" in update_flat_symlink.message.reply_text.call_args[0][0]

    # 7. Supergroup and Flat DM relative path traversal tricks
    for chat, thread, is_priv in [
        (supergroup_chat_id, supergroup_thread_id, False),
        (flat_chat_id, 0, True),
    ]:
        u_trav, c_trav = make_mock_update(
            user_id=123 if not is_priv else 101,
            chat_id=chat,
            thread_id=thread,
            text="/new Traversal --dir backend/../../outside",
            args=["Traversal", "--dir", "backend/../../outside"],
        )
        if is_priv:
            u_trav.effective_chat.type = "private"
            u_trav.effective_chat.is_forum = False
        else:
            u_trav.effective_chat.type = "supergroup"
            u_trav.effective_chat.is_forum = True

        with (
            patch("src.agentapi.delete_conversation", new_callable=AsyncMock) as mock_delete,
            patch("src.tasks.topic_queue.drain", new_callable=AsyncMock) as mock_drain,
        ):
            await commands.new_handler(u_trav, c_trav)
            c_trav.bot.create_forum_topic.assert_not_called()
            mock_drain.assert_not_called()
            mock_delete.assert_not_called()
            u_trav.message.reply_text.assert_called_once()
            assert "Workspace binding rejected" in u_trav.message.reply_text.call_args[0][0]

    # 8. Broken symlink and file target fail closed
    broken_link = ws_root / "broken_link"
    broken_link.symlink_to(ws_root / "missing_target")
    u_brk, c_brk = make_mock_update(
        user_id=123,
        chat_id=supergroup_chat_id,
        thread_id=supergroup_thread_id,
        text="/new Broken --dir broken_link",
        args=["Broken", "--dir", "broken_link"],
    )
    u_brk.effective_chat.type = "supergroup"
    u_brk.effective_chat.is_forum = True
    with (
        patch("src.agentapi.delete_conversation", new_callable=AsyncMock) as mock_delete,
        patch("src.tasks.topic_queue.drain", new_callable=AsyncMock) as mock_drain,
    ):
        await commands.new_handler(u_brk, c_brk)
        c_brk.bot.create_forum_topic.assert_not_called()
        mock_drain.assert_not_called()
        mock_delete.assert_not_called()
        u_brk.message.reply_text.assert_called_once()
        assert "Workspace binding rejected" in u_brk.message.reply_text.call_args[0][0]

    regular_file = ws_root / "plain_file.txt"
    regular_file.write_text("not a directory")
    u_file, c_file = make_mock_update(
        user_id=123,
        chat_id=supergroup_chat_id,
        thread_id=supergroup_thread_id,
        text="/new FileTarget --dir plain_file.txt",
        args=["FileTarget", "--dir", "plain_file.txt"],
    )
    u_file.effective_chat.type = "supergroup"
    u_file.effective_chat.is_forum = True
    with (
        patch("src.agentapi.delete_conversation", new_callable=AsyncMock) as mock_delete,
        patch("src.tasks.topic_queue.drain", new_callable=AsyncMock) as mock_drain,
    ):
        await commands.new_handler(u_file, c_file)
        c_file.bot.create_forum_topic.assert_not_called()
        mock_drain.assert_not_called()
        mock_delete.assert_not_called()
        u_file.message.reply_text.assert_called_once()
        assert "Workspace binding rejected" in u_file.message.reply_text.call_args[0][0]

    # Invariant verification: Entire state database preserved intact without any mutations
    all_sg_topics = await db.list_topics(supergroup_chat_id, db_path=tmp_db_path)
    all_flat_topics = await db.list_topics(flat_chat_id, db_path=tmp_db_path)
    assert len(all_sg_topics) == 1
    assert len(all_flat_topics) == 1

    sg_final = all_sg_topics[0]
    assert sg_final["thread_id"] == supergroup_thread_id
    assert sg_final["topic_name"] == "Active Supergroup Session"
    assert sg_final["conversation_id"] == "conv-keep"
    assert sg_final["workspace_path"] == str(home_anchor)
    assert sg_final["model"] == "gemini-2.5-pro"
    assert sg_final["last_synced_step_index"] == 4

    flat_final = all_flat_topics[0]
    assert flat_final["thread_id"] == 0
    assert flat_final["topic_name"] == "Active Flat Session"
    assert flat_final["conversation_id"] == "conv-keep"
    assert flat_final["workspace_path"] == str(home_anchor)
    assert flat_final["model"] == "gemini-2.5-flash"
    assert flat_final["last_synced_step_index"] == 5


setattr(
    test_scenario_err_newdir_01_out_of_bounds_and_missing_dir_fail_closed,
    "ERR-NEWDIR-01",
    True,
)
setattr(
    test_scenario_err_newdir_01_out_of_bounds_and_missing_dir_fail_closed,
    "ERR_NEWDIR_01",
    True,
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cmd_text,cmd_args,is_forum,lock_single",
    [
        ("/new Task --dir", ["Task", "--dir"], True, False),
        ("/new --dir=", ["--dir="], True, False),
        ('/new Task --dir ""', ["Task", "--dir", ""], True, False),
        ('/new Task --dir "   "', ["Task", "--dir", "   "], True, False),
        ("/new Task --dir a --dir b", ["Task", "--dir", "a", "--dir", "b"], True, False),
        ("/new Task --create", ["Task", "--create"], True, False),
        ("/new Task --dir --create", ["Task", "--dir", "--create"], True, False),
        ("/new Task --dir backend", ["Task", "--dir", "backend"], True, True),
        ("/new Task --dir backend", ["Task", "--dir", "backend"], False, True),
    ],
)
async def test_scenario_err_newdir_02_malformed_flags_and_lock_single_project(
    cmd_text: str,
    cmd_args: list[str],
    is_forum: bool,
    lock_single: bool,
    tmp_db_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """[ERR-NEWDIR-02] Malformed /new --dir flags or LOCK_SINGLE_PROJECT=True fail closed cleanly."""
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
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", lock_single)
    monkeypatch.setattr(config, "ALLOW_DM_TOPICS", False)
    await db.init_db(tmp_db_path)

    chat_id = -1001234567890 if is_forum else 123
    origin_thread = 42 if is_forum else 0

    await db.save_topic(
        chat_id=chat_id,
        thread_id=origin_thread,
        topic_name="Existing Task",
        workspace_path=str(home_anchor),
        conversation_id="conv-keep",
        model="gemini-2.5-flash",
        last_synced_step_index=5,
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=origin_thread,
        text=cmd_text,
        args=cmd_args,
    )
    if is_forum:
        update.effective_chat.type = "supergroup"
        update.effective_chat.is_forum = True
    else:
        update.effective_chat.type = "private"
        update.effective_chat.is_forum = False

    context.bot.create_forum_topic = AsyncMock()

    with (
        patch("src.agentapi.delete_conversation", new_callable=AsyncMock) as mock_delete,
        patch("src.tasks.topic_queue.drain", new_callable=AsyncMock) as mock_drain,
    ):
        await commands.new_handler(update, context)

        context.bot.create_forum_topic.assert_not_called()
        mock_drain.assert_not_called()
        mock_delete.assert_not_called()

        update.message.reply_text.assert_called_once()
        reply_text = update.message.reply_text.call_args[0][0]
        if lock_single:
            assert "Single-Project Mode Active" in reply_text
            assert "`--dir` is disabled" in reply_text
        else:
            assert "⚠️ *Invalid `/new` Syntax*" in reply_text

        topic = await db.get_topic(chat_id, origin_thread, db_path=tmp_db_path)
        assert topic is not None
        assert topic["topic_name"] == "Existing Task"
        assert topic["conversation_id"] == "conv-keep"
        assert topic["last_synced_step_index"] == 5

        all_topics = await db.list_topics(chat_id, db_path=tmp_db_path)
        assert len(all_topics) == 1


setattr(
    test_scenario_err_newdir_02_malformed_flags_and_lock_single_project,
    "ERR-NEWDIR-02",
    True,
)
setattr(
    test_scenario_err_newdir_02_malformed_flags_and_lock_single_project,
    "ERR_NEWDIR_02",
    True,
)


@pytest.mark.asyncio
async def test_scenario_err_newdir_03_permission_error_and_telegram_create_topic_failure(
    tmp_db_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[ERR-NEWDIR-03] PermissionError during /new --dir --create or Telegram create_forum_topic failure preserves clean state."""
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
    monkeypatch.setattr(config, "ALLOW_DM_TOPICS", False)
    await db.init_db(tmp_db_path)

    chat_id = -1001234567890
    origin_thread = 50

    await db.save_topic(
        chat_id=chat_id,
        thread_id=origin_thread,
        topic_name="Existing Supergroup Task",
        workspace_path=str(home_anchor),
        conversation_id="conv-keep",
        model="gemini-2.5-flash",
        last_synced_step_index=3,
        db_path=tmp_db_path,
    )

    # 1. PermissionError during Path.mkdir in Supergroup
    update_1, context_1 = make_mock_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=origin_thread,
        text="/new Task --dir blocked --create",
        args=["Task", "--dir", "blocked", "--create"],
    )
    update_1.effective_chat.type = "supergroup"
    update_1.effective_chat.is_forum = True
    context_1.bot.create_forum_topic = AsyncMock()

    with (
        patch.object(Path, "mkdir", side_effect=PermissionError("Permission denied: cannot write")),
        patch("src.agentapi.delete_conversation", new_callable=AsyncMock) as mock_delete_1,
        patch("src.tasks.topic_queue.drain", new_callable=AsyncMock) as mock_drain_1,
    ):
        await commands.new_handler(update_1, context_1)

        context_1.bot.create_forum_topic.assert_not_called()
        mock_drain_1.assert_not_called()
        mock_delete_1.assert_not_called()

        update_1.message.reply_text.assert_called_once()
        reply_1 = update_1.message.reply_text.call_args[0][0]
        assert "❌ Failed to create directory" in reply_1
        assert "Permission denied" in reply_1

        topic = await db.get_topic(chat_id, origin_thread, db_path=tmp_db_path)
        assert topic is not None
        assert topic["conversation_id"] == "conv-keep"
        all_topics = await db.list_topics(chat_id, db_path=tmp_db_path)
        assert len(all_topics) == 1

    # 2. PermissionError during Path.mkdir in Flat DM
    flat_chat_id = 123
    await db.save_topic(
        chat_id=flat_chat_id,
        thread_id=0,
        topic_name="Flat Task",
        workspace_path=str(home_anchor),
        conversation_id="conv-flat-keep",
        model="gemini-2.5-flash",
        last_synced_step_index=2,
        db_path=tmp_db_path,
    )

    update_2, context_2 = make_mock_update(
        user_id=123,
        chat_id=flat_chat_id,
        thread_id=0,
        text="/new Task --dir blocked --create",
        args=["Task", "--dir", "blocked", "--create"],
    )
    update_2.effective_chat.type = "private"
    update_2.effective_chat.is_forum = False
    context_2.bot.create_forum_topic = AsyncMock()

    with (
        patch.object(Path, "mkdir", side_effect=PermissionError("Permission denied")),
        patch("src.agentapi.delete_conversation", new_callable=AsyncMock) as mock_delete_2,
        patch("src.tasks.topic_queue.drain", new_callable=AsyncMock) as mock_drain_2,
    ):
        await commands.new_handler(update_2, context_2)

        context_2.bot.create_forum_topic.assert_not_called()
        mock_drain_2.assert_not_called()
        mock_delete_2.assert_not_called()

        update_2.message.reply_text.assert_called_once()
        reply_2 = update_2.message.reply_text.call_args[0][0]
        assert "❌ Failed to create directory" in reply_2

        flat_topic = await db.get_topic(flat_chat_id, 0, db_path=tmp_db_path)
        assert flat_topic is not None
        assert flat_topic["conversation_id"] == "conv-flat-keep"

    # 3. Telegram create_forum_topic raises BadRequest after --dir resolves
    update_3, context_3 = make_mock_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=origin_thread,
        text="/new Task --dir backend",
        args=["Task", "--dir", "backend"],
    )
    update_3.effective_chat.type = "supergroup"
    update_3.effective_chat.is_forum = True
    context_3.bot.create_forum_topic = AsyncMock(side_effect=BadRequest("Chat_admin_required"))

    with (
        patch("src.agentapi.delete_conversation", new_callable=AsyncMock) as mock_delete_3,
        patch("src.tasks.topic_queue.drain", new_callable=AsyncMock) as mock_drain_3,
    ):
        await commands.new_handler(update_3, context_3)

        context_3.bot.create_forum_topic.assert_awaited_once_with(chat_id=chat_id, name="Task")
        mock_drain_3.assert_not_called()
        mock_delete_3.assert_not_called()

        update_3.message.reply_text.assert_called_once()
        reply_3 = update_3.message.reply_text.call_args[0][0]
        assert "⚠️ Failed to create topic session" in reply_3

        all_topics = await db.list_topics(chat_id, db_path=tmp_db_path)
        assert len(all_topics) == 1
        topic = await db.get_topic(chat_id, origin_thread, db_path=tmp_db_path)
        assert topic is not None
        assert topic["conversation_id"] == "conv-keep"

    # 4. Telegram create_forum_topic raises NetworkError after --dir resolves
    update_4, context_4 = make_mock_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=origin_thread,
        text="/new Task --dir backend",
        args=["Task", "--dir", "backend"],
    )
    update_4.effective_chat.type = "supergroup"
    update_4.effective_chat.is_forum = True
    context_4.bot.create_forum_topic = AsyncMock(
        side_effect=NetworkError("Connection reset by peer")
    )

    with (
        patch("src.agentapi.delete_conversation", new_callable=AsyncMock) as mock_delete_4,
        patch("src.tasks.topic_queue.drain", new_callable=AsyncMock) as mock_drain_4,
    ):
        await commands.new_handler(update_4, context_4)

        context_4.bot.create_forum_topic.assert_awaited_once_with(chat_id=chat_id, name="Task")
        mock_drain_4.assert_not_called()
        mock_delete_4.assert_not_called()

        update_4.message.reply_text.assert_called_once()
        reply_4 = update_4.message.reply_text.call_args[0][0]
        assert "Network timeout communicating with Telegram" in reply_4
        assert "Active Session preserved" in reply_4

        all_topics = await db.list_topics(chat_id, db_path=tmp_db_path)
        assert len(all_topics) == 1
        topic = await db.get_topic(chat_id, origin_thread, db_path=tmp_db_path)
        assert topic is not None
        assert topic["conversation_id"] == "conv-keep"

    # 5. Telegram create_forum_topic raises BadRequest when chat is not forum (is_threaded=False) but --dir resolves
    update_5, context_5 = make_mock_update(
        user_id=123,
        chat_id=chat_id,
        thread_id=origin_thread,
        text="/new Task --dir backend",
        args=["Task", "--dir", "backend"],
    )
    update_5.effective_chat.type = "supergroup"
    update_5.effective_chat.is_forum = False
    context_5.bot.create_forum_topic = AsyncMock(side_effect=BadRequest("Chat is not a forum"))

    with (
        patch("src.agentapi.delete_conversation", new_callable=AsyncMock) as mock_delete_5,
        patch("src.tasks.topic_queue.drain", new_callable=AsyncMock) as mock_drain_5,
    ):
        await commands.new_handler(update_5, context_5)

        context_5.bot.create_forum_topic.assert_awaited_once_with(chat_id=chat_id, name="Task")
        mock_drain_5.assert_not_called()
        mock_delete_5.assert_not_called()

        update_5.message.reply_text.assert_called_once()
        reply_5 = update_5.message.reply_text.call_args[0][0]
        assert "⚠️ Failed to create topic session" in reply_5

        all_topics = await db.list_topics(chat_id, db_path=tmp_db_path)
        assert len(all_topics) == 1
        topic = await db.get_topic(chat_id, origin_thread, db_path=tmp_db_path)
        assert topic is not None
        assert topic["conversation_id"] == "conv-keep"


setattr(
    test_scenario_err_newdir_03_permission_error_and_telegram_create_topic_failure,
    "ERR-NEWDIR-03",
    True,
)
setattr(
    test_scenario_err_newdir_03_permission_error_and_telegram_create_topic_failure,
    "ERR_NEWDIR_03",
    True,
)


@pytest.mark.asyncio
async def test_scenario_hub_bind_01_bare_bind_assistant_discovery(
    tmp_db_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[HUB-BIND-01] Bare /bind in an Assistant Hub appends Available Assistants listing without DB mutation."""
    user_home = tmp_path / "home"
    hub_root = user_home / "assistant-hub"
    (hub_root / "shared").mkdir(parents=True, exist_ok=True)
    (hub_root / "shared" / "USER.md").write_text("# User Profile\n", encoding="utf-8")
    (hub_root / "exchange").mkdir(parents=True, exist_ok=True)
    (hub_root / ".git").mkdir(parents=True, exist_ok=True)

    maya_rules = hub_root / "maya" / ".agents" / "rules"
    maya_rules.mkdir(parents=True, exist_ok=True)
    (maya_rules / "01-identity.md").write_text(
        "---\ntrigger: always_on\n---\n- Name: Maya\n- Role: Operations Strategist\n- Emoji: 🧭\n",
        encoding="utf-8",
    )

    researcher_rules = hub_root / "researcher" / ".agents" / "rules"
    researcher_rules.mkdir(parents=True, exist_ok=True)
    (researcher_rules / "01-identity.md").write_text(
        "---\ntrigger: always_on\n---\n- Name: Atlas\n- Role: Research Analyst\n- Emoji: 🔎\n",
        encoding="utf-8",
    )

    # Assistant missing emoji and role formats cleanly without stray spaces or empty parens
    writer_rules = hub_root / "writer" / ".agents" / "rules"
    writer_rules.mkdir(parents=True, exist_ok=True)
    (writer_rules / "01-identity.md").write_text(
        "- Name: Quill\n",
        encoding="utf-8",
    )

    home_anchor = tmp_path / "default_anchor"
    home_anchor.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", hub_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_anchor)
    monkeypatch.setattr(config, "ALLOWED_WORKSPACE_ROOTS", ())
    monkeypatch.setattr(config, "ASSISTANT_HUB_ROOT", None)
    monkeypatch.setattr(config, "EXCHANGE_DIR", None)
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(user_id=123, chat_id=-1001, thread_id=42, text="/bind")
    await commands.bind_handler(update, context)

    update.message.reply_text.assert_called_once()
    reply = update.message.reply_text.call_args[0][0]
    assert str(home_anchor.resolve()) in reply or str(home_anchor) in reply
    assert str(hub_root.resolve()) in reply or str(hub_root) in reply
    assert "Allowed Containment Roots" in reply
    assert "Available Assistants" in reply
    assert "maya" in reply
    assert "🧭 Maya (Operations Strategist)" in reply
    assert "researcher" in reply
    assert "🔎 Atlas (Research Analyst)" in reply
    assert "`writer` — Quill\n" in reply
    assert "Quill ()" not in reply
    assert "`shared`" not in reply
    assert "`exchange`" not in reply
    assert "`.git`" not in reply
    assert await db.get_topic(-1001, 42, db_path=tmp_db_path) is None

    # Non-hub workspace omits Available Assistants cleanly
    plain_ws = tmp_path / "plain_ws"
    (plain_ws / "alpha").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", plain_ws)
    update_non_hub, context_non_hub = make_mock_update(
        user_id=123, chat_id=-1001, thread_id=42, text="/bind"
    )
    await commands.bind_handler(update_non_hub, context_non_hub)
    reply_non_hub = update_non_hub.message.reply_text.call_args[0][0]
    assert "Available Assistants" not in reply_non_hub

    # Empty hub (shared/USER.md only, no assistants) omits Available Assistants cleanly
    empty_hub = tmp_path / "empty_hub"
    (empty_hub / "shared").mkdir(parents=True, exist_ok=True)
    (empty_hub / "shared" / "USER.md").write_text("# User\n", encoding="utf-8")
    monkeypatch.setattr(config, "WORKSPACE_ROOT", empty_hub)
    update_empty_hub, context_empty_hub = make_mock_update(
        user_id=123, chat_id=-1001, thread_id=42, text="/bind"
    )
    await commands.bind_handler(update_empty_hub, context_empty_hub)
    reply_empty_hub = update_empty_hub.message.reply_text.call_args[0][0]
    assert "Available Assistants" not in reply_empty_hub


setattr(test_scenario_hub_bind_01_bare_bind_assistant_discovery, "HUB-BIND-01", True)


@pytest.mark.asyncio
async def test_scenario_hub_bind_02_topic_scoped_start_and_role_neutral_copy(
    tmp_db_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[HUB-BIND-02] Topic-scoped /start resolves bound Agent Profile with Emoji, Role, and role-neutral copy."""
    user_home = tmp_path / "home"
    hub_root = user_home / "assistant-hub"
    maya_dir = hub_root / "maya"
    maya_rules = maya_dir / ".agents" / "rules"
    maya_rules.mkdir(parents=True, exist_ok=True)
    (maya_rules / "01-identity.md").write_text(
        "---\ntrigger: always_on\n---\n- Name: Maya\n- Role: Operations Strategist\n- Emoji: 🧭\n",
        encoding="utf-8",
    )

    home_anchor = tmp_path / "default_anchor"
    home_anchor.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", hub_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_anchor)
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=-1001,
        thread_id=42,
        topic_name="Maya Ops",
        workspace_path=str(maya_dir.resolve()),
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(user_id=123, chat_id=-1001, thread_id=42, text="/start")
    await commands.start_handler(update, context)

    update.message.reply_text.assert_called_once()
    reply = update.message.reply_text.call_args[0][0]
    assert "🧭" in reply
    assert "Maya" in reply
    assert "Operations Strategist" in reply
    assert "maya" in reply
    assert home_anchor.name not in reply
    assert "coding instructions" not in reply.lower()


setattr(test_scenario_hub_bind_02_topic_scoped_start_and_role_neutral_copy, "HUB-BIND-02", True)


@pytest.mark.asyncio
async def test_scenario_hub_bind_03_status_vibe_identity_source_and_context_diagnostics(
    tmp_db_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[HUB-BIND-03] /status surfaces Vibe, Identity Source, and passive Lightweight Native context diagnostics."""
    user_home = tmp_path / "home"
    hub_root = user_home / "assistant-hub"
    shared_dir = hub_root / "shared"
    shared_dir.mkdir(parents=True, exist_ok=True)
    (shared_dir / "USER.md").write_text("# User\n", encoding="utf-8")
    (shared_dir / "BUSINESS.md").write_text("# Business\n", encoding="utf-8")

    maya_dir = hub_root / "maya"
    maya_rules = maya_dir / ".agents" / "rules"
    maya_rules.mkdir(parents=True, exist_ok=True)
    (maya_rules / "01-identity.md").write_text(
        "---\ntrigger: always_on\n---\n- Name: Maya\n- Role: Operations Strategist\n- Vibe: Crisp & executive\n- Emoji: 🧭\n",
        encoding="utf-8",
    )
    (maya_rules / "02-soul.md").write_text("# Soul\n", encoding="utf-8")
    (maya_rules / "03-handoff.md").write_text("# Handoff\n", encoding="utf-8")
    (maya_dir / ".agents" / "skills.json").write_text('{"skills": []}\n', encoding="utf-8")
    (maya_dir / "AGENTS.md").write_text(
        "# Maya\n@[User](../shared/USER.md)\n@[Business](../shared/BUSINESS.md)\n",
        encoding="utf-8",
    )

    home_anchor = tmp_path / "default_anchor"
    home_anchor.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", hub_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_anchor)
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=-1001,
        thread_id=42,
        topic_name="Maya Topic",
        workspace_path=str(maya_dir.resolve()),
        db_path=tmp_db_path,
    )

    update, context = make_mock_update(user_id=123, chat_id=-1001, thread_id=42, text="/status")
    await commands.status_handler(update, context)

    update.message.reply_text.assert_called_once()
    reply = update.message.reply_text.call_args[0][0]
    assert "Vibe:" in reply
    assert "Crisp & executive" in reply
    assert "Identity Source:" in reply
    assert "identity_rule" in reply
    assert "USER.md" in reply
    assert "BUSINESS.md" in reply
    assert "03-handoff.md" in reply
    assert "skills.json" in reply


setattr(
    test_scenario_hub_bind_03_status_vibe_identity_source_and_context_diagnostics,
    "HUB-BIND-03",
    True,
)


@pytest.mark.asyncio
async def test_scenario_hub_bind_04_bind_and_new_banners_include_agent_profile(
    tmp_db_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[HUB-BIND-04] /bind confirmation and /new welcome banners include resolved Agent Profile for identity_rule and soul workspaces."""
    user_home = tmp_path / "home"
    hub_root = user_home / "assistant-hub"
    (hub_root / "shared").mkdir(parents=True, exist_ok=True)
    (hub_root / "shared" / "USER.md").write_text("# User\n", encoding="utf-8")

    maya_dir = hub_root / "maya"
    maya_rules = maya_dir / ".agents" / "rules"
    maya_rules.mkdir(parents=True, exist_ok=True)
    (maya_rules / "01-identity.md").write_text(
        "- Name: Maya\n- Role: Operations Strategist\n- Emoji: 🧭\n",
        encoding="utf-8",
    )

    soul_dir = hub_root / "strategist"
    (soul_dir / ".agents" / "identity").mkdir(parents=True, exist_ok=True)
    (soul_dir / ".agents" / "identity" / "SOUL.md").write_text(
        "# Identity & Archetype\nStrategy Lead - Growth Specialist\n",
        encoding="utf-8",
    )

    home_anchor = tmp_path / "default_anchor"
    home_anchor.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", hub_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_anchor)
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    monkeypatch.setattr(config, "ALLOW_DM_TOPICS", False)
    await db.init_db(tmp_db_path)

    # 1. /bind maya confirmation
    update_bind, context_bind = make_mock_update(
        user_id=123,
        chat_id=-1001,
        thread_id=42,
        text="/bind maya",
        args=["maya"],
    )
    await commands.bind_handler(update_bind, context_bind)
    bind_reply = update_bind.message.reply_text.call_args[0][0]
    assert "maya" in bind_reply
    assert "🧭 Maya (Operations Strategist)" in bind_reply

    # 2. /new Weekly Review --dir maya in Forum Supergroup
    update_new_sg, context_new_sg = make_mock_update(
        user_id=123,
        chat_id=-1001,
        thread_id=0,
        text="/new Weekly Review --dir maya",
        args=["Weekly", "Review", "--dir", "maya"],
    )
    update_new_sg.effective_chat.type = "supergroup"
    update_new_sg.effective_chat.is_forum = True
    mock_topic = MagicMock()
    mock_topic.message_thread_id = 108
    context_new_sg.bot.create_forum_topic = AsyncMock(return_value=mock_topic)

    with patch("src.handlers.commands.deliver_text", new_callable=AsyncMock) as mock_deliver:
        await commands.new_handler(update_new_sg, context_new_sg)
        mock_deliver.assert_awaited_once()
        welcome_banner = mock_deliver.call_args[0][3]
        assert "maya" in welcome_banner
        assert "🧭 Maya (Operations Strategist)" in welcome_banner

    # 3. /new Review --dir strategist (SOUL.md) in 1-on-1 Flat DM
    update_new_dm, context_new_dm = make_mock_update(
        user_id=123,
        chat_id=123,
        thread_id=0,
        text="/new Review --dir strategist",
        args=["Review", "--dir", "strategist"],
    )
    update_new_dm.effective_chat.type = "private"
    update_new_dm.effective_chat.is_forum = False
    await commands.new_handler(update_new_dm, context_new_dm)
    dm_banner = update_new_dm.message.reply_text.call_args[0][0]
    assert "strategist" in dm_banner
    assert "Strategy Lead (Growth Specialist)" in dm_banner

    # 4. bind_callback_handler confirmation includes resolved AgentProfile when present
    from src.workspace import PendingBindTracker

    PendingBindTracker.clear()
    req = PendingBindTracker.register(
        chat_id=-1001,
        thread_id=99,
        user_id=123,
        target_path=maya_dir.resolve(),
    )
    cb_update = MagicMock(spec=Update)
    cb_update.effective_user = MagicMock(spec=User, id=123)
    cb_update.effective_chat = MagicMock(spec=Chat, id=-1001)
    cb_query = MagicMock()
    cb_query.data = f"bind_confirm:{req.token}"
    cb_query.message = MagicMock(spec=Message)
    cb_query.message.message_thread_id = 99
    cb_query.answer = AsyncMock()
    cb_query.edit_message_text = AsyncMock()
    cb_update.callback_query = cb_query
    cb_context = MagicMock()
    cb_context.bot_data = {}

    await commands.bind_callback_handler(cb_update, cb_context)
    cb_query.edit_message_text.assert_awaited_once()
    cb_confirm_msg = cb_query.edit_message_text.call_args[0][0]
    assert "maya" in cb_confirm_msg
    assert "🧭 Maya (Operations Strategist)" in cb_confirm_msg


setattr(test_scenario_hub_bind_04_bind_and_new_banners_include_agent_profile, "HUB-BIND-04", True)


@pytest.mark.asyncio
async def test_scenario_edge_hub_bind_01_concurrent_topics_isolated_profiles(
    tmp_db_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[EDGE-HUB-BIND-01] Concurrent Topics bound to distinct assistants resolve isolated Agent Profiles on /start and /status without bleed."""
    user_home = tmp_path / "home"
    hub_root = user_home / "assistant-hub"

    maya_dir = hub_root / "maya"
    (maya_dir / ".agents" / "rules").mkdir(parents=True, exist_ok=True)
    (maya_dir / ".agents" / "rules" / "01-identity.md").write_text(
        "- Name: Maya\n- Role: Operations Strategist\n- Emoji: 🧭\n",
        encoding="utf-8",
    )

    atlas_dir = hub_root / "atlas"
    (atlas_dir / ".agents" / "rules").mkdir(parents=True, exist_ok=True)
    (atlas_dir / ".agents" / "rules" / "01-identity.md").write_text(
        "- Name: Atlas\n- Role: Research Analyst\n- Emoji: 🔎\n",
        encoding="utf-8",
    )

    home_anchor = tmp_path / "default_anchor"
    (home_anchor / ".agents" / "identity").mkdir(parents=True, exist_ok=True)
    (home_anchor / ".agents" / "identity" / "SOUL.md").write_text(
        "# Identity & Archetype\nHome Anchor Agent - Core Workspace\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(config, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", hub_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_anchor)
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    await db.init_db(tmp_db_path)

    await db.save_topic(
        chat_id=-1001,
        thread_id=42,
        topic_name="Maya Thread",
        workspace_path=str(maya_dir.resolve()),
        db_path=tmp_db_path,
    )
    await db.save_topic(
        chat_id=-1001,
        thread_id=43,
        topic_name="Atlas Thread",
        workspace_path=str(atlas_dir.resolve()),
        db_path=tmp_db_path,
    )

    for tid, expected_name, unexpected_names in (
        (42, "Maya", ("Atlas", "Home Anchor Agent")),
        (43, "Atlas", ("Maya", "Home Anchor Agent")),
        (44, "Home Anchor Agent", ("Maya", "Atlas")),
    ):
        u_start, c_start = make_mock_update(user_id=123, chat_id=-1001, thread_id=tid, text="/start")
        await commands.start_handler(u_start, c_start)
        start_reply = u_start.message.reply_text.call_args[0][0]
        assert expected_name in start_reply
        for other in unexpected_names:
            assert other not in start_reply

        u_status, c_status = make_mock_update(
            user_id=123, chat_id=-1001, thread_id=tid, text="/status"
        )
        await commands.status_handler(u_status, c_status)
        status_reply = u_status.message.reply_text.call_args[0][0]
        assert expected_name in status_reply
        for other in unexpected_names:
            assert other not in status_reply

    assert await db.get_topic(-1001, 44, db_path=tmp_db_path) is None


setattr(test_scenario_edge_hub_bind_01_concurrent_topics_isolated_profiles, "EDGE-HUB-BIND-01", True)


@pytest.mark.asyncio
async def test_scenario_edge_hub_bind_02_start_root_deleted_dir_and_db_error_degradation(
    tmp_db_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[EDGE-HUB-BIND-02] /start on Forum Supergroup Threaded Root, deleted bound directory, or unavailable State Database degrades gracefully."""
    import sqlite3

    user_home = tmp_path / "home"
    hub_root = user_home / "assistant-hub"
    deleted_dir = hub_root / "deleted-agent"
    deleted_dir.mkdir(parents=True, exist_ok=True)

    home_anchor = tmp_path / "default_anchor"
    (home_anchor / ".agents" / "identity").mkdir(parents=True, exist_ok=True)
    (home_anchor / ".agents" / "identity" / "SOUL.md").write_text(
        "# Identity & Archetype\nFallback Anchor - General Assistant\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(config, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", hub_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_anchor)
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    await db.init_db(tmp_db_path)

    # Case (a): Forum Supergroup Threaded Root (thread_id=0) falls back to PROJECT_DIR
    update_root, context_root = make_mock_update(
        user_id=123, chat_id=-1001, thread_id=0, text="/start"
    )
    update_root.effective_chat.type = "supergroup"
    update_root.effective_chat.is_forum = True
    await commands.start_handler(update_root, context_root)
    root_reply = update_root.message.reply_text.call_args[0][0]
    assert "Fallback Anchor" in root_reply
    assert await db.get_topic(-1001, 0, db_path=tmp_db_path) is None

    # Case (b): Topic 42 bound to deleted directory degrades to formatted basename without recreating dir
    await db.save_topic(
        chat_id=-1001,
        thread_id=42,
        topic_name="Deleted Agent Topic",
        workspace_path=str(deleted_dir.resolve()),
        db_path=tmp_db_path,
    )
    deleted_dir.rmdir()
    assert not deleted_dir.exists()

    update_del, context_del = make_mock_update(
        user_id=123, chat_id=-1001, thread_id=42, text="/start"
    )
    await commands.start_handler(update_del, context_del)
    del_reply = update_del.message.reply_text.call_args[0][0]
    assert "Deleted Agent" in del_reply
    assert "coding instructions" not in del_reply.lower()
    assert not deleted_dir.exists()

    # Case (c): db.get_topic raises sqlite3.OperationalError -> graceful fallback to PROJECT_DIR
    update_err, context_err = make_mock_update(
        user_id=123, chat_id=-1001, thread_id=42, text="/start"
    )
    monkeypatch.setattr(
        db,
        "get_topic",
        AsyncMock(side_effect=sqlite3.OperationalError("no such table: topics")),
    )
    await commands.start_handler(update_err, context_err)
    err_reply = update_err.message.reply_text.call_args[0][0]
    assert "Fallback Anchor" in err_reply


setattr(
    test_scenario_edge_hub_bind_02_start_root_deleted_dir_and_db_error_degradation,
    "EDGE-HUB-BIND-02",
    True,
)


@pytest.mark.asyncio
async def test_scenario_err_hub_bind_01_reserved_hub_dirs_and_broken_includes(
    tmp_db_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[ERR-HUB-BIND-01] /bind and /new --dir targeting Reserved Hub Directories fail closed and /status surfaces broken include warnings safely."""
    from src.workspace import PendingBindTracker

    user_home = tmp_path / "home"
    hub_root = user_home / "assistant-hub"
    (hub_root / "shared").mkdir(parents=True, exist_ok=True)
    (hub_root / "shared" / "USER.md").write_text("# User\n", encoding="utf-8")

    maya_dir = hub_root / "maya"
    (maya_dir / ".agents" / "rules").mkdir(parents=True, exist_ok=True)
    (maya_dir / ".agents" / "rules" / "01-identity.md").write_text(
        "- Name: Maya\n- Role: Operations Strategist\n- Emoji: 🧭\n",
        encoding="utf-8",
    )
    missing_business_path = "/srv/hub/shared/MISSING_BUSINESS.md"
    (maya_dir / "AGENTS.md").write_text(
        f"# Maya\n@[Business]({missing_business_path})\n",
        encoding="utf-8",
    )

    home_anchor = tmp_path / "default_anchor"
    home_anchor.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "USER_HOME_DIR", user_home)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", hub_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_anchor)
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    await db.init_db(tmp_db_path)
    PendingBindTracker.clear()

    # 1. /bind shared and /bind exchange fail closed without Confirmation Gate or DB mutation
    for reserved in ("shared", "exchange"):
        u_bind, c_bind = make_mock_update(
            user_id=123,
            chat_id=-1001,
            thread_id=42,
            text=f"/bind {reserved}",
            args=[reserved],
        )
        await commands.bind_handler(u_bind, c_bind)
        bind_reply = u_bind.message.reply_text.call_args[0][0]
        assert "Workspace binding rejected" in bind_reply
        assert PendingBindTracker.get_pending(-1001, 42) is None
        assert await db.get_topic(-1001, 42, db_path=tmp_db_path) is None
    assert not (hub_root / "exchange").exists()

    # 2. /new Review --dir shared and /new Review --dir exchange fail closed without topic creation or DB mutation
    for reserved in ("shared", "exchange"):
        u_new, c_new = make_mock_update(
            user_id=123,
            chat_id=-1001,
            thread_id=0,
            text=f"/new Review --dir {reserved}",
            args=["Review", "--dir", reserved],
        )
        u_new.effective_chat.type = "supergroup"
        u_new.effective_chat.is_forum = True
        await commands.new_handler(u_new, c_new)
        c_new.bot.create_forum_topic.assert_not_called()
        new_reply = u_new.message.reply_text.call_args[0][0]
        assert "Workspace binding rejected" in new_reply
        assert await db.list_topics(-1001, db_path=tmp_db_path) == []
    assert not (hub_root / "exchange").exists()

    # 3. /status in Topic 42 bound to maya surfaces broken/missing include warning safely
    await db.save_topic(
        chat_id=-1001,
        thread_id=42,
        topic_name="Maya Topic",
        workspace_path=str(maya_dir.resolve()),
        db_path=tmp_db_path,
    )
    u_status, c_status = make_mock_update(user_id=123, chat_id=-1001, thread_id=42, text="/status")
    await commands.status_handler(u_status, c_status)
    status_reply = u_status.message.reply_text.call_args[0][0]
    assert "MISSING_BUSINESS.md" in status_reply
    assert "⚠️" in status_reply


setattr(test_scenario_err_hub_bind_01_reserved_hub_dirs_and_broken_includes, "ERR-HUB-BIND-01", True)
