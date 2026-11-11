import datetime
import logging
import os
from pathlib import Path
import re
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
import psutil
from telegram import CallbackQuery, Chat, Message, Update, User
from telegram.error import NetworkError, TelegramError, TimedOut
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler
)

from src import bot, config, db
from src.handlers import commands, messages, topics


def _make_mock_app() -> MagicMock:
    mock_app = MagicMock(spec=Application)
    mock_app.bot = MagicMock()
    mock_app.bot.set_my_commands = AsyncMock()
    mock_me = MagicMock()
    mock_me.has_topics_enabled = True
    mock_me.allows_users_to_create_topics = True
    mock_app.bot.get_me = AsyncMock(return_value=mock_me)
    return mock_app


@pytest.mark.asyncio
async def test_post_init_successful(tmp_path, monkeypatch):
    """Verifies that post_init initializes DB, creates PROJECT_DIR, syncs workspace, warms psutil, and sets pruned commands."""
    mock_app = _make_mock_app()

    target_dir = tmp_path / "my_project_workspace"
    assert not target_dir.exists()

    monkeypatch.setattr(config, "PROJECT_DIR", target_dir)
    monkeypatch.setattr(config, "GATEWAY_DIR", target_dir / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", target_dir / ".gateway" / "uploads")
    mock_init_db = AsyncMock()
    mock_sync = AsyncMock()
    mock_psutil_cpu = MagicMock(return_value=25.0)

    monkeypatch.setattr(db, "init_db", mock_init_db)
    monkeypatch.setattr(db, "sync_all_topics_workspace", mock_sync)
    monkeypatch.setattr(psutil, "cpu_percent", mock_psutil_cpu)

    await bot.post_init(mock_app)

    # 1. DB initialized
    mock_init_db.assert_awaited_once()

    # 2. Target project directory created
    assert target_dir.is_dir()

    # 3. sync_all_topics_workspace called with str(config.PROJECT_DIR)
    mock_sync.assert_awaited_once_with(str(target_dir))

    # 4. psutil.cpu_percent called with interval=None
    mock_psutil_cpu.assert_called_once_with(interval=None)

    # 5. set_my_commands called with pruned list
    mock_app.bot.set_my_commands.assert_awaited_once()
    registered_cmds = mock_app.bot.set_my_commands.call_args[0][0]
    registered_names = [cmd.command for cmd in registered_cmds]

    # Verify obsolete workspace commands are pruned
    assert "create" not in registered_names
    assert "bind" in registered_names
    assert "list" not in registered_names

    # Verify retained commands
    expected_retained = [
        "start", "help", "new", "bind", "model", "effort", "clear", "stop", "status", "delete", "title",
        "goal", "schedule", "plan", "browser", "boost", "grill_me", "teamwork", "learn"
    ]
    assert registered_names == expected_retained

    status_cmd = next(cmd for cmd in registered_cmds if cmd.command == "status")
    assert "state" not in status_cmd.description.lower()
    assert status_cmd.description == "Check system resources, active Session, and Topic Queue"

    new_cmd = next(cmd for cmd in registered_cmds if cmd.command == "new")
    assert new_cmd.description == "Start a new Topic Session for this Target Project"

    stop_cmd = next(cmd for cmd in registered_cmds if cmd.command == "stop")
    assert stop_cmd.description == "Cancel active Turn or drain Topic Queue"


@pytest.mark.asyncio
async def test_post_init_mkdir_oserror(monkeypatch):
    """Verifies that post_init safely handles OSError when creating PROJECT_DIR without crashing."""
    mock_app = _make_mock_app()

    mock_project_dir = MagicMock(spec=Path)
    mock_project_dir.mkdir.side_effect = OSError("Permission denied")
    mock_project_dir.__str__.return_value = "/fake/protected/dir"

    monkeypatch.setattr(config, "PROJECT_DIR", mock_project_dir)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_project_dir / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_project_dir / ".gateway" / "uploads")
    monkeypatch.setattr(db, "init_db", AsyncMock())
    monkeypatch.setattr(db, "sync_all_topics_workspace", AsyncMock())
    monkeypatch.setattr(psutil, "cpu_percent", MagicMock())

    # Should not raise exception
    await bot.post_init(mock_app)

    mock_project_dir.mkdir.assert_called_once_with(parents=True, exist_ok=True)
    db.sync_all_topics_workspace.assert_awaited_once_with("/fake/protected/dir")
    mock_app.bot.set_my_commands.assert_awaited_once()


@pytest.mark.asyncio
async def test_post_init_psutil_error(tmp_path, monkeypatch):
    """Verifies that post_init safely handles psutil failures without crashing."""
    mock_app = _make_mock_app()

    monkeypatch.setattr(config, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(config, "GATEWAY_DIR", tmp_path / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", tmp_path / ".gateway" / "uploads")
    monkeypatch.setattr(db, "init_db", AsyncMock())
    monkeypatch.setattr(db, "sync_all_topics_workspace", AsyncMock())
    monkeypatch.setattr(psutil, "cpu_percent", MagicMock(side_effect=RuntimeError("psutil hardware error")))

    # Should not raise
    await bot.post_init(mock_app)
    mock_app.bot.set_my_commands.assert_awaited_once()


@pytest.mark.asyncio
async def test_post_init_set_my_commands_failure(tmp_path, monkeypatch):
    """Verifies that post_init catches Telegram API errors during set_my_commands."""
    mock_app = _make_mock_app()
    mock_app.bot.set_my_commands = AsyncMock(side_effect=Exception("Telegram connection timed out"))

    monkeypatch.setattr(config, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(config, "GATEWAY_DIR", tmp_path / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", tmp_path / ".gateway" / "uploads")
    monkeypatch.setattr(db, "init_db", AsyncMock())
    monkeypatch.setattr(db, "sync_all_topics_workspace", AsyncMock())
    monkeypatch.setattr(psutil, "cpu_percent", MagicMock())

    # Should catch error and not raise
    await bot.post_init(mock_app)


def test_build_application_registered_handlers():
    """Verifies that build_application registers all required command handlers including create, bind, list stubs, and has no bind_thread_ws handler."""
    app = bot.build_application("123456:dummy_test_token")
    registered_handlers = app.handlers[0]

    command_to_callback = {}
    callback_query_patterns = []

    for handler in registered_handlers:
        if isinstance(handler, CommandHandler):
            for cmd in handler.commands:
                command_to_callback[cmd] = handler.callback
        elif isinstance(handler, CallbackQueryHandler):
            if handler.pattern:
                callback_query_patterns.append(handler.pattern.pattern)

    # 1. Obsolete commands must be explicitly registered to friendly stub handlers
    assert "create" in command_to_callback
    assert command_to_callback["create"] == commands.create_handler

    assert "bind" in command_to_callback
    assert command_to_callback["bind"] == commands.bind_handler

    assert "list" in command_to_callback
    assert command_to_callback["list"] == commands.list_handler

    # 2. Active commands must be registered
    assert "start" in command_to_callback
    assert command_to_callback["start"] == commands.start_handler

    assert "help" in command_to_callback
    assert command_to_callback["help"] == commands.help_handler

    assert "new" in command_to_callback
    assert command_to_callback["new"] == commands.new_handler

    assert "model" in command_to_callback
    assert command_to_callback["model"] == commands.model_handler

    assert "stop" in command_to_callback
    assert command_to_callback["stop"] == commands.stop_handler

    assert "clear" in command_to_callback
    assert command_to_callback["clear"] == commands.clear_handler

    assert "delete" in command_to_callback
    assert command_to_callback["delete"] == commands.delete_handler

    assert "status" in command_to_callback
    assert command_to_callback["status"] == commands.status_handler

    assert "effort" in command_to_callback
    assert command_to_callback["effort"] == commands.effort_handler

    # 3. bind_thread_ws callback query handler MUST be completely absent, delete and effort patterns present
    for pat in callback_query_patterns:
        assert "bind_thread_ws" not in pat
    assert r"^delete_(confirm|cancel):" in callback_query_patterns
    assert r"^effort_set:" in callback_query_patterns

    # 4. Error handler registered
    assert len(app.error_handlers) > 0

    # 5. Native Telegram topic event handlers registered
    topic_callbacks = [
        getattr(h, "callback", None) for h in registered_handlers
        if isinstance(h, MessageHandler)
    ]
    assert topics.topic_created_handler in topic_callbacks
    assert topics.topic_edited_handler in topic_callbacks
    assert topics.topic_closed_handler in topic_callbacks


@pytest.mark.asyncio
async def test_on_shutdown():
    """Verifies that on_shutdown cancels active Turns in topic_queue, shuts down intake, and logs Turn vocabulary."""
    with (
        patch("src.tasks.topic_queue.cancel_all", new=AsyncMock()) as mock_cancel,
        patch("src.bot.intake.shutdown", new=AsyncMock()) as mock_shutdown,
        patch("src.config.logger.info") as mock_log,
    ):
        await bot.on_shutdown(MagicMock())
        mock_cancel.assert_awaited_once()
        mock_shutdown.assert_awaited_once_with(timeout=2.0)
        mock_log.assert_called_with("Shutting down... cancelling active Turns.")


@pytest.mark.asyncio
async def test_error_handler_with_message():
    """Verifies that error_handler replies to the user with a friendly error message."""
    mock_update = MagicMock(spec=Update)
    mock_msg = MagicMock(spec=Message)
    mock_msg.reply_text = AsyncMock()
    mock_update.effective_message = mock_msg

    mock_context = MagicMock()
    mock_context.error = ValueError("Something went wrong")

    await bot.error_handler(mock_update, mock_context)
    mock_msg.reply_text.assert_called_once_with(
        "⚠️ Internal system error (Uncaught Exception)."
    )


@pytest.mark.asyncio
async def test_error_handler_network_error():
    """Verifies that error_handler responds with network-specific message on NetworkError/TimedOut."""
    mock_update = MagicMock(spec=Update)
    mock_msg = MagicMock(spec=Message)
    mock_msg.reply_text = AsyncMock()
    mock_update.effective_message = mock_msg

    mock_context = MagicMock()
    mock_context.error = NetworkError("httpx.ConnectTimeout:")

    await bot.error_handler(mock_update, mock_context)
    mock_msg.reply_text.assert_called_once_with(
        "⚠️ Telegram network issue. Please retry sending your message."
    )


@pytest.mark.asyncio
async def test_error_handler_without_message():
    """Verifies that error_handler does not fail when effective_message is None."""
    mock_update = MagicMock(spec=Update)
    mock_update.effective_message = None

    mock_context = MagicMock()
    mock_context.error = RuntimeError("Background update error")

    # Should not raise
    await bot.error_handler(mock_update, mock_context)


@pytest.mark.asyncio
async def test_error_handler_reply_exception():
    """Verifies that error_handler handles reply_text exception gracefully."""
    mock_update = MagicMock(spec=Update)
    mock_msg = MagicMock(spec=Message)
    mock_msg.reply_text = AsyncMock(side_effect=Exception("Network failure"))
    mock_update.effective_message = mock_msg

    mock_context = MagicMock()
    mock_context.error = ValueError("Internal error")

    # Should not raise even if reply_text fails
    await bot.error_handler(mock_update, mock_context)


def test_main_missing_token(monkeypatch):
    """Verifies that main exits with code 1 if TELEGRAM_BOT_TOKEN is empty."""
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "")
    with pytest.raises(SystemExit) as excinfo:
        bot.main()
    assert excinfo.value.code == 1


def test_main_starts_polling(monkeypatch):
    """Verifies that main builds the app and starts polling."""
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "123456:valid_token")
    mock_app = MagicMock()
    mock_app.run_polling = MagicMock()

    with patch("src.bot.build_application", return_value=mock_app) as mock_builder:
        bot.main()
        mock_builder.assert_called_once_with("123456:valid_token")
        mock_app.run_polling.assert_called_once()


@pytest.mark.asyncio
async def test_post_init_real_database_migration(tmp_path, monkeypatch):
    """Integration test verifying post_init against an actual SQLite database on disk."""
    real_db = tmp_path / "integration_gateway.db"
    new_project = tmp_path / "integration_project"
    assert not new_project.exists()

    monkeypatch.setattr(config, "DB_PATH", real_db)
    monkeypatch.setattr(config, "PROJECT_DIR", new_project)
    monkeypatch.setattr(config, "GATEWAY_DIR", new_project / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", new_project / ".gateway" / "uploads")
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", True)

    # Initialize DB schema and insert pre-existing topics
    await db.init_db(real_db)
    # Topic 1: points to old workspace with active conversation
    await db.save_topic(
        thread_id=101,
        chat_id=888,
        topic_name="Topic-Old",
        workspace_path="/old/legacy/ws",
        conversation_id="conv-old-101",
        model="pro",
        last_synced_step_index=5,
        db_path=real_db
    )
    # Topic 2: already points to new_project
    await db.save_topic(
        thread_id=102,
        chat_id=888,
        topic_name="Topic-Current",
        workspace_path=str(new_project),
        conversation_id="conv-current-102",
        model="flash",
        last_synced_step_index=3,
        db_path=real_db
    )

    mock_app = _make_mock_app()

    # Call post_init with real DB operations
    await bot.post_init(mock_app)

    # Verify directory created
    assert new_project.is_dir()

    # Verify Topic 1 was migrated and conversation reset
    t1 = await db.get_topic(chat_id=888, thread_id=101, db_path=real_db)
    assert t1["workspace_path"] == str(new_project)
    assert t1["conversation_id"] is None
    assert t1["last_synced_step_index"] == 0

    # Verify Topic 2 was untouched
    t2 = await db.get_topic(chat_id=888, thread_id=102, db_path=real_db)
    assert t2["workspace_path"] == str(new_project)
    assert t2["conversation_id"] == "conv-current-102"
    assert t2["last_synced_step_index"] == 3

    # Verify commands menu registered
    mock_app.bot.set_my_commands.assert_awaited_once()


@pytest.mark.asyncio
async def test_post_init_existing_file_conflict(tmp_path, monkeypatch):
    """Verifies that post_init handles FileExistsError when PROJECT_DIR points to an existing file."""
    conflict_file = tmp_path / "already_a_file.txt"
    conflict_file.write_text("sample content")

    mock_app = _make_mock_app()

    monkeypatch.setattr(config, "PROJECT_DIR", conflict_file)
    monkeypatch.setattr(config, "GATEWAY_DIR", conflict_file / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", conflict_file / ".gateway" / "uploads")
    monkeypatch.setattr(db, "init_db", AsyncMock())
    monkeypatch.setattr(db, "sync_all_topics_workspace", AsyncMock())
    monkeypatch.setattr(psutil, "cpu_percent", MagicMock())

    # Should not raise exception
    await bot.post_init(mock_app)
    db.sync_all_topics_workspace.assert_awaited_once_with(str(conflict_file))
    mock_app.bot.set_my_commands.assert_awaited_once()


@pytest.mark.asyncio
async def test_post_init_broken_symlink(tmp_path, monkeypatch):
    """Verifies that post_init handles broken symlink at PROJECT_DIR without crashing."""
    broken_link = tmp_path / "broken_link"
    broken_link.symlink_to(tmp_path / "non_existent_target")

    mock_app = _make_mock_app()

    monkeypatch.setattr(config, "PROJECT_DIR", broken_link)
    monkeypatch.setattr(config, "GATEWAY_DIR", broken_link / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", broken_link / ".gateway" / "uploads")
    monkeypatch.setattr(db, "init_db", AsyncMock())
    monkeypatch.setattr(db, "sync_all_topics_workspace", AsyncMock())
    monkeypatch.setattr(psutil, "cpu_percent", MagicMock())

    # Should not raise exception
    await bot.post_init(mock_app)
    db.sync_all_topics_workspace.assert_awaited_once_with(str(broken_link))
    mock_app.bot.set_my_commands.assert_awaited_once()


@pytest.mark.asyncio
async def test_post_init_project_dir_as_string(tmp_path, monkeypatch):
    """Verifies that post_init correctly handles config.PROJECT_DIR if it is a string."""
    str_dir = str(tmp_path / "string_path_proj")

    mock_app = _make_mock_app()

    monkeypatch.setattr(config, "PROJECT_DIR", str_dir)
    monkeypatch.setattr(config, "GATEWAY_DIR", Path(str_dir) / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", Path(str_dir) / ".gateway" / "uploads")
    monkeypatch.setattr(db, "init_db", AsyncMock())
    monkeypatch.setattr(db, "sync_all_topics_workspace", AsyncMock())
    monkeypatch.setattr(psutil, "cpu_percent", MagicMock())

    await bot.post_init(mock_app)
    assert Path(str_dir).is_dir()
    db.sync_all_topics_workspace.assert_awaited_once_with(str_dir)


def test_build_application_token_fallback(monkeypatch):
    """Verifies build_application token selection logic."""
    # 1. When config.TELEGRAM_BOT_TOKEN is set and token is None
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "123:env_token")
    app1 = bot.build_application()
    assert app1.bot.token == "123:env_token"

    # 2. When config.TELEGRAM_BOT_TOKEN is empty and token is None
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "")
    app2 = bot.build_application()
    assert app2.bot.token == "123456:dummytoken"

    # 3. Explicit token overrides env
    app3 = bot.build_application("789:explicit_token")
    assert app3.bot.token == "789:explicit_token"


def test_build_application_handler_ordering():
    """Verifies that CommandHandlers precede MessageHandler in the registration queue."""
    app = bot.build_application("123456:dummy_test_token")
    handlers = app.handlers[0]

    command_indices = [
        i for i, h in enumerate(handlers) if isinstance(h, CommandHandler)
    ]
    message_router_indices = [
        i for i, h in enumerate(handlers)
        if isinstance(h, MessageHandler) and getattr(h, "callback", None) == messages.message_router
    ]

    assert len(command_indices) >= 11
    assert len(message_router_indices) == 1
    # All CommandHandlers must appear before the message_router
    assert max(command_indices) < message_router_indices[0]


@pytest.mark.asyncio
async def test_post_init_threaded_mode_active(caplog):
    """Verifies that post_init introspects and logs Threaded Mode ACTIVE status."""
    mock_app = MagicMock(spec=Application)
    mock_app.bot = MagicMock()
    mock_app.bot.set_my_commands = AsyncMock()
    mock_me = MagicMock()
    mock_me.has_topics_enabled = True
    mock_me.allows_users_to_create_topics = True
    mock_app.bot.get_me = AsyncMock(return_value=mock_me)

    with (
        patch("src.db.init_db", new=AsyncMock()),
        patch("src.db.sync_all_topics_workspace", new=AsyncMock()),
        patch("psutil.cpu_percent", return_value=10.0),
        caplog.at_level("INFO", logger="agy-telemote"),
    ):
        await bot.post_init(mock_app)

    assert "Telegram Threaded Mode is ACTIVE (allows_user_topics=True): Forum topics enabled in 1-on-1 DMs." in caplog.text


@pytest.mark.asyncio
async def test_post_init_threaded_mode_disabled(caplog):
    """Verifies that post_init introspects and logs Threaded Mode DISABLED status."""
    mock_app = MagicMock(spec=Application)
    mock_app.bot = MagicMock()
    mock_app.bot.set_my_commands = AsyncMock()
    mock_me = MagicMock()
    mock_me.has_topics_enabled = False
    mock_me.allows_users_to_create_topics = False
    mock_app.bot.get_me = AsyncMock(return_value=mock_me)

    with (
        patch("src.db.init_db", new=AsyncMock()),
        patch("src.db.sync_all_topics_workspace", new=AsyncMock()),
        patch("psutil.cpu_percent", return_value=10.0),
        caplog.at_level("INFO", logger="agy-telemote"),
    ):
        await bot.post_init(mock_app)

    assert "Telegram Threaded Mode is DISABLED: 1-on-1 DMs will operate as single continuous sessions." in caplog.text


@pytest.mark.asyncio
async def test_post_init_threaded_mode_introspection_error(caplog):
    """Verifies that post_init safely handles errors when introspecting bot capabilities."""
    mock_app = MagicMock(spec=Application)
    mock_app.bot = MagicMock()
    mock_app.bot.set_my_commands = AsyncMock()
    mock_app.bot.get_me = AsyncMock(side_effect=RuntimeError("Network connection reset"))

    with (
        patch("src.db.init_db", new=AsyncMock()),
        patch("src.db.sync_all_topics_workspace", new=AsyncMock()),
        patch("psutil.cpu_percent", return_value=10.0),
        caplog.at_level("WARNING", logger="agy-telemote"),
    ):
        await bot.post_init(mock_app)

    assert "Failed to introspect bot capabilities during post_init: Network connection reset" in caplog.text


def test_build_application_registers_directive_commands_reg_01():
    """Scenario [REG-01]: Bot Application Registers Directive Commands and Canonical Aliases.

    GIVEN the application builder in src/bot.py,
    WHEN build_application configures handler routing,
    THEN CommandHandler entries MUST be registered for plan, boost, goal, grill_me,
    grill-me, teamwork, teamwork-preview, and learn routing to commands.directive_handler.
    """
    app = bot.build_application("123456:dummy_test_token")
    command_to_callback = {}
    for handler in app.handlers[0]:
        if isinstance(handler, CommandHandler):
            for cmd in handler.commands:
                command_to_callback[cmd] = handler.callback

    expected_directives = [
        "plan",
        "boost",
        "goal",
        "grill_me",
        "grill-me",
        "teamwork",
        "teamwork-preview",
        "learn",
    ]
    for cmd in expected_directives:
        assert cmd in command_to_callback, f"Command /{cmd} not registered"
        assert (
            command_to_callback[cmd] == commands.directive_handler
        ), f"Command /{cmd} does not route to commands.directive_handler"


def test_build_application_registers_title_commands_reg_02():
    """Scenario [REG-02]: Bot Application Registers Title and Rename Commands.

    GIVEN the application builder in src/bot.py,
    WHEN build_application configures command handlers,
    THEN CommandHandler entries MUST be registered for title and rename
    routing to commands.title_handler.
    """
    app = bot.build_application("123456:dummy_test_token")
    command_to_callback = {}
    for handler in app.handlers[0]:
        if isinstance(handler, CommandHandler):
            for cmd in handler.commands:
                command_to_callback[cmd] = handler.callback

    expected_title_commands = ["title", "rename"]
    for cmd in expected_title_commands:
        assert cmd in command_to_callback, f"Command /{cmd} not registered"
        assert (
            command_to_callback[cmd] == commands.title_handler
        ), f"Command /{cmd} does not route to commands.title_handler"


setattr(
    test_build_application_registers_directive_commands_reg_01,
    "REG-01",
    True,
)
setattr(
    test_build_application_registers_title_commands_reg_02,
    "REG-02",
    True,
)


def test_build_application_registers_delete_callback_reg_03():
    """Scenario [REG-03]: Bot Application Registers Delete Confirmation Callback Pattern.

    GIVEN the application builder in src/bot.py,
    WHEN build_application configures callback query handlers,
    THEN a CallbackQueryHandler MUST be registered with regex pattern '^delete_(confirm|cancel):'
    AND MUST route callbacks to commands.delete_callback_handler.
    """
    app = bot.build_application("123456:dummy_test_token")
    registered_handlers = app.handlers[0]

    delete_callback_handlers = [
        handler
        for handler in registered_handlers
        if isinstance(handler, CallbackQueryHandler)
        and handler.pattern is not None
        and handler.pattern.pattern == r"^delete_(confirm|cancel):"
    ]

    assert len(delete_callback_handlers) == 1, (
        "Expected exactly one CallbackQueryHandler registered with pattern '^delete_(confirm|cancel):'"
    )
    handler = delete_callback_handlers[0]
    assert handler.callback == commands.delete_callback_handler

    dummy_user = User(id=1, first_name="TestUser", is_bot=False)

    confirm_update = Update(
        update_id=101,
        callback_query=CallbackQuery(
            id="q_confirm",
            from_user=dummy_user,
            chat_instance="ci_test",
            data="delete_confirm:42",
        ),
    )
    match_confirm = handler.check_update(confirm_update)
    assert match_confirm is not None and bool(match_confirm)
    assert match_confirm.group(1) == "confirm"

    cancel_update = Update(
        update_id=102,
        callback_query=CallbackQuery(
            id="q_cancel",
            from_user=dummy_user,
            chat_instance="ci_test",
            data="delete_cancel:42",
        ),
    )
    match_cancel = handler.check_update(cancel_update)
    assert match_cancel is not None and bool(match_cancel)
    assert match_cancel.group(1) == "cancel"

    invalid_action_update = Update(
        update_id=103,
        callback_query=CallbackQuery(
            id="q_invalid",
            from_user=dummy_user,
            chat_instance="ci_test",
            data="delete_other:42",
        ),
    )
    assert not handler.check_update(invalid_action_update)

    prefix_tampered_update = Update(
        update_id=104,
        callback_query=CallbackQuery(
            id="q_tampered",
            from_user=dummy_user,
            chat_instance="ci_test",
            data="prefix_delete_confirm:42",
        ),
    )
    assert not handler.check_update(prefix_tampered_update)

    message_update = Update(
        update_id=105,
        message=Message(
            message_id=1,
            date=datetime.datetime.now(datetime.timezone.utc),
            chat=Chat(id=1, type="private"),
            from_user=dummy_user,
            text="hello",
        ),
    )
    assert not handler.check_update(message_update)


@pytest.mark.asyncio
async def test_post_init_registers_title_and_directives_in_menu_reg_04(tmp_path, monkeypatch):
    """Scenario [REG-04]: Post-Init Command Menu Registration Includes Title and Directive Commands.

    GIVEN post_init in src/bot.py,
    WHEN post_init builds the BotCommand list for application.bot.set_my_commands,
    THEN the command list MUST include title along with plan, boost, goal, grill_me, teamwork, and learn,
    AND bot.set_my_commands MUST be invoked with these commands.
    """
    mock_app = _make_mock_app()
    target_dir = tmp_path / "my_project_workspace"

    monkeypatch.setattr(config, "PROJECT_DIR", target_dir)
    monkeypatch.setattr(config, "GATEWAY_DIR", target_dir / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", target_dir / ".gateway" / "uploads")
    monkeypatch.setattr(db, "init_db", AsyncMock())
    monkeypatch.setattr(db, "sync_all_topics_workspace", AsyncMock())
    monkeypatch.setattr(psutil, "cpu_percent", MagicMock(return_value=25.0))

    await bot.post_init(mock_app)

    mock_app.bot.set_my_commands.assert_awaited_once()
    registered_cmds = mock_app.bot.set_my_commands.call_args[0][0]
    registered_names = [cmd.command for cmd in registered_cmds]

    required_commands = [
        "title",
        "effort",
        "plan",
        "boost",
        "goal",
        "grill_me",
        "teamwork",
        "learn",
    ]
    command_name_pattern = re.compile(r"^[a-z0-9_]{1,32}$")
    cmd_dict = {cmd.command: cmd.description for cmd in registered_cmds}

    for cmd in required_commands:
        assert cmd in registered_names, f"Expected command /{cmd} in set_my_commands list"
        assert command_name_pattern.match(cmd), f"Command /{cmd} does not conform to Telegram naming constraints"
        desc = cmd_dict[cmd]
        assert isinstance(desc, str) and 3 <= len(desc) <= 256, (
            f"Command /{cmd} description '{desc}' must be between 3 and 256 characters"
        )

    assert cmd_dict["title"] == "Rename current forum topic and sync session title"
    assert cmd_dict["effort"] == "Configure AI reasoning effort (low, medium, high)"


setattr(
    test_build_application_registers_delete_callback_reg_03,
    "REG-03",
    True,
)
setattr(
    test_post_init_registers_title_and_directives_in_menu_reg_04,
    "REG-04",
    True,
)


def test_build_application_registers_effort_command_and_callback():
    """Scenario [REG-EFFORT]: Bot Application Registers /effort Command and Callback Query Handler.

    GIVEN the application builder in src/bot.py,
    WHEN build_application configures command handlers,
    THEN a CommandHandler MUST be registered for 'effort' routing to commands.effort_handler,
    AND a CallbackQueryHandler MUST be registered matching pattern '^effort_set:' routing to commands.effort_callback_handler.
    """
    app = bot.build_application("123456:dummy_test_token")
    registered_handlers = app.handlers[0]

    command_to_callback = {}
    callback_query_handlers = []

    for handler in registered_handlers:
        if isinstance(handler, CommandHandler):
            for cmd in handler.commands:
                command_to_callback[cmd] = handler.callback
        elif isinstance(handler, CallbackQueryHandler):
            callback_query_handlers.append(handler)

    assert "effort" in command_to_callback, "Command /effort is not registered in build_application"
    assert (
        command_to_callback["effort"] == commands.effort_handler
    ), "Command /effort does not route to commands.effort_handler"

    effort_callbacks = [
        h
        for h in callback_query_handlers
        if h.pattern is not None and h.pattern.pattern == r"^effort_set:"
    ]
    assert len(effort_callbacks) == 1, (
        "Expected exactly one CallbackQueryHandler registered with pattern '^effort_set:'"
    )
    assert effort_callbacks[0].callback == commands.effort_callback_handler

    dummy_user = User(id=1, first_name="TestUser", is_bot=False)
    effort_update = Update(
        update_id=201,
        callback_query=CallbackQuery(
            id="q_eff",
            from_user=dummy_user,
            chat_instance="ci_test",
            data="effort_set:high",
        ),
    )
    match_eff = effort_callbacks[0].check_update(effort_update)
    assert match_eff is not None and bool(match_eff)


def test_build_application_registers_switch_callback():
    """Scenario [REG-SWITCH]: Bot Application Registers CallbackQueryHandler for switch_account."""
    app = bot.build_application("123456:dummy_test_token")
    registered_handlers = app.handlers[0]

    callback_query_handlers = [
        h for h in registered_handlers if isinstance(h, CallbackQueryHandler)
    ]
    switch_callbacks = [
        h
        for h in callback_query_handlers
        if h.pattern is not None and h.pattern.pattern == r"^switch_account:"
    ]
    assert len(switch_callbacks) == 1, (
        "Expected exactly one CallbackQueryHandler registered with pattern '^switch_account:'"
    )
    assert switch_callbacks[0].callback == commands.switch_callback_handler

    dummy_user = User(id=1, first_name="TestUser", is_bot=False)
    switch_update = Update(
        update_id=202,
        callback_query=CallbackQuery(
            id="q_switch",
            from_user=dummy_user,
            chat_instance="ci_test",
            data="switch_account:personal",
        ),
    )
    match_switch = switch_callbacks[0].check_update(switch_update)
    assert match_switch is not None and bool(match_switch)


def test_unregistered_command_prefix_routes_to_standard_processing_err_07():

    """Scenario [ERR-07]: Unrecognized Command Prefix Does Not Trigger Directive Routing.

    GIVEN an incoming message containing an unregistered command '/unknown_directive test',
    WHEN the bot evaluates application handlers,
    THEN directive handlers MUST NOT match
    AND the message MUST route to standard message processing or be ignored without error.
    """
    app = bot.build_application("123456:dummy_test_token")
    dummy_user = User(id=12345, first_name="Test", is_bot=False, username="tester")
    dummy_chat = Chat(id=12345, type="private")

    for raw_command_text in ("/unknown_directive test", "/unknown_directive", "/not_a_directive extra arg"):
        message = Message(
            message_id=101,
            date=datetime.datetime.now(datetime.timezone.utc),
            chat=dummy_chat,
            from_user=dummy_user,
            text=raw_command_text,
        )
        update = Update(update_id=201, message=message)

        for handler in app.handlers[0]:
            if getattr(handler, "callback", None) == commands.directive_handler:
                assert not handler.check_update(update), (
                    f"Directive handler {handler} unexpectedly matched unregistered command '{raw_command_text}'"
                )

        for handler in app.handlers[0]:
            if isinstance(handler, (CommandHandler, bot.DirectiveCommandHandler)):
                assert not handler.check_update(update), (
                    f"Command handler {handler} unexpectedly matched unregistered command '{raw_command_text}'"
                )

        matched_handlers = [
            handler
            for handler in app.handlers[0]
            if handler.check_update(update)
        ]
        assert len(matched_handlers) == 1, (
            f"Expected exactly 1 handler to match '{raw_command_text}', but matched {len(matched_handlers)}"
        )
        assert matched_handlers[0].callback == messages.message_router, (
            f"Expected message router to handle '{raw_command_text}', but got {matched_handlers[0].callback}"
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "telegram_exc",
    [
        TelegramError("Transient Telegram API gateway outage"),
        TimedOut("Request timed out during set_my_commands"),
    ],
)
async def test_post_init_set_my_commands_telegram_outage_resilience_err_15(
    telegram_exc, tmp_path, monkeypatch, caplog
):
    """Scenario [ERR-15]: Post-Init SetMyCommands Telegram Failure Logs Warning Without Crashing Startup.

    GIVEN post_init executing during a transient Telegram API outage,
    WHEN application.bot.set_my_commands raises TelegramError or TimedOut,
    THEN post_init MUST catch the exception, log an error,
    AND MUST NOT crash the bot application initialization.
    """
    mock_app = _make_mock_app()
    mock_app.bot.set_my_commands = AsyncMock(side_effect=telegram_exc)

    monkeypatch.setattr(config, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(config, "GATEWAY_DIR", tmp_path / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", tmp_path / ".gateway" / "uploads")
    monkeypatch.setattr(db, "init_db", AsyncMock())
    monkeypatch.setattr(db, "sync_all_topics_workspace", AsyncMock())
    monkeypatch.setattr(psutil, "cpu_percent", MagicMock(return_value=15.0))

    with caplog.at_level(logging.ERROR):
        await bot.post_init(mock_app)

    assert "Failed to register bot commands" in caplog.text
    error_records = [
        rec
        for rec in caplog.records
        if rec.levelno == logging.ERROR and "Failed to register bot commands" in rec.message
    ]
    assert len(error_records) >= 1
    assert str(telegram_exc) in error_records[0].message


setattr(
    test_unregistered_command_prefix_routes_to_standard_processing_err_07,
    "ERR-07",
    True,
)
setattr(
    test_post_init_set_my_commands_telegram_outage_resilience_err_15,
    "ERR-15",
    True,
)


@pytest.mark.asyncio
async def test_scenario_boot_01_gateway_boot_preserves_custom_per_topic_bindings(tmp_path, monkeypatch):
    """Scenario [BOOT-01]: Gateway boot preserves custom per-topic bindings when LOCK_SINGLE_PROJECT is False.

    GIVEN a State Database at PROJECT_DIR/.gateway/state.db containing:
      - Topic (chat_id=-1001, thread_id=42) bound to "~/agy-workspaces/marketing" with conversation_id="conv-mkt-42" and last_synced_step_index=7
      - Topic (chat_id=-1001, thread_id=43) bound to "/var/www/site" with conversation_id="conv-web-43" and last_synced_step_index=3
    AND config.LOCK_SINGLE_PROJECT evaluates to False
    WHEN bot.post_init(application) initializes the Gateway and executes boot-time synchronization
    THEN .gateway/state.db MUST remain anchored under config.PROJECT_DIR
    AND Topic 42 MUST retain workspace_path="~/agy-workspaces/marketing", conversation_id="conv-mkt-42", and last_synced_step_index=7
    AND Topic 43 MUST retain workspace_path="/var/www/site", conversation_id="conv-web-43", and last_synced_step_index=3
    AND set_my_commands MUST include the bind BotCommand.
    """
    home_anchor = tmp_path / "default_project"
    gateway_dir = home_anchor / ".gateway"
    db_file = gateway_dir / "state.db"

    monkeypatch.setattr(config, "PROJECT_DIR", home_anchor)
    monkeypatch.setattr(config, "GATEWAY_DIR", gateway_dir)
    monkeypatch.setattr(config, "DB_PATH", db_file)
    monkeypatch.setattr(config, "UPLOADS_DIR", gateway_dir / "uploads")
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)

    gateway_dir.mkdir(parents=True, exist_ok=True)
    await db.init_db(db_file)

    await db.save_topic(
        chat_id=-1001,
        thread_id=42,
        topic_name="Marketing Topic",
        workspace_path="~/agy-workspaces/marketing",
        conversation_id="conv-mkt-42",
        last_synced_step_index=7,
        db_path=db_file,
    )
    await db.save_topic(
        chat_id=-1001,
        thread_id=43,
        topic_name="Web Site Topic",
        workspace_path="/var/www/site",
        conversation_id="conv-web-43",
        last_synced_step_index=3,
        db_path=db_file,
    )

    mock_app = _make_mock_app()
    await bot.post_init(mock_app)

    assert config.DB_PATH == config.PROJECT_DIR / ".gateway" / "state.db"
    assert db_file.is_file()

    t42 = await db.get_topic(chat_id=-1001, thread_id=42, db_path=db_file)
    assert t42 is not None
    assert t42["workspace_path"] == "~/agy-workspaces/marketing"
    assert t42["conversation_id"] == "conv-mkt-42"
    assert t42["last_synced_step_index"] == 7

    t43 = await db.get_topic(chat_id=-1001, thread_id=43, db_path=db_file)
    assert t43 is not None
    assert t43["workspace_path"] == "/var/www/site"
    assert t43["conversation_id"] == "conv-web-43"
    assert t43["last_synced_step_index"] == 3

    mock_app.bot.set_my_commands.assert_awaited_once()
    registered_cmds = mock_app.bot.set_my_commands.call_args[0][0]
    registered_names = [cmd.command for cmd in registered_cmds]
    assert "bind" in registered_names


setattr(
    test_scenario_boot_01_gateway_boot_preserves_custom_per_topic_bindings,
    "BOOT-01",
    True,
)


@pytest.mark.asyncio
async def test_scenario_boot_03_lock_single_project_restores_strict_boot_sync(tmp_path, monkeypatch):
    """Scenario [BOOT-03]: LOCK_SINGLE_PROJECT=true restores strict ADR-0003 boot synchronization.

    GIVEN a State Database containing:
      - Topic 101 bound to "/srv/ws/marketing" with conversation_id="conv-mkt"
      - Topic 102 already at str(config.PROJECT_DIR) with conversation_id="conv-def" and last_synced_step_index=4
    AND config.LOCK_SINGLE_PROJECT evaluates to True
    WHEN bot.post_init(application) executes boot initialization
    THEN Topic 101 MUST be overwritten to workspace_path=str(config.PROJECT_DIR) with conversation_id=None and last_synced_step_index=0
    AND Topic 102 MUST preserve conversation_id="conv-def" and last_synced_step_index=4
    AND set_my_commands MUST omit bind from the registered menu commands.
    """
    home_anchor = tmp_path / "default_project"
    gateway_dir = home_anchor / ".gateway"
    db_file = gateway_dir / "state.db"

    monkeypatch.setattr(config, "PROJECT_DIR", home_anchor)
    monkeypatch.setattr(config, "GATEWAY_DIR", gateway_dir)
    monkeypatch.setattr(config, "DB_PATH", db_file)
    monkeypatch.setattr(config, "UPLOADS_DIR", gateway_dir / "uploads")
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", True)

    gateway_dir.mkdir(parents=True, exist_ok=True)
    await db.init_db(db_file)

    await db.save_topic(
        chat_id=-1001,
        thread_id=101,
        topic_name="Marketing Topic",
        workspace_path="/srv/ws/marketing",
        conversation_id="conv-mkt",
        last_synced_step_index=3,
        db_path=db_file,
    )
    await db.save_topic(
        chat_id=-1001,
        thread_id=102,
        topic_name="Default Topic",
        workspace_path=str(home_anchor),
        conversation_id="conv-def",
        last_synced_step_index=4,
        db_path=db_file,
    )

    mock_app = _make_mock_app()
    await bot.post_init(mock_app)

    t101 = await db.get_topic(chat_id=-1001, thread_id=101, db_path=db_file)
    assert t101 is not None
    assert t101["workspace_path"] == str(home_anchor)
    assert t101["conversation_id"] is None
    assert t101["last_synced_step_index"] == 0

    t102 = await db.get_topic(chat_id=-1001, thread_id=102, db_path=db_file)
    assert t102 is not None
    assert t102["workspace_path"] == str(home_anchor)
    assert t102["conversation_id"] == "conv-def"
    assert t102["last_synced_step_index"] == 4

    mock_app.bot.set_my_commands.assert_awaited_once()
    registered_cmds = mock_app.bot.set_my_commands.call_args[0][0]
    registered_names = [cmd.command for cmd in registered_cmds]
    assert "bind" not in registered_names


setattr(
    test_scenario_boot_03_lock_single_project_restores_strict_boot_sync,
    "BOOT-03",
    True,
)


@pytest.mark.asyncio
async def test_scenario_err_boot_01_unwritable_project_dir_mkdir_degrades_safely(monkeypatch, caplog):
    """Scenario [ERR-BOOT-01]: Unwritable PROJECT_DIR during post_init degrades safely.

    GIVEN config.PROJECT_DIR.mkdir raises OSError("Permission denied")
    WHEN bot.post_init(application) runs
    THEN the exception MUST be caught and logged on config.logger
    AND post_init MUST NOT raise an unhandled exception aborting Gateway startup.
    """
    mock_app = _make_mock_app()

    mock_project_dir = MagicMock(spec=Path)
    mock_project_dir.mkdir.side_effect = OSError("Permission denied")
    mock_project_dir.__str__.return_value = "/protected/unwritable_project"

    monkeypatch.setattr(config, "PROJECT_DIR", mock_project_dir)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_project_dir / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_project_dir / ".gateway" / "uploads")
    monkeypatch.setattr(db, "init_db", AsyncMock())
    monkeypatch.setattr(db, "sync_all_topics_workspace", AsyncMock())
    monkeypatch.setattr(psutil, "cpu_percent", MagicMock(return_value=10.0))

    with caplog.at_level(logging.WARNING, logger="agy-telemote"):
        await bot.post_init(mock_app)

    mock_project_dir.mkdir.assert_called_once_with(parents=True, exist_ok=True)
    db.sync_all_topics_workspace.assert_awaited_once_with("/protected/unwritable_project")
    mock_app.bot.set_my_commands.assert_awaited_once()

    assert any(
        rec.levelno in (logging.WARNING, logging.ERROR)
        and ("Failed to create project directory" in rec.message or "Permission denied" in rec.message)
        for rec in caplog.records
        if rec.name == "agy-telemote"
    )


@pytest.mark.asyncio
async def test_scenario_err_boot_01_telegram_set_my_commands_failure_degrades_safely(
    tmp_path, monkeypatch, caplog
):
    """Scenario [ERR-BOOT-01]: Telegram set_my_commands failure during post_init degrades safely.

    GIVEN application.bot.set_my_commands raises TelegramError("Network timeout")
    WHEN bot.post_init(application) runs
    THEN the exception MUST be caught and logged on config.logger
    AND post_init MUST NOT raise an unhandled exception aborting Gateway startup.
    """
    mock_app = _make_mock_app()
    mock_app.bot.set_my_commands = AsyncMock(side_effect=TelegramError("Network timeout"))

    home_anchor = tmp_path / "valid_project"
    gateway_dir = home_anchor / ".gateway"
    db_file = gateway_dir / "state.db"

    monkeypatch.setattr(config, "PROJECT_DIR", home_anchor)
    monkeypatch.setattr(config, "GATEWAY_DIR", gateway_dir)
    monkeypatch.setattr(config, "DB_PATH", db_file)
    monkeypatch.setattr(config, "UPLOADS_DIR", gateway_dir / "uploads")
    monkeypatch.setattr(psutil, "cpu_percent", MagicMock(return_value=12.0))

    gateway_dir.mkdir(parents=True, exist_ok=True)
    await db.init_db(db_file)

    with caplog.at_level(logging.WARNING, logger="agy-telemote"):
        await bot.post_init(mock_app)

    mock_app.bot.set_my_commands.assert_awaited_once()

    assert any(
        rec.levelno in (logging.WARNING, logging.ERROR)
        and ("Failed to register bot commands" in rec.message or "Network timeout" in rec.message)
        for rec in caplog.records
        if rec.name == "agy-telemote"
    )


@pytest.mark.asyncio
async def test_scenario_err_boot_01_real_unwritable_directory_degrades_safely(
    tmp_path, monkeypatch, caplog
):
    """Scenario [ERR-BOOT-01]: Real filesystem unwritable directory causes OSError and degrades safely.

    GIVEN a read-only directory where creating PROJECT_DIR raises PermissionError (OSError)
    WHEN bot.post_init(application) runs
    THEN the exception MUST be caught and logged on config.logger
    AND post_init MUST NOT raise an unhandled exception aborting Gateway startup.
    """
    ro_parent = tmp_path / "ro_parent"
    ro_parent.mkdir(parents=True, exist_ok=True)
    unwritable_target = ro_parent / "unwritable_workspace"

    os.chmod(ro_parent, 0o555)
    try:
        mock_app = _make_mock_app()
        db_file = tmp_path / "writable_state.db"

        monkeypatch.setattr(config, "PROJECT_DIR", unwritable_target)
        monkeypatch.setattr(config, "GATEWAY_DIR", unwritable_target / ".gateway")
        monkeypatch.setattr(config, "DB_PATH", db_file)
        monkeypatch.setattr(config, "UPLOADS_DIR", unwritable_target / ".gateway" / "uploads")
        monkeypatch.setattr(db, "init_db", AsyncMock())
        monkeypatch.setattr(db, "sync_all_topics_workspace", AsyncMock())
        monkeypatch.setattr(psutil, "cpu_percent", MagicMock(return_value=15.0))

        with caplog.at_level(logging.WARNING, logger="agy-telemote"):
            await bot.post_init(mock_app)

        assert any(
            rec.levelno in (logging.WARNING, logging.ERROR)
            and ("Failed to create project directory" in rec.message or "Permission denied" in rec.message)
            for rec in caplog.records
            if rec.name == "agy-telemote"
        )
    finally:
        os.chmod(ro_parent, 0o755)


setattr(
    test_scenario_err_boot_01_unwritable_project_dir_mkdir_degrades_safely,
    "ERR-BOOT-01",
    True,
)
setattr(
    test_scenario_err_boot_01_telegram_set_my_commands_failure_degrades_safely,
    "ERR-BOOT-01",
    True,
)
setattr(
    test_scenario_err_boot_01_real_unwritable_directory_degrades_safely,
    "ERR-BOOT-01",
    True,
)


def test_build_application_registers_bind_callback():
    """Bot Application Registers CallbackQueryHandler for bind_confirm and bind_cancel."""
    app = bot.build_application("123456:dummy_test_token")
    registered_handlers = app.handlers[0]

    callback_query_handlers = [
        h for h in registered_handlers if isinstance(h, CallbackQueryHandler)
    ]
    bind_callbacks = [
        h
        for h in callback_query_handlers
        if h.pattern is not None and h.pattern.pattern == r"^bind_(confirm|cancel):"
    ]
    assert len(bind_callbacks) == 1, (
        "Expected exactly one CallbackQueryHandler registered with pattern '^bind_(confirm|cancel):'"
    )
    assert bind_callbacks[0].callback == commands.bind_callback_handler







