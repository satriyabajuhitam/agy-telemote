from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from telegram import Update, User, Chat, Message
from telegram.constants import ParseMode
from telegram.error import BadRequest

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

    update, context = make_mock_update(user_id=123, chat_id=777, thread_id=0, text="/new Auth Feature", args=["Auth", "Feature"])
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
        db_path=tmp_db_path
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
    assert "Disk Free:" in reply_text
    assert "Active Agent Tasks:" in reply_text
    assert "Queued Tasks:" in reply_text
    assert "Whisper STT:" in reply_text


@pytest.mark.asyncio
async def test_status_handler_markdown_bad_request_fallback(tmp_db_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(user_id=123, chat_id=777, thread_id=0, text="/status")
    update.message.reply_text.side_effect = [
        BadRequest("Can't parse entities"),
        AsyncMock()
    ]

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

    with patch("src.tasks.registry.dispatch", new=AsyncMock()):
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

    with patch("src.tasks.registry.dispatch", new=AsyncMock()):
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

    update, context = make_mock_update(user_id=123, chat_id=777, thread_id=0, text="/new feat_auth_oauth2", args=["feat_auth_oauth2"])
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

    monkeypatch.setattr(projects, "get_or_create_project_id", MagicMock(side_effect=RuntimeError("Disk failure")))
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

    update, context = make_mock_update(user_id=123, chat_id=777, thread_id=202, text="/model pro", args=["pro"])
    await commands.model_handler(update, context)

    saved = await db.get_topic(777, 202, db_path=tmp_db_path)
    assert saved is not None
    assert saved["model"] == "pro"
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
    query.data = "model_select:flash_lite"
    query.message = MagicMock(spec=Message)
    query.message.message_thread_id = 303
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock()
    update.callback_query = query
    context = MagicMock()

    await commands.model_callback_handler(update, context)

    saved = await db.get_topic(777, 303, db_path=tmp_db_path)
    assert saved is not None
    assert saved["model"] == "flash_lite"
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
        db_path=tmp_db_path
    )

    update, context = make_mock_update(user_id=123, chat_id=777, thread_id=404, text="/delete")
    await commands.delete_handler(update, context)

    saved = await db.get_topic(777, 404, db_path=tmp_db_path)
    assert saved is None
    context.bot.send_message.assert_called_once()
    msg_text = context.bot.send_message.call_args[1]["text"]
    assert "`feat_payment_gateway`" in msg_text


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

    monkeypatch.setattr(stt, "transcribe_audio", AsyncMock(return_value="check_file_syntax and test_run"))

    with patch("src.tasks.registry.dispatch", new=AsyncMock()) as mock_dispatch:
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
        with patch("src.tasks.registry.dispatch", new=AsyncMock()) as mock_dispatch:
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

    update, context = make_mock_update(user_id=123, chat_id=777, thread_id=10, text="/model", args=[])
    await commands.model_handler(update, context)

    update.message.reply_text.assert_called_once()
    kwargs = update.message.reply_text.call_args[1]
    assert "reply_markup" in kwargs
    reply_markup = kwargs["reply_markup"]
    assert reply_markup is not None
    button_callbacks = [
        btn.callback_data
        for row in reply_markup.inline_keyboard
        for btn in row
    ]
    assert "model_select:flash_lite" in button_callbacks
    assert "model_select:flash" in button_callbacks
    assert "model_select:pro" in button_callbacks


@pytest.mark.asyncio
async def test_model_handler_menu_keyboard_preservation_on_fallback(tmp_db_path, monkeypatch):
    """Verifies that safe_reply preserves reply_markup when falling back from Markdown to plain text."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(user_id=123, chat_id=777, thread_id=10, text="/model", args=[])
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


def test_no_redundant_badrequest_reply_wrappers_in_commands():
    """Audits src/handlers/commands.py AST to guarantee zero BadRequest wrappers or direct reply_text calls."""
    import ast

    commands_file = Path("src/handlers/commands.py")
    tree = ast.parse(commands_file.read_text(encoding="utf-8"))

    # Assert no BadRequest imports
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                assert alias.name != "BadRequest", "BadRequest should not be imported in commands.py"

    # Assert no try ... except BadRequest blocks
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler):
            if isinstance(node.type, ast.Name):
                assert node.type.id != "BadRequest", "try ... except BadRequest must be eliminated"

    # Assert no direct update.message.reply_text calls (all should use safe_reply)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "reply_text":
                pytest.fail("Direct message.reply_text call found in commands.py; must use safe_reply instead")


@pytest.mark.asyncio
async def test_stop_handler_active_and_drained(monkeypatch):
    """Verifies stop_handler replies properly when both active task and queued tasks are cancelled."""
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    update, context = make_mock_update(user_id=123, chat_id=777, thread_id=10, text="/stop")

    with (
        patch("src.tasks.registry.is_active", return_value=True),
        patch("src.tasks.registry.drain", new=AsyncMock(return_value=2)) as mock_drain,
    ):
        await commands.stop_handler(update, context)
        mock_drain.assert_awaited_once_with(10)
        reply = update.message.reply_text.call_args[0][0]
        assert "Active task and 2 queued task(s) cancelled!" in reply


@pytest.mark.asyncio
async def test_stop_handler_only_drained(monkeypatch):
    """Verifies stop_handler replies properly when only queued tasks were drained."""
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    update, context = make_mock_update(user_id=123, chat_id=777, thread_id=10, text="/stop")

    with (
        patch("src.tasks.registry.is_active", return_value=False),
        patch("src.tasks.registry.drain", new=AsyncMock(return_value=3)) as mock_drain,
    ):
        await commands.stop_handler(update, context)
        mock_drain.assert_awaited_once_with(10)
        reply = update.message.reply_text.call_args[0][0]
        assert "3 queued task(s) cancelled." in reply


@pytest.mark.asyncio
async def test_stop_handler_only_active(monkeypatch):
    """Verifies stop_handler replies properly when an active task was stopped and queue was empty."""
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    update, context = make_mock_update(user_id=123, chat_id=777, thread_id=10, text="/stop")

    with (
        patch("src.tasks.registry.is_active", return_value=True),
        patch("src.tasks.registry.drain", new=AsyncMock(return_value=0)) as mock_drain,
    ):
        await commands.stop_handler(update, context)
        mock_drain.assert_awaited_once_with(10)
        reply = update.message.reply_text.call_args[0][0]
        assert "Active task stopped!" in reply


@pytest.mark.asyncio
async def test_stop_handler_idle(monkeypatch):
    """Verifies stop_handler replies properly when no active or queued task is found."""
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    update, context = make_mock_update(user_id=123, chat_id=777, thread_id=10, text="/stop")

    with (
        patch("src.tasks.registry.is_active", return_value=False),
        patch("src.tasks.registry.drain", new=AsyncMock(return_value=0)) as mock_drain,
    ):
        await commands.stop_handler(update, context)
        mock_drain.assert_awaited_once_with(10)
        reply = update.message.reply_text.call_args[0][0]
        assert "No active task is currently running." in reply


@pytest.mark.asyncio
async def test_clear_handler_awaits_drain(tmp_db_path, monkeypatch):
    """Verifies clear_handler awaits task_registry.drain."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update, context = make_mock_update(user_id=123, chat_id=777, thread_id=20, text="/clear")

    with patch("src.tasks.registry.drain", new=AsyncMock(return_value=1)) as mock_drain:
        await commands.clear_handler(update, context)
        mock_drain.assert_awaited_once_with(20)


