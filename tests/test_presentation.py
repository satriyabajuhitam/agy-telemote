from __future__ import annotations

import ast
import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
import pytest

from telegram.constants import ChatAction, ParseMode
from telegram.error import BadRequest, RetryAfter

from src.turn_runner import ProgressSink
from src.presentation import TelegramProgressSink


def test_turn_runner_has_zero_telegram_imports():
    """Verify that src/turn_runner.py contains zero imports from the telegram package."""
    runner_path = Path(__file__).resolve().parent.parent / "src" / "turn_runner.py"
    assert runner_path.is_file(), f"turn_runner.py not found at {runner_path}"

    tree = ast.parse(runner_path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("telegram"), (
                    f"Forbidden telegram import found in src/turn_runner.py: {alias.name}"
                )
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            assert not mod.startswith("telegram"), (
                f"Forbidden telegram from-import found in src/turn_runner.py: from {mod} import ..."
            )


def test_telegram_progress_sink_protocol_conformance():
    """Verify that TelegramProgressSink conforms to ProgressSink runtime checkable Protocol."""
    bot = AsyncMock()
    sink = TelegramProgressSink(bot=bot, chat_id=1, thread_id=2)
    assert isinstance(sink, ProgressSink)


@pytest.mark.asyncio
async def test_telegram_progress_sink_typing_heartbeat():
    """Verify typing heartbeat delivery, throttling within 4 seconds, and re-send after window."""
    bot = AsyncMock()
    sink = TelegramProgressSink(bot=bot, chat_id=10, thread_id=20)

    # First heartbeat triggers ChatAction.TYPING
    await sink.on_heartbeat()
    assert bot.send_chat_action.call_count == 1
    call_kwargs = bot.send_chat_action.call_args.kwargs
    assert call_kwargs["chat_id"] == 10
    assert call_kwargs["message_thread_id"] == 20
    assert call_kwargs["action"] == ChatAction.TYPING

    # Rapid second heartbeat is throttled (< 4.0s)
    await sink.on_heartbeat()
    assert bot.send_chat_action.call_count == 1

    # Heartbeat after simulating elapsed time triggers send again
    sink._last_typing_time -= 5.0
    await sink.on_heartbeat()
    assert bot.send_chat_action.call_count == 2

    # Heartbeat exception handled gracefully
    bot.send_chat_action.side_effect = RuntimeError("Network flap")
    sink._last_typing_time -= 5.0
    await sink.on_heartbeat()
    assert bot.send_chat_action.call_count == 3


@pytest.mark.asyncio
async def test_telegram_progress_sink_typing_heartbeat_thread_zero():
    """Verify thread_id 0 sets send_thread_id to None for general topic."""
    bot = AsyncMock()
    sink = TelegramProgressSink(bot=bot, chat_id=10, thread_id=0)
    assert sink.send_thread_id is None

    await sink.on_heartbeat()
    assert bot.send_chat_action.call_args.kwargs["message_thread_id"] is None


@pytest.mark.asyncio
async def test_telegram_progress_sink_status_initial_send_and_markdown_fallback():
    """Verify initial status message sending with markdown fallback on parsing error."""
    bot = AsyncMock()
    status_msg = MagicMock(message_id=505)

    # First attempt fails markdown parsing, fallback succeeds
    bot.send_message.side_effect = [BadRequest("Can't parse markdown"), status_msg]

    sink = TelegramProgressSink(bot=bot, chat_id=10, thread_id=20)
    await sink.on_status("`Processing *bold* item_1`")

    assert bot.send_message.call_count == 2
    # First attempt used markdown
    assert bot.send_message.call_args_list[0].kwargs["parse_mode"] == ParseMode.MARKDOWN
    # Fallback stripped markdown chars
    fallback_kwargs = bot.send_message.call_args_list[1].kwargs
    assert fallback_kwargs["parse_mode"] is None
    assert fallback_kwargs["text"] == "Processing bold item1"
    assert sink.status_msg_id == 505


@pytest.mark.asyncio
async def test_telegram_progress_sink_status_debouncing():
    """Verify rapid status updates are debounced and only latest pending text is edited."""
    bot = AsyncMock()
    status_msg = MagicMock(message_id=777)
    bot.send_message.return_value = status_msg

    sink = TelegramProgressSink(bot=bot, chat_id=10, thread_id=20, debounce_interval=0.1)

    # Initial status sends message
    await sink.on_status("Initial status")
    assert sink.status_msg_id == 777
    assert bot.send_message.call_count == 1
    assert bot.edit_message_text.call_count == 0

    # Rapid updates within debounce window
    await sink.on_status("Update 1")
    await sink.on_status("Update 2")
    assert bot.edit_message_text.call_count == 0

    # Await debounce window to expire
    await asyncio.sleep(0.15)
    assert bot.edit_message_text.call_count == 1
    assert "Update 2" in bot.edit_message_text.call_args.kwargs["text"]

    # Identical text is ignored
    await sink.on_status("Update 2")
    assert bot.edit_message_text.call_count == 1


@pytest.mark.asyncio
async def test_telegram_progress_sink_edit_status_error_handling():
    """Verify _edit_status_text handles RetryAfter, message not modified, and fallback."""
    bot = AsyncMock()
    sink = TelegramProgressSink(bot=bot, chat_id=10, status_msg_id=123)

    # 1. RetryAfter
    retry_exc = RetryAfter(retry_after=0.01)
    bot.edit_message_text.side_effect = [retry_exc, MagicMock()]
    await sink._edit_status_text("Retried text")
    assert bot.edit_message_text.call_count == 1

    # 2. BadRequest: message is not modified is silently ignored
    bot.edit_message_text.reset_mock()
    bot.edit_message_text.side_effect = BadRequest("Message is not modified")
    await sink._edit_status_text("Same text")
    assert bot.edit_message_text.call_count == 1

    # 3. BadRequest: markdown formatting error falls back to stripped plain text
    bot.edit_message_text.reset_mock()
    bot.edit_message_text.side_effect = [BadRequest("Entities error"), MagicMock()]
    await sink._edit_status_text("*bad* `code`")
    assert bot.edit_message_text.call_count == 2
    assert bot.edit_message_text.call_args_list[1].kwargs["parse_mode"] is None
    assert bot.edit_message_text.call_args_list[1].kwargs["text"] == "bad code"


@pytest.mark.asyncio
async def test_telegram_progress_sink_on_artifact(tmp_path):
    """Verify artifact uploads valid files and ignores non-existent paths."""
    bot = AsyncMock()
    sink = TelegramProgressSink(bot=bot, chat_id=10, thread_id=20)

    # 1. Nonexistent file is safely ignored
    await sink.on_artifact(tmp_path / "nonexistent.txt", "text/plain")
    bot.send_document.assert_not_called()

    # 2. Valid file is uploaded
    artifact_file = tmp_path / "summary.pdf"
    artifact_file.write_bytes(b"%PDF-1.4 test")

    await sink.on_artifact(artifact_file, "application/pdf")
    assert bot.send_document.call_count == 1
    kwargs = bot.send_document.call_args.kwargs
    assert kwargs["chat_id"] == 10
    assert kwargs["message_thread_id"] == 20
    assert "summary.pdf" in kwargs["caption"]
    assert kwargs["parse_mode"] == ParseMode.MARKDOWN


@pytest.mark.asyncio
async def test_telegram_progress_sink_on_milestone():
    """Verify milestone delivery deletes status bubble, delivers markdown, and tracks milestone flag."""
    bot = AsyncMock()
    mock_delivery = AsyncMock()
    sink = TelegramProgressSink(
        bot=bot,
        chat_id=10,
        thread_id=20,
        status_msg_id=888,
        delivery_fn=mock_delivery,
    )

    # Empty text returns False
    res_empty = await sink.on_milestone("")
    assert res_empty is False
    assert mock_delivery.call_count == 0

    # Valid milestone deletes status and delivers
    res = await sink.on_milestone("### Milestone 1\nProgress accomplished.")
    assert res is True
    assert sink._has_delivered_milestone is True
    assert bot.delete_message.call_count == 1
    assert bot.delete_message.call_args.kwargs["message_id"] == 888
    assert sink.status_msg_id is None
    mock_delivery.assert_called_once_with(
        bot, 10, 20, "### Milestone 1\nProgress accomplished."
    )

    # Failed delivery returns False
    mock_delivery.side_effect = RuntimeError("Telegram send failed")
    res_fail = await sink.on_milestone("### Milestone 2")
    assert res_fail is False


@pytest.mark.asyncio
async def test_telegram_progress_sink_on_complete_and_reaction():
    """Verify on_complete deletes status, sets reaction to checkmark, and delivers text."""
    bot = AsyncMock()
    mock_delivery = AsyncMock()
    sink = TelegramProgressSink(
        bot=bot,
        chat_id=10,
        thread_id=20,
        status_msg_id=777,
        user_message_id=123,
        delivery_fn=mock_delivery,
    )

    await sink.on_complete("Turn complete response", artifacts=[])
    assert bot.delete_message.call_count == 1
    assert sink.status_msg_id is None
    assert bot.set_message_reaction.call_count == 1
    reaction = bot.set_message_reaction.call_args.kwargs["reaction"]
    assert len(reaction) == 1
    assert reaction[0].emoji == "✅"
    mock_delivery.assert_called_once_with(bot, 10, 20, "Turn complete response")


@pytest.mark.asyncio
async def test_telegram_progress_sink_on_complete_default_message():
    """Verify on_complete sends default message if empty text and no milestone was delivered."""
    bot = AsyncMock()
    sink = TelegramProgressSink(
        bot=bot,
        chat_id=10,
        thread_id=20,
        user_message_id=123,
    )

    await sink.on_complete("", artifacts=[])
    assert bot.send_message.call_count == 1
    assert "✅ Beres!" in bot.send_message.call_args.kwargs["text"]

    # If milestone was already delivered, no default completion message sent
    bot.send_message.reset_mock()
    sink._has_delivered_milestone = True
    await sink.on_complete("", artifacts=[])
    bot.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_telegram_progress_sink_on_error_clears_reaction():
    """Verify on_error deletes status, clears reaction, and delivers error."""
    bot = AsyncMock()
    mock_delivery = AsyncMock()
    sink = TelegramProgressSink(
        bot=bot,
        chat_id=10,
        thread_id=20,
        status_msg_id=777,
        user_message_id=123,
        delivery_fn=mock_delivery,
    )

    await sink.on_error("Subprocess crashed")
    assert bot.delete_message.call_count == 1
    assert bot.set_message_reaction.call_count == 1
    reaction = bot.set_message_reaction.call_args.kwargs["reaction"]
    assert reaction == []  # reaction cleared

    mock_delivery.assert_called_once_with(bot, 10, 20, "⚠️ Subprocess crashed")


@pytest.mark.asyncio
async def test_safe_set_reaction_nested_bot_and_error_handling():
    """Verify _safe_set_reaction handles bot.bot wrapper and absorbs errors safely."""
    nested_bot = MagicMock(spec=["bot"])
    nested_bot.bot = MagicMock()
    nested_bot.bot.set_message_reaction = AsyncMock()
    sink = TelegramProgressSink(bot=nested_bot, chat_id=10, user_message_id=999)

    await sink._safe_set_reaction("🔥")
    nested_bot.bot.set_message_reaction.assert_awaited_once()

    # When bot is None or user_message_id is None, no-op
    sink_no_user = TelegramProgressSink(bot=nested_bot, chat_id=10, user_message_id=None)
    await sink_no_user._safe_set_reaction("🔥")

    # When set_message_reaction throws, error is absorbed
    nested_bot.bot.set_message_reaction.side_effect = RuntimeError("Reaction failed")
    await sink._safe_set_reaction("🔥")
