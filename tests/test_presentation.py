from __future__ import annotations

import ast
import asyncio
from datetime import timedelta
import logging
from pathlib import Path
import re
import time
from typing import Any, Optional
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from telegram import ForceReply, ReactionTypeEmoji
from telegram.constants import ChatAction, ParseMode
from telegram.error import BadRequest, NetworkError, RetryAfter, TelegramError, TimedOut

from src import config, db
from src.handlers import commands
from src.turn_runner import ProgressSink
from tests.test_commands import make_mock_update
from src.presentation import (
    EMERGENCY_ROOT_FALLBACK_PREFIX,
    MAX_RETRIES,
    MAX_STATUS_LENGTH,
    TelegramProgressSink,
    _emergency_root_fallback,
    _execute_with_retry,
    _is_entity_parse_error,
    deliver_text,
    get_retry_delay,
    safe_edit_message_text,
    safe_reply,
    set_reaction,
    truncate_topic_title,
)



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


def test_formatting_has_zero_telegram_imports():
    """Verify that src/formatting.py contains zero imports from the telegram package."""
    formatting_path = Path(__file__).resolve().parent.parent / "src" / "formatting.py"
    assert formatting_path.is_file(), f"formatting.py not found at {formatting_path}"

    tree = ast.parse(formatting_path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("telegram"), (
                    f"Forbidden telegram import found in src/formatting.py: {alias.name}"
                )
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            assert not mod.startswith("telegram"), (
                f"Forbidden telegram from-import found in src/formatting.py: from {mod} import ..."
            )


def test_presentation_exports():
    """Verify src/presentation.py exports required delivery and resilience primitives."""
    assert MAX_RETRIES == 3
    assert MAX_STATUS_LENGTH == 4000
    assert callable(deliver_text)
    assert callable(safe_reply)
    assert callable(safe_edit_message_text)
    assert callable(set_reaction)
    assert callable(get_retry_delay)


def test_telegram_progress_sink_protocol_conformance():
    """Verify that TelegramProgressSink conforms to ProgressSink runtime checkable Protocol."""
    bot = AsyncMock()
    sink = TelegramProgressSink(bot=bot, chat_id=1, thread_id=2)
    assert isinstance(sink, ProgressSink)


def test_telegram_progress_sink_default_delivery_fn():
    """Verify TelegramProgressSink delegates to deliver_text by default."""
    bot = AsyncMock()
    sink = TelegramProgressSink(bot=bot, chat_id=1)
    assert sink.delivery_fn is deliver_text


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
@getattr(pytest.mark, "STATUS-PLAIN-01")
async def test_telegram_progress_sink_initial_send_plain_text_status_plain_01():
    """[STATUS-PLAIN-01] Ephemeral status message creation uses plain text (parse_mode=None).

    GIVEN a TelegramProgressSink instance with no existing status message (status_msg_id = None),
    AND an incoming status update string containing arbitrary characters,
    WHEN on_status(text) is invoked,
    THEN effective_bot.send_message MUST be invoked with parse_mode=None,
    AND legacy ParseMode.MARKDOWN MUST NOT be used for status message dispatch,
    AND status_msg_id MUST be recorded from the sent message.
    """
    bot = AsyncMock()
    status_msg = MagicMock(message_id=505)
    bot.send_message.return_value = status_msg

    sink = TelegramProgressSink(bot=bot, chat_id=10, thread_id=20)
    assert sink.status_msg_id is None

    complex_status = "[Tool] execute_bash(cmd='ls -la *.* | grep _foo') & unclosed *bold"
    await sink.on_status(complex_status)

    assert bot.send_message.call_count == 1
    call_kwargs = bot.send_message.call_args.kwargs
    assert call_kwargs["chat_id"] == 10
    assert call_kwargs["message_thread_id"] == 20
    assert call_kwargs["text"] == complex_status
    assert call_kwargs["parse_mode"] is None
    assert call_kwargs["parse_mode"] != ParseMode.MARKDOWN
    assert sink.status_msg_id == 505


@pytest.mark.asyncio
@getattr(pytest.mark, "STATUS-PLAIN-02")
async def test_telegram_progress_sink_edit_status_plain_text_status_plain_02():
    """[STATUS-PLAIN-02] Ephemeral status edits use plain text (parse_mode=None).

    GIVEN a TelegramProgressSink instance with an active status bubble (status_msg_id = 123),
    AND an updated status text string,
    WHEN _edit_status_text(text) executes (directly or after debounce resolution),
    THEN safe_edit_message_text MUST be invoked with parse_mode=None,
    AND legacy ParseMode.MARKDOWN MUST NOT be passed as the edit parse_mode.
    """
    bot = AsyncMock()
    sink = TelegramProgressSink(bot=bot, chat_id=10, thread_id=20, status_msg_id=123)

    # 1. Direct _edit_status_text execution
    with patch("src.presentation.safe_edit_message_text", new_callable=AsyncMock) as mock_safe_edit:
        mock_safe_edit.return_value = True
        await sink._edit_status_text("Updated status text with _raw_ markdown `chars`")

        mock_safe_edit.assert_awaited_once_with(
            bot,
            10,
            123,
            "Updated status text with _raw_ markdown `chars`",
            parse_mode=None,
        )
        assert mock_safe_edit.call_args.kwargs.get("parse_mode") is None
        assert mock_safe_edit.call_args.kwargs.get("parse_mode") != ParseMode.MARKDOWN

    # 2. Debounce resolution path
    sink_debounced = TelegramProgressSink(
        bot=bot, chat_id=10, thread_id=20, status_msg_id=123, debounce_interval=0.8
    )
    sink_debounced._last_edit_time = time.time()
    with patch("src.presentation.safe_edit_message_text", new_callable=AsyncMock) as mock_safe_edit:
        mock_safe_edit.return_value = True
        with patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
            await sink_debounced.on_status("Debounced status *unclosed")
            assert sink_debounced._debounce_task is not None
            await sink_debounced._debounce_task

        mock_safe_edit.assert_awaited_once_with(
            bot,
            10,
            123,
            "Debounced status *unclosed",
            parse_mode=None,
        )
        assert mock_safe_edit.call_args.kwargs.get("parse_mode") is None
        assert mock_safe_edit.call_args.kwargs.get("parse_mode") != ParseMode.MARKDOWN
        mock_sleep.assert_awaited()


@pytest.mark.asyncio
@getattr(pytest.mark, "EDGE-SPECIAL-CHARS")
async def test_telegram_progress_sink_unescaped_special_chars_edge_special_chars():
    """[EDGE-SPECIAL-CHARS] Complex reasoning with unescaped markdown characters renders cleanly without API rejection.

    GIVEN a TelegramProgressSink instance,
    AND a dynamic status text containing unescaped special characters such as
    "[Tool] execute_bash(cmd='ls -la *.* | grep _foo')" and unclosed markdown brackets,
    WHEN on_status(text) is invoked to send or edit the status bubble,
    THEN the message MUST be dispatched to Telegram with parse_mode=None,
    AND no fallback retry requests MUST be triggered.
    """
    bot = AsyncMock()
    status_msg = MagicMock(message_id=999)
    bot.send_message.return_value = status_msg

    sink = TelegramProgressSink(bot=bot, chat_id=10, thread_id=20)
    raw_tool_call = "[Tool] execute_bash(cmd='ls -la *.* | grep _foo') *bold [unclosed"

    # Send initial status
    await sink.on_status(raw_tool_call)
    assert bot.send_message.call_count == 1
    assert bot.send_message.call_args.kwargs["parse_mode"] is None
    assert bot.send_message.call_args.kwargs["text"] == raw_tool_call
    assert sink.status_msg_id == 999

    # Edit status directly (advancing time beyond debounce window)
    sink._last_edit_time -= 2.0
    bot.edit_message_text.return_value = MagicMock()
    updated_raw_tool_call = "[Tool] read_file(path='/tmp/a_b_c*.*') `unclosed code"
    await sink.on_status(updated_raw_tool_call)

    assert bot.edit_message_text.call_count == 1
    assert bot.edit_message_text.call_args.kwargs["parse_mode"] is None
    assert bot.edit_message_text.call_args.kwargs["text"] == updated_raw_tool_call


@pytest.mark.asyncio
@getattr(pytest.mark, "EDGE-STATUS-PAYLOAD-BOUNDS")
async def test_telegram_progress_sink_payload_bounds_edge_status_payload_bounds() -> None:
    """[EDGE-STATUS-PAYLOAD-BOUNDS] Extremely long status update is safely bounded to prevent Telegram payload rejection.

    GIVEN a TelegramProgressSink instance with an active status bubble,
    AND an incoming status text exceeding 4000 characters from voluminous tool execution output,
    WHEN _edit_status_text(text) is invoked,
    THEN the dispatched status text MUST be bounded within Telegram single-message limits (at most 4000 characters),
    AND Telegram API MUST NOT reject the edit with BadRequest("Message is too long").
    """
    bot = AsyncMock()

    async def mock_edit_message_text(*args: Any, **kwargs: Any) -> MagicMock:
        sent_text = kwargs.get("text", "")
        if len(sent_text) > MAX_STATUS_LENGTH:
            raise BadRequest("Message is too long")
        return MagicMock()

    bot.edit_message_text.side_effect = mock_edit_message_text
    sink = TelegramProgressSink(bot=bot, chat_id=10, thread_id=20, status_msg_id=123)

    voluminous_text = f"[Tool] execution output:\n{'X' * 5000}"
    assert len(voluminous_text) > MAX_STATUS_LENGTH

    res = await sink._edit_status_text(voluminous_text)

    assert res is True
    assert bot.edit_message_text.call_count == 1
    call_kwargs = bot.edit_message_text.call_args.kwargs
    assert len(call_kwargs["text"]) <= MAX_STATUS_LENGTH
    assert len(call_kwargs["text"]) == MAX_STATUS_LENGTH
    assert call_kwargs["text"] == voluminous_text[:MAX_STATUS_LENGTH]
    assert call_kwargs["parse_mode"] is None

    bot.edit_message_text.reset_mock()
    sink._last_edit_time -= 2.0
    another_voluminous_text = f"[Tool] another verbose output:\n{'Y' * 4500}"
    await sink.on_status(another_voluminous_text)

    assert bot.edit_message_text.call_count == 1
    on_status_kwargs = bot.edit_message_text.call_args.kwargs
    assert len(on_status_kwargs["text"]) <= MAX_STATUS_LENGTH
    assert len(on_status_kwargs["text"]) == MAX_STATUS_LENGTH
    assert on_status_kwargs["text"] == another_voluminous_text[:MAX_STATUS_LENGTH]
    assert on_status_kwargs["parse_mode"] is None

    init_bot = AsyncMock()

    async def mock_send_message(*args: Any, **kwargs: Any) -> MagicMock:
        sent_text = kwargs.get("text", "")
        if len(sent_text) > MAX_STATUS_LENGTH:
            raise BadRequest("Message is too long")
        return MagicMock(message_id=456)

    init_bot.send_message.side_effect = mock_send_message
    fresh_sink = TelegramProgressSink(bot=init_bot, chat_id=10, thread_id=20)
    await fresh_sink.on_status(voluminous_text)

    assert init_bot.send_message.call_count == 1
    init_kwargs = init_bot.send_message.call_args.kwargs
    assert len(init_kwargs["text"]) <= MAX_STATUS_LENGTH
    assert len(init_kwargs["text"]) == MAX_STATUS_LENGTH
    assert init_kwargs["text"] == voluminous_text[:MAX_STATUS_LENGTH]
    assert init_kwargs["parse_mode"] is None
    assert fresh_sink.status_msg_id == 456


@pytest.mark.asyncio
async def test_telegram_progress_sink_status_debouncing():
    """Verify rapid status updates are debounced and only latest pending text is edited."""
    bot = AsyncMock()
    status_msg = MagicMock(message_id=777)
    bot.send_message.return_value = status_msg

    sink = TelegramProgressSink(bot=bot, chat_id=10, thread_id=20, debounce_interval=0.8)

    with patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
        # Initial status sends message
        await sink.on_status("Initial status")
        assert sink.status_msg_id == 777
        assert bot.send_message.call_count == 1
        assert bot.edit_message_text.call_count == 0

        # Rapid updates within debounce window
        await sink.on_status("Update 1")
        await sink.on_status("Update 2")
        assert bot.edit_message_text.call_count == 0
        assert sink._debounce_task is not None

        # Await debounce task to complete with mocked sleep
        await sink._debounce_task
        assert bot.edit_message_text.call_count == 1
        assert "Update 2" in bot.edit_message_text.call_args.kwargs["text"]
        mock_sleep.assert_awaited()

        # Identical text is ignored
        await sink.on_status("Update 2")
        assert bot.edit_message_text.call_count == 1


@pytest.mark.asyncio
@getattr(pytest.mark, "EDGE-DEBOUNCE-RAPID-UPDATES")
async def test_telegram_progress_sink_debounce_rapid_updates_edge_debounce_rapid_updates() -> None:
    """[EDGE-DEBOUNCE-RAPID-UPDATES] Rapid status updates debounce cleanly without entity parse errors.

    GIVEN a TelegramProgressSink instance with debounce_interval = 0.8,
    AND three rapid status updates arrive within 0.2 seconds, each containing raw formatting characters (`_`, `*`, ` ` `),
    WHEN on_status(text) is invoked for each update,
    THEN intermediate updates MUST be debounced into a single edit task,
    AND the final edit dispatched to Telegram MUST use parse_mode=None,
    AND all raw formatting characters MUST render as literal plain text.
    """
    bot = AsyncMock()
    bot.edit_message_text.return_value = MagicMock()
    sink = TelegramProgressSink(
        bot=bot, chat_id=10, thread_id=20, status_msg_id=123, debounce_interval=0.8
    )
    sink._last_edit_time = time.time()

    u1 = "[Step 1] Initializing _container_ with *flags* `run_v1`"
    u2 = "[Step 2] Processing _ast_ nodes with *scanner* `token_v2`"
    u3 = "[Step 3] Finalizing _execution_ with *result* `output_v3`"

    with patch("asyncio.sleep", new_callable=AsyncMock):
        # 3 rapid status updates within 0.2s window
        await sink.on_status(u1)
        await sink.on_status(u2)
        await sink.on_status(u3)

        # Before debounce task resolves, intermediate updates are held back
        assert bot.edit_message_text.call_count == 0
        assert sink._debounce_task is not None

        # Resolve debounce task
        await sink._debounce_task

    # Intermediate updates debounced into a single edit task
    assert bot.edit_message_text.call_count == 1
    call_kwargs = bot.edit_message_text.call_args.kwargs
    assert call_kwargs["chat_id"] == 10
    assert call_kwargs["message_id"] == 123
    assert call_kwargs["text"] == u3
    assert call_kwargs["parse_mode"] is None
    # All raw formatting characters render as literal plain text
    assert "_execution_" in call_kwargs["text"]
    assert "*result*" in call_kwargs["text"]
    assert "`output_v3`" in call_kwargs["text"]

    # Also verify debounce behavior following initial status creation
    init_bot = AsyncMock()
    init_bot.send_message.return_value = MagicMock(message_id=456)
    init_bot.edit_message_text.return_value = MagicMock()
    fresh_sink = TelegramProgressSink(
        bot=init_bot, chat_id=10, thread_id=20, debounce_interval=0.8
    )
    with patch("asyncio.sleep", new_callable=AsyncMock):
        # Initial message send
        await fresh_sink.on_status("Initial status")
        assert init_bot.send_message.call_count == 1
        assert init_bot.edit_message_text.call_count == 0

        # Rapid updates within 0.2s of message creation
        await fresh_sink.on_status(u1)
        await fresh_sink.on_status(u2)
        await fresh_sink.on_status(u3)

        assert init_bot.edit_message_text.call_count == 0
        assert fresh_sink._debounce_task is not None
        await fresh_sink._debounce_task

    assert init_bot.edit_message_text.call_count == 1
    fresh_kwargs = init_bot.edit_message_text.call_args.kwargs
    assert fresh_kwargs["text"] == u3
    assert fresh_kwargs["parse_mode"] is None


@pytest.mark.asyncio
@getattr(pytest.mark, "EDGE-EMPTY-STATUS-NOOP")
async def test_telegram_progress_sink_empty_status_noop_edge_empty_status_noop() -> None:
    """[EDGE-EMPTY-STATUS-NOOP] Empty or whitespace-only status updates are silent no-ops.

    GIVEN a TelegramProgressSink instance,
    AND a status invocation with empty string "" or None (or whitespace-only),
    WHEN on_status(text) is called,
    THEN on_status MUST return immediately without creating or editing messages,
    AND no network requests MUST be dispatched to Telegram.
    """
    # 1. Fresh sink with no status message yet
    bot_fresh = AsyncMock()
    sink_fresh = TelegramProgressSink(bot=bot_fresh, chat_id=10, thread_id=20)

    for empty_input in ("", None, "   ", "\t\r\n "):
        await sink_fresh.on_status(empty_input)  # type: ignore[arg-type]

    assert bot_fresh.send_message.call_count == 0
    assert bot_fresh.edit_message_text.call_count == 0
    assert sink_fresh.status_msg_id is None
    assert sink_fresh._debounce_task is None

    # 2. Existing sink with active status bubble
    bot_active = AsyncMock()
    sink_active = TelegramProgressSink(
        bot=bot_active, chat_id=10, thread_id=20, status_msg_id=789
    )

    for empty_input in ("", None, "   ", "\t\r\n "):
        await sink_active.on_status(empty_input)  # type: ignore[arg-type]

    assert bot_active.send_message.call_count == 0
    assert bot_active.edit_message_text.call_count == 0
    assert sink_active.status_msg_id == 789
    assert sink_active._debounce_task is None


@pytest.mark.asyncio
async def test_telegram_progress_sink_edit_status_error_handling():
    """Verify _edit_status_text handles RetryAfter, message not modified, and fallback."""
    bot = AsyncMock()
    sink = TelegramProgressSink(bot=bot, chat_id=10, status_msg_id=123)

    # 1. RetryAfter retries and succeeds
    retry_exc = RetryAfter(retry_after=0.01)
    bot.edit_message_text.side_effect = [retry_exc, MagicMock()]
    with patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
        await sink._edit_status_text("Retried text")
        assert bot.edit_message_text.call_count == 2
        mock_sleep.assert_awaited_once_with(0.01)

    # 2. BadRequest: message is not modified is silently ignored
    bot.edit_message_text.reset_mock()
    bot.edit_message_text.side_effect = BadRequest("Message is not modified")
    await sink._edit_status_text("Same text")
    assert bot.edit_message_text.call_count == 1

    # 3. Plain text dispatch: parse_mode is None directly without entities error fallback
    bot.edit_message_text.reset_mock()
    bot.edit_message_text.side_effect = None
    bot.edit_message_text.return_value = MagicMock()
    await sink._edit_status_text("*bad* `code`")
    assert bot.edit_message_text.call_count == 1
    assert bot.edit_message_text.call_args.kwargs["parse_mode"] is None
    assert bot.edit_message_text.call_args.kwargs["text"] == "*bad* `code`"


@pytest.mark.asyncio
async def test_telegram_progress_sink_status_suppresses_consecutive_identical():
    """Verify consecutive identical status updates are suppressed without redundant API calls."""
    bot = AsyncMock()
    status_msg = MagicMock(message_id=101)
    bot.send_message.return_value = status_msg

    sink = TelegramProgressSink(bot=bot, chat_id=10, debounce_interval=0.8)
    with patch("asyncio.sleep", new_callable=AsyncMock):
        # Initial status sent
        await sink.on_status("Working")
        assert bot.send_message.call_count == 1

        # Immediate consecutive identical status: suppressed
        await sink.on_status("Working")
        assert bot.send_message.call_count == 1
        assert bot.edit_message_text.call_count == 0

        # New status queues debounce
        await sink.on_status("Compiling")
        assert sink._pending_status_text == "Compiling"

        # Repeated status while debouncing: suppressed
        await sink.on_status("Compiling")
        assert sink._pending_status_text == "Compiling"

        assert sink._debounce_task is not None
        await sink._debounce_task
        assert bot.edit_message_text.call_count == 1
        assert "Compiling" in bot.edit_message_text.call_args.kwargs["text"]

        # Repeated status after debounce completed: suppressed
        await sink.on_status("Compiling")
        assert bot.edit_message_text.call_count == 1


@pytest.mark.asyncio
async def test_telegram_progress_sink_on_milestone_cancels_pending_debounce():
    """Verify on_milestone cancels pending debounce task, deletes status, and flags milestone."""
    bot = AsyncMock()
    mock_delivery = AsyncMock()
    sink = TelegramProgressSink(
        bot=bot,
        chat_id=10,
        thread_id=20,
        status_msg_id=555,
        delivery_fn=mock_delivery,
        debounce_interval=0.8,
    )
    sink._last_edit_time = time.time()

    with patch("asyncio.sleep", new_callable=AsyncMock):
        # Trigger a pending debounce edit
        await sink.on_status("Pending work")
        assert sink._debounce_task is not None
        debounce_task = sink._debounce_task

        # on_milestone cancels pending debounce and cleans up
        res = await sink.on_milestone("### Milestone Delivered")
        assert res is True
        assert sink._has_delivered_milestone is True
        assert debounce_task.cancelled() or debounce_task.done()
        assert sink._debounce_task is None
        assert sink.status_msg_id is None
        bot.delete_message.assert_called_once_with(chat_id=10, message_id=555)
        mock_delivery.assert_called_once_with(bot, 10, 20, "### Milestone Delivered")


@pytest.mark.asyncio
async def test_telegram_progress_sink_on_complete_suppresses_redundant_when_milestone_delivered():
    """Verify on_complete suppresses default completion message when milestone was delivered."""
    bot = AsyncMock()
    mock_delivery = AsyncMock()
    sink = TelegramProgressSink(
        bot=bot,
        chat_id=10,
        thread_id=20,
        user_message_id=999,
        delivery_fn=mock_delivery,
    )

    # Simulate milestone delivered
    sink._has_delivered_milestone = True

    # on_complete with empty text and no artifacts
    await sink.on_complete("", artifacts=[])
    bot.send_message.assert_not_called()
    mock_delivery.assert_not_called()
    # Still sets completion reaction
    bot.set_message_reaction.assert_called_once()
    reaction = bot.set_message_reaction.call_args.kwargs["reaction"]
    assert len(reaction) == 1 and reaction[0].emoji == "👍"


@pytest.mark.asyncio
async def test_telegram_progress_sink_on_complete_with_text_after_milestone():
    """Verify on_complete delivers remaining final text even if milestone was delivered."""
    bot = AsyncMock()
    mock_delivery = AsyncMock()
    sink = TelegramProgressSink(
        bot=bot,
        chat_id=10,
        thread_id=20,
        user_message_id=999,
        delivery_fn=mock_delivery,
    )
    sink._has_delivered_milestone = True

    await sink.on_complete("Final conclusion text", artifacts=[])
    mock_delivery.assert_called_once_with(bot, 10, 20, "Final conclusion text")
    bot.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_telegram_progress_sink_on_error_cancels_debounce_and_cleans_up():
    """Verify on_error cancels pending debounce, deletes status, clears reaction, delivers error."""
    bot = AsyncMock()
    mock_delivery = AsyncMock()
    sink = TelegramProgressSink(
        bot=bot,
        chat_id=10,
        thread_id=20,
        status_msg_id=777,
        user_message_id=888,
        delivery_fn=mock_delivery,
        debounce_interval=0.8,
    )
    sink._last_edit_time = time.time()

    with patch("asyncio.sleep", new_callable=AsyncMock):
        await sink.on_status("Will crash soon")
        debounce_task = sink._debounce_task
        assert debounce_task is not None

        await sink.on_error("Fatal internal error")
        assert debounce_task.cancelled() or debounce_task.done()
        assert sink._debounce_task is None
        assert sink.status_msg_id is None
        bot.delete_message.assert_called_once_with(chat_id=10, message_id=777)
        bot.set_message_reaction.assert_called_once_with(chat_id=10, message_id=888, reaction=[])
        mock_delivery.assert_called_once_with(bot, 10, 20, "⚠️ Fatal internal error")


@pytest.mark.asyncio
async def test_telegram_progress_sink_on_error_prevents_duplicate_warning_emoji():
    """Verify on_error does not prepend duplicate warning emojis when error text already has one."""
    bot = AsyncMock()
    mock_delivery = AsyncMock()
    sink = TelegramProgressSink(
        bot=bot,
        chat_id=10,
        thread_id=20,
        delivery_fn=mock_delivery,
    )
    await sink.on_error("⚠️ Agent execution failed: timeout")
    mock_delivery.assert_called_once_with(bot, 10, 20, "⚠️ Agent execution failed: timeout")


@pytest.mark.asyncio
async def test_telegram_progress_sink_cancel_lifecycle():
    """Verify cancel() cancels debounce, deletes status, and clears reaction."""
    bot = AsyncMock()
    sink = TelegramProgressSink(
        bot=bot,
        chat_id=10,
        thread_id=20,
        status_msg_id=111,
        user_message_id=222,
        debounce_interval=0.8,
    )
    sink._last_edit_time = time.time()

    with patch("asyncio.sleep", new_callable=AsyncMock):
        await sink.on_status("In progress")
        assert sink._debounce_task is not None

        await sink.cancel()
        assert sink._debounce_task is None
        assert sink.status_msg_id is None
        bot.delete_message.assert_called_once_with(chat_id=10, message_id=111)
        bot.set_message_reaction.assert_called_once_with(chat_id=10, message_id=222, reaction=[])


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


@pytest.mark.parametrize(
    "error_cls,error_args,expected_msg",
    [
        (NetworkError, ("Telegram server connection reset",), "Telegram server connection reset"),
        (TimedOut, ("Telegram upload timed out",), "Telegram upload timed out"),
        (TelegramError, ("Bad Gateway",), "Bad Gateway"),
        (RetryAfter, (5,), "Flood control exceeded. Retry in 5 seconds"),
    ],
)
@pytest.mark.asyncio
@getattr(pytest.mark, "ERR-ART-UPLOAD-FAIL")
async def test_telegram_progress_sink_artifact_upload_error(
    tmp_path, caplog, error_cls, error_args, expected_msg
):
    """[ERR-ART-UPLOAD-FAIL] Catches Telegram API errors during document upload,
    logs error, returns False, and preserves sink readiness for turn completion.
    """
    import logging

    bot = AsyncMock()
    bot.send_document = AsyncMock(side_effect=error_cls(*error_args))
    mock_delivery = AsyncMock()
    sink = TelegramProgressSink(
        bot=bot,
        chat_id=10,
        thread_id=20,
        delivery_fn=mock_delivery,
    )

    artifact_file = tmp_path / "report.pdf"
    artifact_file.write_bytes(b"%PDF-1.4 report payload")

    with caplog.at_level(logging.ERROR):
        res = await sink.on_artifact(artifact_file, "application/pdf")

    assert res is False
    assert bot.send_document.call_count == 1
    assert any(
        r.levelno == logging.ERROR
        and "Telegram API error uploading artifact document" in r.message
        and expected_msg in r.message
        for r in caplog.records
    )

    await sink.on_complete("Turn completed cleanly", artifacts=[str(artifact_file)])
    mock_delivery.assert_called_once_with(bot, 10, 20, "Turn completed cleanly")


@pytest.mark.asyncio
async def test_telegram_progress_sink_artifact_invalid_path_handled_gracefully(tmp_path):
    """Verifies None, empty, and non-file paths return False without raising exceptions."""
    bot = AsyncMock()
    sink = TelegramProgressSink(bot=bot, chat_id=10, thread_id=20)

    assert await sink.on_artifact(None, "application/pdf") is False  # type: ignore[arg-type]
    assert await sink.on_artifact("", "application/pdf") is False  # type: ignore[arg-type]
    assert await sink.on_artifact(tmp_path / "does_not_exist.txt", "text/plain") is False
    assert bot.send_document.call_count == 0


@pytest.mark.asyncio
async def test_telegram_progress_sink_artifact_oversized_50mb_guard(tmp_path, caplog):
    """Verifies that artifacts exceeding Telegram's 50MB limit are skipped with a warning."""
    import logging
    from unittest.mock import patch

    bot = AsyncMock()
    sink = TelegramProgressSink(bot=bot, chat_id=10, thread_id=20)
    artifact_file = tmp_path / "oversized.dump"
    artifact_file.write_text("dummy")

    with patch.object(Path, "stat") as mock_stat:
        mock_stat_obj = type("Stat", (), {"st_size": 52 * 1024 * 1024})()
        mock_stat.return_value = mock_stat_obj

        with caplog.at_level(logging.WARNING):
            res = await sink.on_artifact(artifact_file, "application/octet-stream")

    assert res is False
    assert bot.send_document.call_count == 0
    assert any("exceeds Telegram 50MB limit" in r.message for r in caplog.records)


@pytest.mark.asyncio
async def test_telegram_progress_sink_zero_thread_id_coercion(tmp_path):
    """Verifies that thread_id=0 is coerced to None for documents, milestones, and completion."""
    bot = AsyncMock()
    mock_delivery = AsyncMock()
    sink = TelegramProgressSink(bot=bot, chat_id=10, thread_id=0, delivery_fn=mock_delivery)

    artifact_file = tmp_path / "doc.md"
    artifact_file.write_text("# Doc")

    res = await sink.on_artifact(artifact_file, "text/markdown")
    assert res is True
    bot.send_document.assert_called_once()
    assert bot.send_document.call_args.kwargs["message_thread_id"] is None

    await sink.on_milestone("milestone update")
    mock_delivery.assert_called_with(bot, 10, None, "milestone update")

    await sink.on_complete("final update", [])
    mock_delivery.assert_called_with(bot, 10, None, "final update")


@pytest.mark.asyncio
async def test_telegram_progress_sink_artifact_upload_error_cleans_up_status_bubble(
    tmp_path, caplog
):
    """Verifies that an artifact upload error leaves status cleanup intact for turn completion."""
    import logging

    bot = AsyncMock()
    bot.send_document = AsyncMock(side_effect=NetworkError("Network reset"))
    bot.delete_message = AsyncMock()
    mock_delivery = AsyncMock()
    sink = TelegramProgressSink(
        bot=bot,
        chat_id=10,
        thread_id=20,
        delivery_fn=mock_delivery,
    )
    sink.status_msg_id = 999

    artifact_file = tmp_path / "final.md"
    artifact_file.write_text("# Plan")

    with caplog.at_level(logging.ERROR):
        res = await sink.on_artifact(artifact_file, "text/markdown")

    assert res is False
    await sink.on_complete("All done", artifacts=[str(artifact_file)])

    bot.delete_message.assert_called_once_with(chat_id=10, message_id=999)
    assert sink.status_msg_id is None
    mock_delivery.assert_called_once_with(bot, 10, 20, "All done")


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
    mock_delivery.assert_called_once_with(bot, 10, 20, "### Milestone 1\nProgress accomplished.")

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
    assert reaction[0].emoji == "👍"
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
    assert "✅ Done!" in bot.send_message.call_args.kwargs["text"]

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


@pytest.mark.asyncio
@getattr(pytest.mark, "FALLBACK-02")
async def test_telegram_progress_sink_on_complete_sequences_delivery_before_reaction_fallback_02():
    """[FALLBACK-02] TelegramProgressSink on_complete sets thumbs up reaction
    only after confirmed successful delivery of the response text.
    """
    bot = AsyncMock()
    call_order: list[str] = []

    async def fake_delivery(
        bot_arg: Any, chat_id_arg: int, thread_id_arg: Optional[int], text_arg: str
    ) -> list[Any]:
        call_order.append(f"delivery:{text_arg}")
        mock_msg = MagicMock()
        return [mock_msg]

    async def fake_set_reaction(chat_id: int, message_id: int, reaction: list[Any]) -> bool:
        emoji = reaction[0].emoji if reaction else ""
        call_order.append(f"reaction:{emoji}:{message_id}")
        return True

    bot.set_message_reaction = AsyncMock(side_effect=fake_set_reaction)

    sink = TelegramProgressSink(
        bot=bot,
        chat_id=12345,
        thread_id=99,
        user_message_id=501,
        delivery_fn=fake_delivery,
    )

    turn_text = "Refactoring completed successfully"
    await sink.on_complete(turn_text, artifacts=[])

    assert call_order == [
        "delivery:Refactoring completed successfully",
        "reaction:👍:501",
    ]
    bot.set_message_reaction.assert_called_once()
    kwargs = bot.set_message_reaction.call_args.kwargs
    assert kwargs["message_id"] == 501
    assert len(kwargs["reaction"]) == 1
    assert kwargs["reaction"][0].emoji == "👍"


@pytest.mark.asyncio
@getattr(pytest.mark, "ERR-FALLBACK-01")
async def test_telegram_progress_sink_on_complete_unrecoverable_delivery_sets_warning_err_fallback_01():
    """[ERR-FALLBACK-01] Unrecoverable delivery failure (TelegramError) sets warning reaction
    instead of thumbs up and prevents false-green indicator.
    """
    bot = AsyncMock()
    mock_delivery = AsyncMock(side_effect=TelegramError("Network down / unreachable"))
    sink = TelegramProgressSink(
        bot=bot,
        chat_id=12345,
        thread_id=99,
        user_message_id=501,
        delivery_fn=mock_delivery,
    )

    await sink.on_complete("Refactoring completed successfully", artifacts=[])

    # Ensure 👍 was NEVER called
    for call in bot.set_message_reaction.call_args_list:
        reactions = call.kwargs.get("reaction") or []
        for r in reactions:
            assert getattr(r, "emoji", None) != "👍"

    # Ensure ⚠️ was called on message_id=501
    bot.set_message_reaction.assert_called_once()
    kwargs = bot.set_message_reaction.call_args.kwargs
    assert kwargs["message_id"] == 501
    assert len(kwargs["reaction"]) == 1
    assert kwargs["reaction"][0].emoji == "⚠️"


@pytest.mark.asyncio
@getattr(pytest.mark, "ERR-FALLBACK-01")
async def test_telegram_progress_sink_on_complete_zero_delivered_messages_sets_warning_err_fallback_01():
    """[ERR-FALLBACK-01] Delivery returning empty message list sets warning reaction
    instead of thumbs up.
    """
    bot = AsyncMock()
    mock_delivery = AsyncMock(return_value=[])
    sink = TelegramProgressSink(
        bot=bot,
        chat_id=12345,
        thread_id=99,
        user_message_id=501,
        delivery_fn=mock_delivery,
    )

    await sink.on_complete("Refactoring completed successfully", artifacts=[])

    # Ensure 👍 was NEVER called
    for call in bot.set_message_reaction.call_args_list:
        reactions = call.kwargs.get("reaction") or []
        for r in reactions:
            assert getattr(r, "emoji", None) != "👍"

    # Ensure ⚠️ was called on message_id=501
    bot.set_message_reaction.assert_called_once()
    kwargs = bot.set_message_reaction.call_args.kwargs
    assert kwargs["message_id"] == 501
    assert len(kwargs["reaction"]) == 1
    assert kwargs["reaction"][0].emoji == "⚠️"


def test_get_retry_delay():
    """Verify get_retry_delay parses numeric, timedelta, and fallback delays."""
    assert get_retry_delay(RetryAfter(5)) == 5.0
    assert get_retry_delay(RetryAfter(2.5)) == 2.5
    assert get_retry_delay(RetryAfter(timedelta(seconds=4.0))) == 4.0

    mock_invalid = MagicMock(spec=RetryAfter)
    mock_invalid.retry_after = "invalid"
    assert get_retry_delay(mock_invalid) == 1.0

    mock_exc = MagicMock(spec=RetryAfter)
    del mock_exc.retry_after
    assert get_retry_delay(mock_exc) == 1.0

    mock_nan = MagicMock(spec=RetryAfter)
    mock_nan.retry_after = float("nan")
    assert get_retry_delay(mock_nan) == 1.0

    mock_inf = MagicMock(spec=RetryAfter)
    mock_inf.retry_after = float("inf")
    assert get_retry_delay(mock_inf) == 1.0

    mock_neg = MagicMock(spec=RetryAfter)
    mock_neg.retry_after = -5.0
    assert get_retry_delay(mock_neg) == 1.0


@pytest.mark.asyncio
async def test_execute_with_retry_success():
    """Verify _execute_with_retry returns result immediately on success without sleeping."""
    mock_fn = AsyncMock(return_value="success_val")
    res = await _execute_with_retry(mock_fn, "arg1", kw="val", context_name="test_op")
    assert res == "success_val"
    mock_fn.assert_awaited_once_with("arg1", kw="val")


@pytest.mark.asyncio
async def test_execute_with_retry_backoff_and_retry():
    """Verify _execute_with_retry sleeps on RetryAfter and retries up to success."""
    mock_fn = AsyncMock(side_effect=[RetryAfter(2.5), "retried_val"])
    with patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
        res = await _execute_with_retry(mock_fn, context_name="test_backoff")
        assert res == "retried_val"
        mock_sleep.assert_awaited_once_with(2.5)
        assert mock_fn.call_count == 2


@pytest.mark.asyncio
async def test_execute_with_retry_exhaustion_raises():
    """Verify _execute_with_retry re-raises RetryAfter after MAX_RETRIES attempts."""
    mock_fn = AsyncMock(side_effect=[RetryAfter(1.0)] * (MAX_RETRIES + 2))
    with patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
        with pytest.raises(RetryAfter):
            await _execute_with_retry(mock_fn, context_name="test_exhaustion")
        assert mock_sleep.await_count == MAX_RETRIES
        assert mock_fn.call_count == MAX_RETRIES + 1


@pytest.mark.asyncio
async def test_execute_with_retry_propagates_non_retry_exceptions():
    """Verify _execute_with_retry does not catch non-RetryAfter exceptions."""
    mock_fn = AsyncMock(side_effect=BadRequest("Bad Request error"))
    with patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
        with pytest.raises(BadRequest):
            await _execute_with_retry(mock_fn, context_name="test_error")
        mock_sleep.assert_not_called()
        assert mock_fn.call_count == 1


@pytest.mark.asyncio
async def test_deliver_text_empty_or_whitespace():
    bot = AsyncMock()
    assert await deliver_text(bot, chat_id=123, thread_id=456, text="") == []
    assert await deliver_text(bot, chat_id=123, thread_id=None, text="   \n\n  ") == []
    bot.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_deliver_text_basic_dispatch():
    bot = AsyncMock()
    sent_msg = MagicMock(message_id=999)
    bot.send_message.return_value = sent_msg

    text = "Hello **world**! Here is `code`."
    msgs = await deliver_text(bot, chat_id=123, thread_id=456, text=text)

    assert msgs == [sent_msg]
    bot.send_message.assert_called_once()
    kwargs = bot.send_message.call_args.kwargs
    assert kwargs["chat_id"] == 123
    assert kwargs["message_thread_id"] == 456
    assert kwargs["parse_mode"] == ParseMode.HTML
    assert "<b>world</b>" in kwargs["text"]
    assert "<code>code</code>" in kwargs["text"]


@pytest.mark.asyncio
async def test_deliver_text_thread_id_normalization():
    bot = AsyncMock()
    msg = MagicMock(message_id=101)
    bot.send_message.return_value = msg

    await deliver_text(bot, chat_id=1, thread_id=0, text="Hello")
    assert bot.send_message.call_args.kwargs["message_thread_id"] is None

    await deliver_text(bot, chat_id=1, thread_id=-5, text="Hello")
    assert bot.send_message.call_args.kwargs["message_thread_id"] is None

    await deliver_text(bot, chat_id=1, thread_id=77, text="Hello")
    assert bot.send_message.call_args.kwargs["message_thread_id"] == 77


@pytest.mark.asyncio
async def test_deliver_text_repairs_unclosed_tags_across_chunks():
    bot = AsyncMock()
    unclosed_text = "<b>Unclosed bold text at start\n\nSecond paragraph without close"
    await deliver_text(bot, chat_id=123, thread_id=10, text=unclosed_text)

    assert bot.send_message.called
    for call in bot.send_message.call_args_list:
        text_arg = call.kwargs["text"]
        assert text_arg.count("<b>") == text_arg.count("</b>")


@pytest.mark.asyncio
async def test_deliver_text_fallback_on_bad_request():
    bot = AsyncMock()
    fallback_msg = MagicMock(message_id=888)
    bot.send_message.side_effect = [
        BadRequest("Can't parse entities: can't find end tag"),
        fallback_msg,
    ]

    text = "Some **text** with `broken` structure."
    msgs = await deliver_text(bot, chat_id=99, thread_id=1, text=text)

    assert msgs == [fallback_msg]
    assert bot.send_message.call_count == 2
    assert bot.send_message.call_args_list[0].kwargs["parse_mode"] == ParseMode.HTML
    fallback_kwargs = bot.send_message.call_args_list[1].kwargs
    assert fallback_kwargs.get("parse_mode") is None
    assert "Some text with broken structure." in fallback_kwargs["text"]


@pytest.mark.asyncio
@getattr(pytest.mark, "FALLBACK-01")
async def test_deliver_text_fallback_on_thread_not_found_fallback_01():
    """[FALLBACK-01] Outbound deliver_text encountering message thread not found
    delivers payload to root chat with warning banner.
    """
    bot = AsyncMock()
    root_msg = MagicMock(message_id=999)
    bot.send_message.side_effect = [
        BadRequest("message thread not found"),
        root_msg,
    ]

    prefix = (
        "⚠️ [Pesan dialihkan ke obrolan utama karena topik tidak ditemukan di server Telegram]\n\n"
    )
    text = "Here is your requested code refactor"
    msgs = await deliver_text(bot, chat_id=12345, thread_id=99, text=text)

    assert msgs == [root_msg]
    assert bot.send_message.call_count == 2

    call_1 = bot.send_message.call_args_list[0]
    assert call_1.kwargs["chat_id"] == 12345
    assert call_1.kwargs["message_thread_id"] == 99

    call_2 = bot.send_message.call_args_list[1]
    assert call_2.kwargs["chat_id"] == 12345
    assert call_2.kwargs["message_thread_id"] is None
    assert prefix in call_2.kwargs["text"]
    assert "Here is your requested code refactor" in call_2.kwargs["text"]


@pytest.mark.asyncio
@getattr(pytest.mark, "EDGE-FALLBACK-01")
async def test_deliver_text_root_bad_request_plain_fallback_edge_fallback_01():
    """[EDGE-FALLBACK-01] Delivery already in root chat encountering BadRequest
    falls back to plain-text delivery without triggering emergency root fallback.
    """
    bot = AsyncMock()
    fallback_msg = MagicMock(message_id=777)
    bot.send_message.side_effect = [
        BadRequest("Can't parse entities: can't find end tag"),
        fallback_msg,
    ]

    prefix = "⚠️ [Pesan dialihkan ke obrolan utama karena topik tidak ditemukan di server Telegram]"
    text = "Status update with *broken* markdown"
    msgs = await deliver_text(bot, chat_id=12345, thread_id=None, text=text)

    assert msgs == [fallback_msg]
    assert bot.send_message.call_count == 2

    call_1 = bot.send_message.call_args_list[0]
    assert call_1.kwargs["chat_id"] == 12345
    assert call_1.kwargs["message_thread_id"] is None
    assert call_1.kwargs["parse_mode"] == ParseMode.HTML

    call_2 = bot.send_message.call_args_list[1]
    assert call_2.kwargs["chat_id"] == 12345
    assert call_2.kwargs["message_thread_id"] is None
    assert call_2.kwargs.get("parse_mode") is None
    assert prefix not in call_2.kwargs["text"]
    assert "Status update" in call_2.kwargs["text"]


@pytest.mark.asyncio
@getattr(pytest.mark, "ERR-FALLBACK-02")
async def test_deliver_text_fallback_network_error_err_fallback_02():
    """[ERR-FALLBACK-02] Network failure during emergency root fallback
    logs error and returns partial sent messages without raising uncaught exception.
    """
    bot = AsyncMock()
    bot.send_message.side_effect = [
        BadRequest("message thread not found"),
        NetworkError("Connection timed out"),
    ]

    text = "Critical diagnostic report"
    msgs = await deliver_text(bot, chat_id=12345, thread_id=99, text=text)

    assert msgs == []
    assert bot.send_message.call_count >= 2
    assert bot.send_message.call_args_list[0].kwargs["message_thread_id"] == 99
    assert bot.send_message.call_args_list[1].kwargs["message_thread_id"] is None


@pytest.mark.asyncio
@getattr(pytest.mark, "EDGE-FALLBACK-03")
async def test_deliver_text_multi_chunk_prefix_once_edge_fallback_03():
    """[EDGE-FALLBACK-03] Fallback warning prefix is prepended exactly once
    across multi-chunk responses.
    """
    bot = AsyncMock()
    msg1 = MagicMock(message_id=101)
    msg2 = MagicMock(message_id=102)
    bot.send_message.side_effect = [
        BadRequest("message thread not found"),
        msg1,
        msg2,
    ]

    prefix = (
        "⚠️ [Pesan dialihkan ke obrolan utama karena topik tidak ditemukan di server Telegram]\n\n"
    )
    long_text = "Section A: " + ("x" * 2500) + "\n\nSection B: " + ("y" * 2500)
    msgs = await deliver_text(bot, chat_id=12345, thread_id=99, text=long_text)

    assert msgs == [msg1, msg2]
    assert bot.send_message.call_args_list[0].kwargs["message_thread_id"] == 99

    call_root_1 = bot.send_message.call_args_list[1]
    assert call_root_1.kwargs["message_thread_id"] is None
    assert prefix in call_root_1.kwargs["text"]

    call_root_2 = bot.send_message.call_args_list[2]
    assert call_root_2.kwargs["message_thread_id"] is None
    assert prefix not in call_root_2.kwargs["text"]


@pytest.mark.asyncio
async def test_deliver_text_chunks_markdown_over_4000_chars():
    bot = AsyncMock()
    msg = MagicMock(message_id=1)
    bot.send_message.return_value = msg

    long_text = "".join(f"Paragraph {i}: " + ("x" * 100) + "\n\n" for i in range(50))
    assert len(long_text) > 4000

    msgs = await deliver_text(bot, chat_id=1, thread_id=None, text=long_text)
    assert len(msgs) > 1
    for call in bot.send_message.call_args_list:
        assert len(call.kwargs["text"]) <= 4096


@pytest.mark.asyncio
async def test_deliver_text_retry_after_backoff():
    bot = AsyncMock()
    sent_msg = MagicMock(message_id=77)
    bot.send_message.side_effect = [RetryAfter(2.5), sent_msg]

    with patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
        msgs = await deliver_text(bot, chat_id=10, thread_id=20, text="Hello retry")
        assert msgs == [sent_msg]
        mock_sleep.assert_awaited_once_with(2.5)
        assert bot.send_message.call_count == 2


@pytest.mark.asyncio
async def test_deliver_text_retry_exhaustion():
    bot = AsyncMock()
    bot.send_message.side_effect = [
        RetryAfter(1.0),
        RetryAfter(1.0),
        RetryAfter(1.0),
        RetryAfter(1.0),
    ]

    with patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
        msgs = await deliver_text(bot, chat_id=10, thread_id=20, text="Exhaust retry")
        assert msgs == []
        assert mock_sleep.await_count == MAX_RETRIES
        assert bot.send_message.call_count == MAX_RETRIES + 1


@pytest.mark.asyncio
async def test_safe_reply_normal():
    msg = AsyncMock()
    reply_msg = MagicMock(message_id=42)
    msg.reply_text.return_value = reply_msg
    markup = MagicMock()

    res = await safe_reply(msg, text="*bold*", parse_mode=ParseMode.MARKDOWN, reply_markup=markup)
    assert res == reply_msg
    msg.reply_text.assert_called_once_with(
        "*bold*",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=markup,
    )


@pytest.mark.asyncio
async def test_safe_reply_bad_request_fallback_preserves_markup():
    msg = AsyncMock()
    fallback_res = MagicMock(message_id=43)
    msg.reply_text.side_effect = [BadRequest("Can't parse entities"), fallback_res]
    markup = MagicMock()

    res = await safe_reply(
        msg, text="*broken* `code`", parse_mode=ParseMode.MARKDOWN, reply_markup=markup
    )
    assert res == fallback_res
    assert msg.reply_text.call_count == 2

    fallback_call = msg.reply_text.call_args_list[1]
    assert fallback_call.args[0] == "broken code"
    assert fallback_call.kwargs["parse_mode"] is None
    assert fallback_call.kwargs["reply_markup"] == markup


@pytest.mark.asyncio
async def test_safe_reply_retry_after_backoff():
    msg = AsyncMock()
    sent_res = MagicMock(message_id=44)
    msg.reply_text.side_effect = [RetryAfter(1.5), sent_res]

    with patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
        res = await safe_reply(msg, text="Hello reply backoff")
        assert res == sent_res
        mock_sleep.assert_awaited_once_with(1.5)
        assert msg.reply_text.call_count == 2


@pytest.mark.asyncio
async def test_safe_reply_retry_exhaustion():
    msg = AsyncMock()
    msg.reply_text.side_effect = [RetryAfter(1.0)] * 5

    with patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
        res = await safe_reply(msg, text="Exhaust reply")
        assert res is None
        assert mock_sleep.await_count == MAX_RETRIES
        assert msg.reply_text.call_count == MAX_RETRIES + 1


@pytest.mark.asyncio
async def test_safe_reply_empty_or_none():
    assert await safe_reply(None, text="hello") is None
    msg = AsyncMock()
    assert await safe_reply(msg, text="") is None


@pytest.mark.asyncio
async def test_safe_edit_message_text_normal():
    bot = AsyncMock()
    res = await safe_edit_message_text(bot, chat_id=1, message_id=2, text="new text")
    assert res is True
    bot.edit_message_text.assert_called_once_with(
        chat_id=1,
        message_id=2,
        text="new text",
        reply_markup=None,
        parse_mode=ParseMode.MARKDOWN,
    )


@pytest.mark.asyncio
async def test_safe_edit_message_text_suppresses_message_not_modified():
    bot = AsyncMock()
    bot.edit_message_text.side_effect = BadRequest(
        "Message is not modified: specified new message content and reply markup are exactly the same"
    )
    res = await safe_edit_message_text(bot, chat_id=1, message_id=2, text="same text")
    assert res is True


@pytest.mark.asyncio
async def test_safe_edit_message_text_formatting_fallback_preserves_markup():
    bot = AsyncMock()
    bot.edit_message_text.side_effect = [BadRequest("Can't parse entities"), MagicMock()]
    markup = MagicMock()

    res = await safe_edit_message_text(
        bot, chat_id=1, message_id=2, text="*bad* `syntax`", reply_markup=markup
    )
    assert res is True
    assert bot.edit_message_text.call_count == 2

    fallback_call = bot.edit_message_text.call_args_list[1]
    assert fallback_call.kwargs["text"] == "bad syntax"
    assert fallback_call.kwargs["parse_mode"] is None
    assert fallback_call.kwargs["reply_markup"] == markup


@pytest.mark.asyncio
async def test_safe_edit_message_text_retry_after_backoff():
    bot = AsyncMock()
    bot.edit_message_text.side_effect = [RetryAfter(2.0), MagicMock()]

    with patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
        res = await safe_edit_message_text(bot, chat_id=1, message_id=2, text="retried edit")
        assert res is True
        mock_sleep.assert_awaited_once_with(2.0)
        assert bot.edit_message_text.call_count == 2


@pytest.mark.asyncio
async def test_safe_edit_message_text_retry_exhaustion():
    bot = AsyncMock()
    bot.edit_message_text.side_effect = [RetryAfter(1.0)] * 5

    with patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
        res = await safe_edit_message_text(bot, chat_id=1, message_id=2, text="exhaust edit")
        assert res is False
        assert mock_sleep.await_count == MAX_RETRIES
        assert bot.edit_message_text.call_count == MAX_RETRIES + 1


@pytest.mark.asyncio
async def test_safe_edit_message_text_invalid_bot():
    assert await safe_edit_message_text(None, chat_id=1, message_id=2, text="text") is False
    assert await safe_edit_message_text(object(), chat_id=1, message_id=2, text="text") is False


@pytest.mark.asyncio
async def test_set_reaction_direct_bot():
    bot = AsyncMock()
    res = await set_reaction(bot, chat_id=1, message_id=2, emoji="⚡")
    assert res is True
    bot.set_message_reaction.assert_called_once()
    kwargs = bot.set_message_reaction.call_args.kwargs
    assert kwargs["chat_id"] == 1
    assert kwargs["message_id"] == 2
    assert len(kwargs["reaction"]) == 1
    assert isinstance(kwargs["reaction"][0], ReactionTypeEmoji)
    assert kwargs["reaction"][0].emoji == "⚡"


@pytest.mark.asyncio
async def test_set_reaction_clear():
    bot = AsyncMock()
    res = await set_reaction(bot, chat_id=1, message_id=2, emoji=None)
    assert res is True
    bot.set_message_reaction.assert_called_once()
    assert bot.set_message_reaction.call_args.kwargs["reaction"] == []


@pytest.mark.asyncio
async def test_set_reaction_application_wrapper():
    wrapper = MagicMock(spec=["bot"])
    wrapper.bot = MagicMock()
    wrapper.bot.set_message_reaction = AsyncMock()

    res = await set_reaction(wrapper, chat_id=1, message_id=2, emoji="✅")
    assert res is True
    wrapper.bot.set_message_reaction.assert_awaited_once()


@pytest.mark.asyncio
async def test_set_reaction_suppresses_exception():
    bot = AsyncMock()
    bot.set_message_reaction.side_effect = BadRequest("Reactions disabled in chat")
    res = await set_reaction(bot, chat_id=1, message_id=2, emoji="✅")
    assert res is False


@pytest.mark.asyncio
async def test_set_reaction_missing_params():
    bot = AsyncMock()
    assert await set_reaction(None, chat_id=1, message_id=2) is False
    assert await set_reaction(bot, chat_id=1, message_id=None) is False
    assert await set_reaction(bot, chat_id=0, message_id=2) is False


def test_truncate_topic_title_presentation():
    """Verifies truncate_topic_title in src/presentation correctly bounds titles to 128 UTF-16 code units (<= 256 bytes in utf-16-le)."""
    assert truncate_topic_title("Hello World") == "Hello World"
    ascii_128 = "A" * 128
    assert truncate_topic_title(ascii_128) == ascii_128
    assert truncate_topic_title("A" * 200) == "A" * 128

    # 65 astral emojis = 130 UTF-16 code units; truncates to 64 emojis (128 code units = 256 bytes in utf-16-le)
    emojis_65 = "🎉" * 65
    truncated = truncate_topic_title(emojis_65)
    assert truncated == "🎉" * 64
    assert len(truncated.encode("utf-16-le")) == 256

    # Odd boundary: drops partial surrogate cleanly
    odd_str = ("🎉" * 63) + "A" + "🚀"
    odd_truncated = truncate_topic_title(odd_str)
    assert odd_truncated == ("🎉" * 63) + "A"
    assert len(odd_truncated.encode("utf-16-le")) <= 256

    # Optional[str] / falsy handling
    assert truncate_topic_title("") == ""
    assert truncate_topic_title(None) == ""

    # Zero and negative max_utf16_units bounds handling
    assert truncate_topic_title("Hello World", max_utf16_units=0) == ""
    assert truncate_topic_title("Hello World", max_utf16_units=-1) == ""
    assert truncate_topic_title("Hello World", max_utf16_units=-10) == ""


@getattr(pytest.mark, "EDGE-11")
def test_truncate_topic_title_edge_11_astral_emoji_slicing():
    """Scenario [EDGE-11]: Title Composed of Astral Multi-Byte Emojis Safely Truncated at UTF-16 Boundary."""
    emojis_70 = "🎉" * 70
    assert len(emojis_70) == 70
    assert len(emojis_70.encode("utf-16-le")) == 140 * 2

    truncated = truncate_topic_title(emojis_70)
    assert len(truncated) == 64
    assert truncated == "🎉" * 64
    assert len(truncated.encode("utf-16-le")) == 256

    assert truncated.encode("utf-8").decode("utf-8") == truncated
    for char in truncated:
        assert ord(char) == 0x1F389
        assert not (0xD800 <= ord(char) <= 0xDFFF)

    assert truncate_topic_title("      \t   \t   ") == ""


def test_truncate_topic_title_surrogate_resilience():
    """Verifies that lone surrogates and split surrogate code units never crash or corrupt truncation."""
    assert truncate_topic_title("Hello \ud83d World") == "Hello  World"
    assert truncate_topic_title("A\ud83dB") == "AB"
    assert truncate_topic_title("A\ude80B") == "AB"
    assert truncate_topic_title("\ud83d") == ""
    assert truncate_topic_title("\ude80") == ""
    assert truncate_topic_title("A\ud83d\ude80B") == "A🚀B"


@pytest.mark.asyncio
@getattr(pytest.mark, "EDGE-11")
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
@getattr(pytest.mark, "EDGE-12")
async def test_title_handler_edge_12_whitespace_tabs_fallback_force_reply(tmp_db_path, monkeypatch):
    """Scenario [EDGE-12]: Whitespace-Only Title Argument Reverts to ForceReply Interface."""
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

    topic = await db.get_topic(777, 42, db_path=tmp_db_path)
    assert topic is not None
    assert topic["topic_name"] == "Persisted Topic Name"

    context.bot.edit_forum_topic.assert_not_called()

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
    context2.bot.edit_forum_topic.assert_not_called()


@pytest.mark.asyncio
@getattr(pytest.mark, "EDGE-05")
async def test_title_handler_edge_05_general_thread_zero_fallback(tmp_db_path, monkeypatch):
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
async def test_telegram_progress_sink_typing_suppressed_after_milestone_TYP_SUPPR_01() -> None:
    """[TYP-SUPPR-01]: Milestone delivery sets _typing_suppressed and silences subsequent heartbeats."""
    bot = AsyncMock()
    mock_delivery = AsyncMock()
    sink = TelegramProgressSink(
        bot=bot,
        chat_id=10,
        thread_id=20,
        delivery_fn=mock_delivery,
    )
    assert sink._typing_suppressed is False

    # 1. Successful milestone delivery suppresses typing and silences heartbeats
    delivered = await sink.on_milestone("### Milestone 1\nStep finished.")
    assert delivered is True
    assert sink._typing_suppressed is True

    sink._last_typing_time -= 5.0
    await sink.on_heartbeat()
    bot.send_chat_action.assert_not_called()

    # 2. Failed milestone delivery via exception does NOT suppress typing
    failed_sink = TelegramProgressSink(
        bot=bot,
        chat_id=10,
        thread_id=20,
        delivery_fn=mock_delivery,
    )
    mock_delivery.side_effect = RuntimeError("Network error")
    fail_res = await failed_sink.on_milestone("### Milestone 2\nAttempt failed.")
    assert fail_res is False
    assert failed_sink._typing_suppressed is False

    # Heartbeat remains active when typing suppression is False
    failed_sink._last_typing_time -= 5.0
    await failed_sink.on_heartbeat()
    bot.send_chat_action.assert_called_once_with(
        chat_id=10,
        message_thread_id=20,
        action=ChatAction.TYPING,
    )

    # 3. Failed delivery returning empty list does NOT suppress typing
    bot.send_chat_action.reset_mock()
    mock_delivery.side_effect = None
    mock_delivery.return_value = []
    empty_sink = TelegramProgressSink(
        bot=bot,
        chat_id=10,
        thread_id=20,
        delivery_fn=mock_delivery,
    )
    res_empty_list = await empty_sink.on_milestone("### Milestone 3\nNo messages sent.")
    assert res_empty_list is False
    assert empty_sink._typing_suppressed is False

    # 4. Whitespace or empty text does NOT suppress typing
    ws_sink = TelegramProgressSink(
        bot=bot,
        chat_id=10,
        thread_id=20,
        delivery_fn=mock_delivery,
    )
    res_ws = await ws_sink.on_milestone("    \n  ")
    assert res_ws is False
    assert ws_sink._typing_suppressed is False


@pytest.mark.asyncio
async def test_telegram_progress_sink_heartbeat_noop_when_typing_suppressed_EDGE_HEARTBEAT_NOOP() -> None:
    """[EDGE-HEARTBEAT-NOOP]: Heartbeat returns immediately without API calls when typing is suppressed."""
    bot = AsyncMock()
    sink = TelegramProgressSink(bot=bot, chat_id=10, thread_id=20)
    sink._typing_suppressed = True
    sink._last_typing_time -= 5.0

    await sink.on_heartbeat()
    bot.send_chat_action.assert_not_called()
    assert bot.method_calls == []

    # Conversely, when typing is NOT suppressed and time has elapsed, heartbeat dispatches
    active_sink = TelegramProgressSink(bot=bot, chat_id=10, thread_id=20)
    active_sink._last_typing_time -= 5.0
    await active_sink.on_heartbeat()
    bot.send_chat_action.assert_called_once_with(
        chat_id=10,
        message_thread_id=20,
        action=ChatAction.TYPING,
    )


@pytest.mark.asyncio
async def test_telegram_progress_sink_typing_suppressed_after_complete_TYP_SUPPR_02() -> None:
    """[TYP-SUPPR-02]: Successful on_complete delivery sets _typing_suppressed and silences heartbeats."""
    bot = AsyncMock()
    mock_delivery = AsyncMock(return_value=[AsyncMock()])
    sink = TelegramProgressSink(
        bot=bot,
        chat_id=10,
        thread_id=20,
        delivery_fn=mock_delivery,
    )
    assert sink._typing_suppressed is False

    # 1. Successful on_complete with final text suppresses typing and silences heartbeats
    await sink.on_complete("Turn completed successfully.", [])
    assert sink._typing_suppressed is True

    sink._last_typing_time -= 5.0
    await sink.on_heartbeat()
    bot.send_chat_action.assert_not_called()

    # 2. Successful on_complete with artifacts suppresses typing
    bot.send_chat_action.reset_mock()
    sink_artifacts = TelegramProgressSink(
        bot=bot,
        chat_id=10,
        thread_id=20,
        delivery_fn=mock_delivery,
    )
    assert sink_artifacts._typing_suppressed is False
    await sink_artifacts.on_complete("", ["path/to/artifact.png"])
    assert sink_artifacts._typing_suppressed is True

    sink_artifacts._last_typing_time -= 5.0
    await sink_artifacts.on_heartbeat()
    bot.send_chat_action.assert_not_called()

    # 3. Successful on_complete with default completion message suppresses typing
    bot.send_chat_action.reset_mock()
    sink_default = TelegramProgressSink(
        bot=bot,
        chat_id=10,
        thread_id=20,
        delivery_fn=mock_delivery,
    )
    assert sink_default._typing_suppressed is False
    await sink_default.on_complete("", [])
    assert sink_default._typing_suppressed is True

    sink_default._last_typing_time -= 5.0
    await sink_default.on_heartbeat()
    bot.send_chat_action.assert_not_called()

    # 4. Failed outbound delivery via exception does NOT suppress typing
    failed_mock = AsyncMock(side_effect=RuntimeError("Delivery failure"))
    fail_sink = TelegramProgressSink(
        bot=bot,
        chat_id=10,
        thread_id=20,
        delivery_fn=failed_mock,
    )
    await fail_sink.on_complete("Turn complete.", [])
    assert fail_sink._typing_suppressed is False

    # 5. Failed outbound delivery returning empty list does NOT suppress typing
    empty_mock = AsyncMock(return_value=[])
    empty_sink = TelegramProgressSink(
        bot=bot,
        chat_id=10,
        thread_id=20,
        delivery_fn=empty_mock,
    )
    await empty_sink.on_complete("Turn complete.", [])
    assert empty_sink._typing_suppressed is False


@pytest.mark.asyncio
async def test_telegram_progress_sink_typing_suppressed_after_error_EDGE_ERROR_TERMINAL_SUPPRESSION() -> None:
    """[EDGE-ERROR-TERMINAL-SUPPRESSION]: on_error suppresses typing and silences heartbeats during termination."""
    bot = AsyncMock()
    mock_delivery = AsyncMock(return_value=[AsyncMock()])
    sink = TelegramProgressSink(
        bot=bot,
        chat_id=10,
        thread_id=20,
        delivery_fn=mock_delivery,
    )
    assert sink._typing_suppressed is False

    # 1. Successful error notification delivery suppresses typing
    await sink.on_error("Subprocess runner crashed")
    assert sink._typing_suppressed is True

    sink._last_typing_time -= 5.0
    await sink.on_heartbeat()
    bot.send_chat_action.assert_not_called()

    # 2. Even when error notification delivery raises, terminal error suppresses typing
    bot.send_chat_action.reset_mock()
    err_fail_mock = AsyncMock(side_effect=RuntimeError("Network error"))
    fail_sink = TelegramProgressSink(
        bot=bot,
        chat_id=10,
        thread_id=20,
        delivery_fn=err_fail_mock,
    )
    assert fail_sink._typing_suppressed is False
    await fail_sink.on_error("Fatal execution failure")
    assert fail_sink._typing_suppressed is True

    fail_sink._last_typing_time -= 5.0
    await fail_sink.on_heartbeat()
    bot.send_chat_action.assert_not_called()


@pytest.mark.asyncio
async def test_telegram_progress_sink_typing_reactivation_on_status_TYP_RESUME_01() -> None:
    """[TYP-RESUME-01]: on_status resets typing suppression and resumes heartbeats."""
    bot = AsyncMock()
    mock_delivery = AsyncMock(return_value=[AsyncMock()])
    sink = TelegramProgressSink(
        bot=bot,
        chat_id=10,
        thread_id=20,
        delivery_fn=mock_delivery,
    )

    # 1. Milestone delivery suppresses typing
    delivered = await sink.on_milestone("### Milestone 1\nStep finished.")
    assert delivered is True
    assert sink._typing_suppressed is True

    # Silenced heartbeat during milestone display
    sink._last_typing_time -= 5.0
    await sink.on_heartbeat()
    bot.send_chat_action.assert_not_called()

    # 2. Subsequent active execution step invokes on_status(text)
    await sink.on_status("Executing tool: grep ...")

    # 3. _typing_suppressed reset to False
    assert sink._typing_suppressed is False

    # 4. Subsequent heartbeat resumes sending ChatAction.TYPING
    sink._last_typing_time -= 5.0
    await sink.on_heartbeat()
    bot.send_chat_action.assert_called_once_with(
        chat_id=10,
        message_thread_id=20,
        action=ChatAction.TYPING,
    )

    # 5. Subsequent on_status call with debounced or existing status also resets or maintains False
    sink._typing_suppressed = True
    await sink.on_status("Executing next command...")
    assert sink._typing_suppressed is False

    # 6. Empty status text does not reset suppression
    sink._typing_suppressed = True
    await sink.on_status("")
    assert sink._typing_suppressed is True


@pytest.mark.asyncio
async def test_telegram_progress_sink_cancel_and_safe_delete_reset_EDGE_CANCEL_RESET() -> None:
    """[EDGE-CANCEL-RESET]: cancel() and _safe_delete_status() delete status and reset typing suppression."""
    bot = AsyncMock()

    # Case 1: cancel() resets _typing_suppressed to False and deletes status message
    sink = TelegramProgressSink(
        bot=bot,
        chat_id=10,
        thread_id=20,
        status_msg_id=123,
        debounce_interval=0.8,
    )
    sink._typing_suppressed = True
    sink._pending_status_text = "Pending status update"
    task = asyncio.create_task(asyncio.sleep(10.0))
    sink._debounce_task = task

    await sink.cancel()

    assert sink._typing_suppressed is False
    assert sink.status_msg_id is None
    assert sink._debounce_task is None
    assert sink._pending_status_text is None
    assert task.cancelled()
    bot.delete_message.assert_called_once_with(chat_id=10, message_id=123)

    # Case 2: _safe_delete_status() directly resets _typing_suppressed to False
    bot.reset_mock()
    sink2 = TelegramProgressSink(
        bot=bot,
        chat_id=10,
        thread_id=20,
        status_msg_id=456,
    )
    sink2._typing_suppressed = True
    await sink2._safe_delete_status()

    assert sink2._typing_suppressed is False
    assert sink2.status_msg_id is None
    bot.delete_message.assert_called_once_with(chat_id=10, message_id=456)


@pytest.mark.asyncio
@getattr(pytest.mark, "EDGE-MILESTONE-PREEMPTS-DEBOUNCE")
async def test_telegram_progress_sink_milestone_preempts_debounce_EDGE_MILESTONE_PREEMPTS_DEBOUNCE() -> None:
    """[EDGE-MILESTONE-PREEMPTS-DEBOUNCE]: Active pending debounce is cancelled/awaited,
    status deleted before milestone, and no delayed status edits resurrect the bubble."""
    bot = AsyncMock()
    call_events: list[str] = []

    async def mock_delete_message(chat_id: int, message_id: int) -> bool:
        call_events.append(f"delete_message:{message_id}")
        return True

    bot.delete_message.side_effect = mock_delete_message

    async def mock_delivery_fn(b: Any, cid: int, tid: Optional[int], txt: str) -> list[Any]:
        call_events.append(f"deliver_milestone:{txt}")
        return [AsyncMock()]

    sink = TelegramProgressSink(
        bot=bot,
        chat_id=10,
        thread_id=20,
        status_msg_id=789,
        delivery_fn=mock_delivery_fn,
        debounce_interval=0.1,
    )
    sink._last_edit_time = time.time()

    # Trigger a pending debounce edit that sleeps for debounce_interval
    await sink.on_status("Step 1: processing data...")
    assert sink._debounce_task is not None
    assert not sink._debounce_task.done()
    active_debounce = sink._debounce_task

    # on_milestone is invoked while debounce task is actively sleeping
    milestone_text = "### Interim Result\nTask completed successfully."
    res = await sink.on_milestone(milestone_text)

    # 1. on_milestone returned True
    assert res is True
    assert sink._has_delivered_milestone is True

    # 2. Debounce task is cancelled and awaited without unhandled CancelledError
    assert active_debounce.done()
    assert active_debounce.cancelled()
    assert sink._debounce_task is None

    # 3. Status bubble deleted before milestone delivery
    assert sink.status_msg_id is None
    assert call_events == [
        "delete_message:789",
        f"deliver_milestone:{milestone_text}",
    ]

    # 4. Wait beyond debounce interval to ensure no delayed status edits execute or resurrect bubble
    await asyncio.sleep(0.15)
    assert bot.edit_message_text.call_count == 0
    assert bot.send_message.call_count == 0
    assert sink.status_msg_id is None


@pytest.mark.asyncio
@getattr(pytest.mark, "EDGE-MILESTONE-PREEMPTS-DEBOUNCE")
async def test_telegram_progress_sink_milestone_preempts_debounce_during_active_flight_EDGE_MILESTONE_PREEMPTS_DEBOUNCE() -> None:
    """[EDGE-MILESTONE-PREEMPTS-DEBOUNCE]: Race condition test where on_milestone is invoked
    while _edit_status_text is in-flight awaiting Telegram API response."""
    bot = AsyncMock()
    call_events: list[str] = []
    edit_started = asyncio.Event()
    edit_proceed = asyncio.Event()

    async def slow_edit_message_text(*args: Any, **kwargs: Any) -> MagicMock:
        call_events.append(f"edit_start:{kwargs.get('text')}")
        edit_started.set()
        await edit_proceed.wait()
        call_events.append(f"edit_done:{kwargs.get('text')}")
        return MagicMock()

    bot.edit_message_text.side_effect = slow_edit_message_text

    async def mock_delete_message(chat_id: int, message_id: int) -> bool:
        call_events.append(f"delete_message:{message_id}")
        return True

    bot.delete_message.side_effect = mock_delete_message

    async def mock_delivery_fn(b: Any, cid: int, tid: Optional[int], txt: str) -> list[Any]:
        call_events.append(f"deliver_milestone:{txt}")
        return [AsyncMock()]

    sink = TelegramProgressSink(
        bot=bot,
        chat_id=10,
        thread_id=20,
        status_msg_id=789,
        delivery_fn=mock_delivery_fn,
        debounce_interval=0.02,
    )
    sink._last_edit_time = time.time()

    # Trigger a debounce edit that will wake up and start slow_edit_message_text
    await sink.on_status("In-flight task")
    assert sink._debounce_task is not None

    # Wait until slow_edit_message_text is actively waiting
    await edit_started.wait()

    # Now invoke on_milestone while the edit task is actively awaiting
    milestone_task = asyncio.create_task(sink.on_milestone("### In-flight Milestone"))

    # Give an event loop turn to let cancel propagate
    await asyncio.sleep(0.01)
    # Resume the edit event (it will receive CancelledError)
    edit_proceed.set()

    res = await milestone_task
    assert res is True
    assert sink.status_msg_id is None
    assert sink._debounce_task is None

    # Ensure status bubble was deleted and milestone was delivered
    assert "delete_message:789" in call_events
    assert "deliver_milestone:### In-flight Milestone" in call_events

    # Verify no subsequent resurrection after debounce interval
    await asyncio.sleep(0.05)
    assert sink.status_msg_id is None


@pytest.mark.asyncio
async def test_telegram_progress_sink_safe_delete_status_resilient_to_cancellation_and_error() -> None:
    """Verify _safe_delete_status ensures status_msg_id is cleared even when cancelled or failing."""
    bot = AsyncMock()

    # Case 1: delete_message is cancelled
    async def cancelling_delete_message(chat_id: int, message_id: int) -> bool:
        raise asyncio.CancelledError()

    bot.delete_message.side_effect = cancelling_delete_message
    sink = TelegramProgressSink(bot=bot, chat_id=10, status_msg_id=111)

    with pytest.raises(asyncio.CancelledError):
        await sink._safe_delete_status()

    # Even after CancelledError, status_msg_id MUST NOT remain dangling
    assert sink.status_msg_id is None

    # Case 2: delete_message raises TelegramError
    bot.reset_mock()
    bot.delete_message.side_effect = TelegramError("Network down")
    sink2 = TelegramProgressSink(bot=bot, chat_id=10, status_msg_id=222)

    await sink2._safe_delete_status()
    assert sink2.status_msg_id is None


@pytest.mark.asyncio
async def test_telegram_progress_sink_debounce_task_catches_background_exception(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify _do_debounce catches unexpected exceptions without unhandled background task errors."""
    bot = AsyncMock()
    sink = TelegramProgressSink(bot=bot, chat_id=10, status_msg_id=333, debounce_interval=0.01)
    sink._last_edit_time = time.time()

    sink._edit_status_text = AsyncMock(side_effect=RuntimeError("Fatal gateway anomaly"))  # type: ignore[method-assign]

    with caplog.at_level(logging.DEBUG):
        await sink.on_status("Trigger error")
        assert sink._debounce_task is not None
        # Await completion of the background task
        await asyncio.sleep(0.03)

    assert sink._debounce_task is None
    # Debug log recorded
    debug_records = [rec for rec in caplog.records if "Debounce status update failed" in rec.message]
    assert len(debug_records) >= 1


@pytest.mark.asyncio
@getattr(pytest.mark, "EDGE-STATUS-MESSAGE-NOT-MODIFIED")
async def test_telegram_progress_sink_status_message_not_modified_EDGE_STATUS_MESSAGE_NOT_MODIFIED(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """[EDGE-STATUS-MESSAGE-NOT-MODIFIED]: BadRequest('Message is not modified') is suppressed,
    returns True, and emits no error/warning logs."""
    bot = AsyncMock()
    sink = TelegramProgressSink(bot=bot, chat_id=10, status_msg_id=1001)

    # 1. Test direct _edit_status_text with BadRequest("Message is not modified")
    bot.edit_message_text.side_effect = BadRequest("Message is not modified")
    with caplog.at_level(logging.WARNING):
        caplog.clear()
        res = await sink._edit_status_text("Identical text")
        assert res is True
        warning_or_error_logs = [
            rec for rec in caplog.records if rec.levelno >= logging.WARNING
        ]
        assert len(warning_or_error_logs) == 0

    # 2. Test safe_edit_message_text directly with canonical Telegram error message
    bot.edit_message_text.reset_mock()
    bot.edit_message_text.side_effect = BadRequest(
        "Bad Request: message is not modified: specified new message content and reply markup are exactly the same"
    )
    with caplog.at_level(logging.WARNING):
        caplog.clear()
        safe_res = await safe_edit_message_text(
            bot,
            chat_id=10,
            message_id=1001,
            text="Identical text",
            parse_mode=None,
        )
        assert safe_res is True
        warning_or_error_logs = [
            rec for rec in caplog.records if rec.levelno >= logging.WARNING
        ]
        assert len(warning_or_error_logs) == 0

    # 3. Test variations in casing and wording
    for error_str in [
        "MESSAGE IS NOT MODIFIED",
        "Bad Request: Not Modified",
        "Specified new message content and reply markup are exactly the same (not modified)",
    ]:
        bot.edit_message_text.reset_mock()
        bot.edit_message_text.side_effect = BadRequest(error_str)
        with caplog.at_level(logging.WARNING):
            caplog.clear()
            variant_res = await safe_edit_message_text(
                bot,
                chat_id=10,
                message_id=1001,
                text="Identical text",
                parse_mode=None,
            )
            assert variant_res is True
            assert len([r for r in caplog.records if r.levelno >= logging.WARNING]) == 0

    # 4. Test Markdown fallback when plain text edit returns message is not modified
    bot.edit_message_text.reset_mock()
    bot.edit_message_text.side_effect = [
        BadRequest("Can't parse entities: unclosed tag"),
        BadRequest("Bad Request: message is not modified"),
    ]
    with caplog.at_level(logging.WARNING):
        caplog.clear()
        fallback_res = await safe_edit_message_text(
            bot,
            chat_id=10,
            message_id=1001,
            text="*unclosed bold text",
            parse_mode="Markdown",
        )
        assert fallback_res is True
        assert len([r for r in caplog.records if r.levelno >= logging.WARNING]) == 0


@pytest.mark.asyncio
async def test_telegram_progress_sink_empty_milestone_noop_EDGE_EMPTY_MILESTONE_NOOP() -> None:
    """[EDGE-EMPTY-MILESTONE-NOOP]: Empty or whitespace milestone returns False immediately
    without calling delivery_fn, preserving _typing_suppressed state.
    """
    bot = AsyncMock()
    mock_delivery = AsyncMock()
    sink = TelegramProgressSink(
        bot=bot,
        chat_id=10,
        thread_id=20,
        status_msg_id=777,
        delivery_fn=mock_delivery,
    )
    assert sink._typing_suppressed is False

    # 1. Empty string milestone returns False and preserves suppression state
    res_empty = await sink.on_milestone("")
    assert res_empty is False
    mock_delivery.assert_not_called()
    assert sink._typing_suppressed is False
    assert sink.status_msg_id == 777
    bot.delete_message.assert_not_called()

    # 2. Whitespace-only milestone returns False and preserves suppression state
    res_spaces = await sink.on_milestone("   ")
    assert res_spaces is False
    mock_delivery.assert_not_called()
    assert sink._typing_suppressed is False
    assert sink.status_msg_id == 777

    # 3. Multiline whitespace milestone
    res_multiline = await sink.on_milestone("  \t\n  \r\n  ")
    assert res_multiline is False
    mock_delivery.assert_not_called()
    assert sink._typing_suppressed is False

    # 4. Verify typing heartbeat continues normally since typing was not suppressed
    sink._last_typing_time -= 5.0
    await sink.on_heartbeat()
    bot.send_chat_action.assert_called_once_with(
        chat_id=10,
        message_thread_id=20,
        action=ChatAction.TYPING,
    )


@pytest.mark.asyncio
async def test_telegram_progress_sink_default_complete_msg_suppression_EDGE_COMPLETE_DEFAULT_MSG() -> None:
    """[EDGE-COMPLETE-DEFAULT-MSG]: Turns completing with empty text and no artifacts
    deliver default completion banner and suppress typing indicators.
    """
    bot = AsyncMock()
    mock_delivery = AsyncMock()
    sink = TelegramProgressSink(
        bot=bot,
        chat_id=10,
        thread_id=20,
        delivery_fn=mock_delivery,
    )
    assert sink._has_delivered_milestone is False
    assert sink._typing_suppressed is False

    # 1. Empty text and empty artifacts with no prior milestone delivers default banner
    await sink.on_complete("", [])
    bot.send_message.assert_called_once_with(
        chat_id=10,
        message_thread_id=20,
        text="✅ Done! All instructions completed successfully.",
    )
    mock_delivery.assert_not_called()
    assert sink._typing_suppressed is True

    # Subsequent heartbeat must be silenced due to typing suppression
    sink._last_typing_time -= 5.0
    await sink.on_heartbeat()
    bot.send_chat_action.assert_not_called()

    # 2. Whitespace-only text and empty artifacts also delivers default banner and suppresses typing
    bot_ws = AsyncMock()
    sink_ws = TelegramProgressSink(
        bot=bot_ws,
        chat_id=10,
        thread_id=20,
        delivery_fn=mock_delivery,
    )
    assert sink_ws._has_delivered_milestone is False
    assert sink_ws._typing_suppressed is False

    await sink_ws.on_complete("   \n\t  ", [])
    bot_ws.send_message.assert_called_once_with(
        chat_id=10,
        message_thread_id=20,
        text="✅ Done! All instructions completed successfully.",
    )
    assert sink_ws._typing_suppressed is True

    sink_ws._last_typing_time -= 5.0
    await sink_ws.on_heartbeat()
    bot_ws.send_chat_action.assert_not_called()

    # 3. Direct message (root chat with thread_id=None) default banner delivery
    bot_dm = AsyncMock()
    sink_dm = TelegramProgressSink(
        bot=bot_dm,
        chat_id=10,
        thread_id=None,
        delivery_fn=mock_delivery,
    )
    await sink_dm.on_complete("", [])
    bot_dm.send_message.assert_called_once_with(
        chat_id=10,
        message_thread_id=None,
        text="✅ Done! All instructions completed successfully.",
    )
    assert sink_dm._typing_suppressed is True

    # 4. Failed delivery of default completion message does not suppress typing
    bot_fail = AsyncMock()
    bot_fail.send_message.side_effect = RuntimeError("Telegram network drop")
    sink_fail = TelegramProgressSink(
        bot=bot_fail,
        chat_id=10,
        thread_id=20,
        delivery_fn=mock_delivery,
    )
    await sink_fail.on_complete("", [])
    assert sink_fail._typing_suppressed is False

    sink_fail._last_typing_time -= 5.0
    await sink_fail.on_heartbeat()
    bot_fail.send_chat_action.assert_called_once_with(
        chat_id=10,
        message_thread_id=20,
        action=ChatAction.TYPING,
    )


@pytest.mark.asyncio
@getattr(pytest.mark, "FORMAT-DELIVERY-HTML-01")
async def test_content_delivery_formatting_html_FORMAT_DELIVERY_HTML_01() -> None:
    """[FORMAT-DELIVERY-HTML-01]: Milestone and completion content rendered via HTML parser.
    GIVEN formatted agent response text containing markdown headers, code blocks, bold text, and lists,
    WHEN on_milestone(text) or on_complete(text, artifacts) delegates to delivery_fn (deliver_text),
    THEN text chunks MUST be transformed via markdown_to_telegram_html,
    AND effective_bot.send_message MUST be invoked with parse_mode=ParseMode.HTML.
    """
    sample_text = (
        "## Execution Summary\n\n"
        "Here is the **critical finding** for our investigation:\n\n"
        "```python\n"
        "def compute_hash(data: bytes) -> str:\n"
        "    return hashlib.sha256(data).hexdigest()\n"
        "```\n\n"
        "- Item Alpha: verified\n"
        "- Item Beta: completed\n"
    )

    # 1. on_milestone delegation to default delivery_fn (deliver_text)
    bot = AsyncMock()
    msg_milestone = MagicMock(message_id=201)
    bot.send_message.return_value = msg_milestone

    sink = TelegramProgressSink(bot=bot, chat_id=123, thread_id=456)
    milestone_ok = await sink.on_milestone(sample_text)
    assert milestone_ok is True
    bot.send_message.assert_called_once()
    m_call = bot.send_message.call_args.kwargs
    assert m_call["chat_id"] == 123
    assert m_call["message_thread_id"] == 456
    assert m_call["parse_mode"] == ParseMode.HTML
    assert "<b>Execution Summary</b>" in m_call["text"]
    assert "<b>critical finding</b>" in m_call["text"]
    assert "<pre><code>" in m_call["text"]
    assert "def compute_hash" in m_call["text"]
    assert "• Item Alpha: verified" in m_call["text"]
    assert "• Item Beta: completed" in m_call["text"]

    # 2. on_complete delegation to default delivery_fn (deliver_text)
    bot.send_message.reset_mock()
    msg_complete = MagicMock(message_id=202)
    bot.send_message.return_value = msg_complete

    sink_complete = TelegramProgressSink(bot=bot, chat_id=123, thread_id=456)
    await sink_complete.on_complete(sample_text, [])
    bot.send_message.assert_called_once()
    c_call = bot.send_message.call_args.kwargs
    assert c_call["chat_id"] == 123
    assert c_call["message_thread_id"] == 456
    assert c_call["parse_mode"] == ParseMode.HTML
    assert "<b>Execution Summary</b>" in c_call["text"]
    assert "<b>critical finding</b>" in c_call["text"]
    assert "<pre><code>" in c_call["text"]
    assert "• Item Alpha: verified" in c_call["text"]

    # 3. Delegation using effective_bot context wrapper
    effective_bot = AsyncMock()
    effective_bot.send_message.return_value = MagicMock(message_id=203)
    bot_wrapper = MagicMock(spec=["bot"])
    bot_wrapper.bot = effective_bot

    sink_wrapper = TelegramProgressSink(bot=bot_wrapper, chat_id=789, thread_id=None)
    wrapper_ok = await sink_wrapper.on_milestone(sample_text)
    assert wrapper_ok is True
    effective_bot.send_message.assert_called_once()
    w_call = effective_bot.send_message.call_args.kwargs
    assert w_call["chat_id"] == 789
    assert w_call["message_thread_id"] is None
    assert w_call["parse_mode"] == ParseMode.HTML
    assert "<b>Execution Summary</b>" in w_call["text"]

    # 4. on_complete with artifacts and markdown headers, code block without lang, and asterisk lists
    effective_bot.send_message.reset_mock()
    rich_completion = (
        "# Root Title\n\n"
        "```\n"
        "raw code without language\n"
        "```\n\n"
        "* Bullet point one\n"
        "* Bullet point two\n"
    )
    await sink_wrapper.on_complete(rich_completion, [])
    effective_bot.send_message.assert_called_once()
    rc_call = effective_bot.send_message.call_args.kwargs
    assert rc_call["parse_mode"] == ParseMode.HTML
    assert "<b>Root Title</b>" in rc_call["text"]
    assert "<pre><code>raw code without language\n</code></pre>" in rc_call["text"]
    assert "• Bullet point one" in rc_call["text"]
    assert "• Bullet point two" in rc_call["text"]


@pytest.mark.asyncio
@getattr(pytest.mark, "EDGE-DELIVERY-EMPTY-PAYLOAD")
async def test_deliver_text_empty_whitespace_payload_EDGE_DELIVERY_EMPTY_PAYLOAD() -> None:
    """[EDGE-DELIVERY-EMPTY-PAYLOAD]: Empty or whitespace-only delivery request returns empty list
    without Telegram API dispatch.
    GIVEN a delivery call to deliver_text with empty string "" or whitespace-only "   ",
    WHEN deliver_text(bot, chat_id, thread_id, text) executes,
    THEN deliver_text MUST return an empty list [] immediately,
    AND zero Telegram send_message requests MUST be dispatched.
    """
    bot = AsyncMock()

    # 1. Empty string returns [] immediately without dispatch
    assert await deliver_text(bot, chat_id=123, thread_id=456, text="") == []
    bot.send_message.assert_not_called()

    # 2. Spaces-only string returns [] immediately without dispatch
    assert await deliver_text(bot, chat_id=123, thread_id=456, text="   ") == []
    bot.send_message.assert_not_called()

    # 3. Newlines, tabs, carriage returns, mixed whitespace
    for ws in ["\n", "\t", "\r\n", "  \n  \t  \r\n  "]:
        assert await deliver_text(bot, chat_id=123, thread_id=None, text=ws) == []
    bot.send_message.assert_not_called()

    # 4. Zero thread_id or negative thread_id with whitespace payload
    assert await deliver_text(bot, chat_id=123, thread_id=0, text="    ") == []
    assert await deliver_text(bot, chat_id=123, thread_id=-1, text=" \t ") == []
    bot.send_message.assert_not_called()

    # 5. Effective bot wrapper with empty payload returns [] without dispatch
    effective_bot = AsyncMock()
    bot_wrapper = MagicMock(spec=["bot"])
    bot_wrapper.bot = effective_bot
    assert await deliver_text(bot_wrapper, chat_id=55, thread_id=77, text="   ") == []
    effective_bot.send_message.assert_not_called()

    # Total check: effective_bot send_message never invoked
    assert bot.send_message.call_count == 0
    assert effective_bot.send_message.call_count == 0


@pytest.mark.asyncio
async def test_telegram_progress_sink_status_network_resilience_ERR_STATUS_NETWORK(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """[ERR-STATUS-NETWORK]: Resilient error handling when status edit encounters upstream network error.
    GIVEN a TelegramProgressSink instance with an active status message,
    AND safe_edit_message_text encounters a telegram.error.NetworkError or TimedOut during a status edit,
    WHEN _edit_status_text(text) executes,
    THEN the network exception MUST be safely caught and logged,
    AND _edit_status_text MUST NOT raise an uncaught exception,
    AND subsequent status updates MUST continue to be accepted.
    """
    bot = AsyncMock()
    sink = TelegramProgressSink(bot=bot, chat_id=123, status_msg_id=1001)

    # 1. NetworkError during status edit
    bot.edit_message_text.side_effect = NetworkError("Connection reset by peer")
    with caplog.at_level(logging.WARNING):
        caplog.clear()
        res = await sink._edit_status_text("Processing step 1...")
        assert res is False
        assert sink.status_msg_id == 1001
        warning_logs = [rec for rec in caplog.records if rec.levelno >= logging.WARNING]
        assert len(warning_logs) >= 1
        assert any(
            "network" in rec.message.lower() or "connection" in rec.message.lower()
            for rec in warning_logs
        )

    # 2. TimedOut during status edit
    bot.edit_message_text.reset_mock()
    bot.edit_message_text.side_effect = TimedOut("Request timed out")
    with caplog.at_level(logging.WARNING):
        caplog.clear()
        res = await sink._edit_status_text("Processing step 2...")
        assert res is False
        assert sink.status_msg_id == 1001
        warning_logs = [rec for rec in caplog.records if rec.levelno >= logging.WARNING]
        assert len(warning_logs) >= 1
        assert any(
            "timeout" in rec.message.lower()
            or "timed out" in rec.message.lower()
            or "network" in rec.message.lower()
            for rec in warning_logs
        )

    # 3. Direct safe_edit_message_text with NetworkError & TimedOut
    bot.edit_message_text.reset_mock()
    bot.edit_message_text.side_effect = NetworkError("Network unreachable")
    with caplog.at_level(logging.WARNING):
        caplog.clear()
        safe_res = await safe_edit_message_text(
            bot, chat_id=123, message_id=1001, text="Direct edit"
        )
        assert safe_res is False
        warning_logs = [rec for rec in caplog.records if rec.levelno >= logging.WARNING]
        assert len(warning_logs) >= 1

    bot.edit_message_text.reset_mock()
    bot.edit_message_text.side_effect = TimedOut("Timed out waiting for response")
    with caplog.at_level(logging.WARNING):
        caplog.clear()
        safe_res = await safe_edit_message_text(
            bot, chat_id=123, message_id=1001, text="Direct edit 2"
        )
        assert safe_res is False
        warning_logs = [rec for rec in caplog.records if rec.levelno >= logging.WARNING]
        assert len(warning_logs) >= 1

    # 4. Subsequent status updates continue to be accepted
    bot.edit_message_text.reset_mock()
    bot.edit_message_text.side_effect = None
    bot.edit_message_text.return_value = MagicMock(message_id=1001)

    # Explicit _edit_status_text accepts update
    recovered = await sink._edit_status_text("Processing step 3 - recovered")
    assert recovered is True
    bot.edit_message_text.assert_called_once()

    # on_status with debounce elapsed accepts update
    bot.edit_message_text.reset_mock()
    sink._last_edit_time = 0.0  # Force debounce window to have elapsed
    await sink.on_status("Processing step 4 - on_status")
    bot.edit_message_text.assert_called_once()


@pytest.mark.asyncio
async def test_telegram_progress_sink_status_bad_request_resilience_ERR_STATUS_BAD_REQUEST(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """[ERR-STATUS-BAD_REQUEST]: Status edit handles Telegram BadRequest without raising.
    GIVEN a TelegramProgressSink instance with status_msg_id = 456,
    AND Telegram returns BadRequest("Message to edit not found") or BadRequest("Chat not found"),
    WHEN _edit_status_text(text) executes,
    THEN safe_edit_message_text MUST return False,
    AND the error MUST be logged cleanly without crashing the progress sink or aborting turn execution.
    """
    bot = AsyncMock()
    sink = TelegramProgressSink(bot=bot, chat_id=123, status_msg_id=456)

    # 1. BadRequest("Message to edit not found") via _edit_status_text
    bot.edit_message_text.side_effect = BadRequest("Message to edit not found")
    with caplog.at_level(logging.WARNING):
        caplog.clear()
        res = await sink._edit_status_text("Updated status text")
        assert res is False
        warning_logs = [rec for rec in caplog.records if rec.levelno >= logging.WARNING]
        assert len(warning_logs) >= 1
        assert any(
            "not found" in rec.message.lower() or "badrequest" in rec.message.lower()
            for rec in warning_logs
        )

    # 2. BadRequest("Chat not found") via _edit_status_text
    bot.edit_message_text.reset_mock()
    bot.edit_message_text.side_effect = BadRequest("Chat not found")
    with caplog.at_level(logging.WARNING):
        caplog.clear()
        res = await sink._edit_status_text("Updated status text")
        assert res is False
        warning_logs = [rec for rec in caplog.records if rec.levelno >= logging.WARNING]
        assert len(warning_logs) >= 1
        assert any(
            "chat" in rec.message.lower() or "not found" in rec.message.lower()
            for rec in warning_logs
        )

    # 3. Direct safe_edit_message_text with parse_mode=ParseMode.HTML must NOT fallback to plain text on missing message/chat
    bot.edit_message_text.reset_mock()
    bot.edit_message_text.side_effect = BadRequest("Bad Request: message to edit not found")
    with caplog.at_level(logging.WARNING):
        caplog.clear()
        res = await safe_edit_message_text(
            bot,
            chat_id=123,
            message_id=456,
            text="<b>Formatted text</b>",
            parse_mode=ParseMode.HTML,
        )
        assert res is False
        # Must only call edit_message_text once (no useless plain-text fallback retry for non-existent message)
        assert bot.edit_message_text.call_count == 1
        warning_logs = [rec for rec in caplog.records if rec.levelno >= logging.WARNING]
        assert len(warning_logs) >= 1

    bot.edit_message_text.reset_mock()
    bot.edit_message_text.side_effect = BadRequest("Bad Request: chat not found")
    with caplog.at_level(logging.WARNING):
        caplog.clear()
        res = await safe_edit_message_text(
            bot,
            chat_id=123,
            message_id=456,
            text="<b>Formatted text</b>",
            parse_mode=ParseMode.HTML,
        )
        assert res is False
        # Must only call edit_message_text once (no useless plain-text fallback retry for non-existent chat)
        assert bot.edit_message_text.call_count == 1
        warning_logs = [rec for rec in caplog.records if rec.levelno >= logging.WARNING]
        assert len(warning_logs) >= 1


@pytest.mark.asyncio
@getattr(pytest.mark, "ERR-DELIVERY-FAIL")
async def test_telegram_progress_sink_delivery_failure_preserves_typing_ERR_DELIVERY_FAIL() -> None:
    """[ERR-DELIVERY-FAIL]: Outbound delivery failure in on_milestone preserves active typing state
    without setting _typing_suppressed=True, keeping on_heartbeat() active.
    """
    bot = AsyncMock()
    mock_delivery = AsyncMock(side_effect=RuntimeError("Delivery connection reset"))
    sink = TelegramProgressSink(
        bot=bot,
        chat_id=100,
        thread_id=200,
        delivery_fn=mock_delivery,
    )
    assert sink._typing_suppressed is False

    # 1. Delivery failure via unhandled exception returns False and does NOT suppress typing
    res = await sink.on_milestone("### Milestone Step 1")
    assert res is False
    assert sink._typing_suppressed is False

    # on_heartbeat() must remain active to signal background recovery
    sink._last_typing_time = 0.0
    await sink.on_heartbeat()
    bot.send_chat_action.assert_called_once_with(
        chat_id=100,
        message_thread_id=200,
        action=ChatAction.TYPING,
    )

    # 2. Delivery returning failure indication (empty list) also preserves active typing
    bot.send_chat_action.reset_mock()
    mock_delivery.side_effect = None
    mock_delivery.return_value = []
    res_empty = await sink.on_milestone("### Milestone Step 2")
    assert res_empty is False
    assert sink._typing_suppressed is False

    sink._last_typing_time = 0.0
    await sink.on_heartbeat()
    bot.send_chat_action.assert_called_once_with(
        chat_id=100,
        message_thread_id=200,
        action=ChatAction.TYPING,
    )

    # 3. Delivery returning False indication also preserves active typing
    bot.send_chat_action.reset_mock()
    mock_delivery.return_value = False
    res_false = await sink.on_milestone("### Milestone Step 3")
    assert res_false is False
    assert sink._typing_suppressed is False

    sink._last_typing_time = 0.0
    await sink.on_heartbeat()
    bot.send_chat_action.assert_called_once_with(
        chat_id=100,
        message_thread_id=200,
        action=ChatAction.TYPING,
    )


@pytest.mark.asyncio
@getattr(pytest.mark, "EDGE-CONCURRENT-HEARTBEAT-RACE")
async def test_telegram_progress_sink_concurrent_heartbeat_race_during_milestone_delivery_EDGE_CONCURRENT_HEARTBEAT_RACE() -> None:
    """[EDGE-CONCURRENT-HEARTBEAT-RACE]: Concurrent heartbeat during in-flight milestone delivery
    executes cleanly, and once delivery finishes, _typing_suppressed is True and subsequent heartbeats muted.
    """
    bot = AsyncMock()
    delivery_started = asyncio.Event()
    release_delivery = asyncio.Event()

    async def in_flight_delivery(
        _bot: Any, _chat_id: int, _thread_id: Optional[int], _text: str
    ) -> list[Any]:
        delivery_started.set()
        await release_delivery.wait()
        msg = MagicMock()
        return [msg]

    sink = TelegramProgressSink(
        bot=bot,
        chat_id=100,
        thread_id=200,
        delivery_fn=in_flight_delivery,
    )
    assert sink._typing_suppressed is False

    # Start milestone delivery in background task (awaiting network I/O)
    milestone_task = asyncio.create_task(sink.on_milestone("### Concurrent Milestone"))
    await delivery_started.wait()

    # While delivery is in flight, typing is not yet suppressed
    assert sink._typing_suppressed is False

    # Concurrent invocation of on_heartbeat() during in-flight delivery executes cleanly
    sink._last_typing_time = 0.0
    await sink.on_heartbeat()
    bot.send_chat_action.assert_called_once_with(
        chat_id=100,
        message_thread_id=200,
        action=ChatAction.TYPING,
    )

    # Release milestone delivery and await completion
    release_delivery.set()
    milestone_result = await milestone_task
    assert milestone_result is True

    # Once milestone delivery completes, _typing_suppressed must be True
    assert sink._typing_suppressed is True

    # Subsequent heartbeats must be muted
    bot.send_chat_action.reset_mock()
    sink._last_typing_time = 0.0
    await sink.on_heartbeat()
    bot.send_chat_action.assert_not_called()

    # Heartbeat error during concurrent execution is safely handled without unhandled exception
    bot.send_chat_action.reset_mock()
    bot.send_chat_action.side_effect = NetworkError("Heartbeat socket dropped")
    delivery_started_2 = asyncio.Event()
    release_delivery_2 = asyncio.Event()

    async def in_flight_delivery_2(
        _bot: Any, _chat_id: int, _thread_id: Optional[int], _text: str
    ) -> list[Any]:
        delivery_started_2.set()
        await release_delivery_2.wait()
        return [MagicMock()]

    sink2 = TelegramProgressSink(
        bot=bot,
        chat_id=100,
        thread_id=200,
        delivery_fn=in_flight_delivery_2,
    )
    sink2._last_typing_time = 0.0

    m_task = asyncio.create_task(sink2.on_milestone("### Concurrent Milestone 2"))
    await delivery_started_2.wait()

    # on_heartbeat should catch NetworkError and not raise
    await sink2.on_heartbeat()

    release_delivery_2.set()
    assert await m_task is True
    assert sink2._typing_suppressed is True


@pytest.mark.asyncio
@getattr(pytest.mark, "EDGE-CHUNK-SUBDIVISION")
async def test_deliver_text_subdivides_chunks_under_4000_chars_EDGE_CHUNK_SUBDIVISION() -> None:
    """[EDGE-CHUNK-SUBDIVISION]: GIVEN formatted agent response text exceeding 4000 characters,
    WHEN deliver_text processes the message,
    THEN the content MUST be subdivided into chunks of at most 4000 characters,
    AND HTML tags across subdivision boundaries MUST be repaired cleanly without syntax leaks.
    """
    bot = AsyncMock()
    paragraphs = [
        f"### Section {i}\n**Overview {i}**: "
        + ("Detailed explanation of step outcome. " * 5)
        + "\n* Bullet point alpha\n* Bullet point beta"
        for i in range(25)
    ]
    long_formatted_text = "\n\n".join(paragraphs)
    assert len(long_formatted_text) > 4000

    sent_msgs = await deliver_text(bot, chat_id=12345, thread_id=678, text=long_formatted_text)

    assert len(sent_msgs) > 1
    assert bot.send_message.call_count == len(sent_msgs)

    for idx, call in enumerate(bot.send_message.call_args_list):
        text_payload = call.kwargs["text"]
        assert len(text_payload) <= 4000, f"Chunk {idx} exceeds 4000 characters: {len(text_payload)}"
        assert call.kwargs["parse_mode"] == ParseMode.HTML

        # Check for clean HTML syntax: no unescaped or broken tags
        assert not re.search(r"<[^>]*$", text_payload), f"Chunk {idx} has unclosed tag opening"
        assert not re.search(r"^[^<]*>", text_payload), f"Chunk {idx} has dangling tag closing"

        # Check that all formatting tags in the chunk are strictly balanced
        for tag in ("b", "i", "code", "pre", "blockquote"):
            open_count = len(re.findall(rf"<{tag}(?:[\s>])", text_payload))
            close_count = len(re.findall(rf"</{tag}>", text_payload))
            assert open_count == close_count, (
                f"Chunk {idx} has unbalanced <{tag}>: {open_count} open vs {close_count} close"
            )


@pytest.mark.asyncio
@getattr(pytest.mark, "EDGE-UNCLOSED-TAGS-CHUNK-BOUNDARY")
async def test_deliver_text_unclosed_tags_chunk_boundary_EDGE_UNCLOSED_TAGS_CHUNK_BOUNDARY() -> None:
    """[EDGE-UNCLOSED-TAGS-CHUNK-BOUNDARY]: GIVEN a long markdown response with an open code block
    or nested formatting that spans across a 4000-character chunk boundary,
    WHEN deliver_text splits and transforms the text via markdown_to_telegram_html,
    THEN any unclosed HTML formatting tags in earlier chunks MUST be closed before transmission,
    AND matching opening tags MUST be prepended to the subsequent chunk so that every Telegram message
    has valid balanced tags.
    """
    # Case 1: Markdown response with an open code block spanning across 4000-character boundary
    bot1 = AsyncMock()
    code_lines = [f"    item_{i} = calculate_value({i}, factor=1.25)" for i in range(120)]
    open_code_markdown = "```python\n" + "\n".join(code_lines)
    assert len(open_code_markdown) > 4000

    msgs1 = await deliver_text(bot1, chat_id=101, thread_id=202, text=open_code_markdown)
    assert len(msgs1) >= 2
    assert bot1.send_message.call_count == len(msgs1)

    for idx, call in enumerate(bot1.send_message.call_args_list):
        chunk_text = call.kwargs["text"]
        assert len(chunk_text) <= 4000, f"Chunk {idx} exceeds 4000 chars: {len(chunk_text)}"
        assert call.kwargs["parse_mode"] == ParseMode.HTML
        assert chunk_text.count("<pre>") == chunk_text.count("</pre>")
        assert chunk_text.count("<code>") == chunk_text.count("</code>")
        assert chunk_text.count("<pre>") >= 1

    chunk0 = bot1.send_message.call_args_list[0].kwargs["text"]
    assert chunk0.endswith("</code></pre>")
    chunk1 = bot1.send_message.call_args_list[1].kwargs["text"]
    assert chunk1.startswith("<pre><code>")

    # Case 2: Nested formatting spanning across 4000-character boundary
    bot2 = AsyncMock()
    nested_markdown = "**" + ("important critical advisory notice " * 150) + "**"
    assert len(nested_markdown) > 4000

    msgs2 = await deliver_text(bot2, chat_id=303, thread_id=404, text=nested_markdown)
    assert len(msgs2) >= 2

    for idx, call in enumerate(bot2.send_message.call_args_list):
        chunk_text = call.kwargs["text"]
        assert len(chunk_text) <= 4000
        assert call.kwargs["parse_mode"] == ParseMode.HTML
        assert chunk_text.count("<b>") == chunk_text.count("</b>")
        assert chunk_text.count("<b>") >= 1

    chunk0_nested = bot2.send_message.call_args_list[0].kwargs["text"]
    assert chunk0_nested.endswith("</b>")
    chunk1_nested = bot2.send_message.call_args_list[1].kwargs["text"]
    assert chunk1_nested.startswith("<b>")

    # Case 3: HTML formatting tags (<b>, <i>) spanning across 4000-character boundary
    bot3 = AsyncMock()
    html_input = "<b><i>" + ("deeply nested telemetry entry " * 150) + "</i></b>"
    assert len(html_input) > 4000

    msgs3 = await deliver_text(bot3, chat_id=505, thread_id=606, text=html_input)
    assert len(msgs3) >= 2

    for idx, call in enumerate(bot3.send_message.call_args_list):
        chunk_text = call.kwargs["text"]
        assert len(chunk_text) <= 4000
        assert call.kwargs["parse_mode"] == ParseMode.HTML
        assert chunk_text.count("<b>") == chunk_text.count("</b>")
        assert chunk_text.count("<i>") == chunk_text.count("</i>")
        assert chunk_text.count("<b>") >= 1
        assert chunk_text.count("<i>") >= 1

    chunk0_html = bot3.send_message.call_args_list[0].kwargs["text"]
    assert chunk0_html.endswith("</i></b>")
    chunk1_html = bot3.send_message.call_args_list[1].kwargs["text"]
    assert chunk1_html.startswith("<b><i>")


@pytest.mark.asyncio
async def test_telegram_progress_sink_initial_status_creation_failure_resilience_ERR_STATUS_INIT_FAILURE(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """[ERR-STATUS-INIT-FAILURE]: Network failure during initial status creation degrades gracefully.
    GIVEN a TelegramProgressSink instance with status_msg_id = None,
    AND effective_bot.send_message raises a NetworkError or TelegramError on initial status dispatch,
    WHEN on_status(text) executes,
    THEN the exception MUST be caught and logged cleanly,
    AND sink.status_msg_id MUST remain None,
    AND subsequent status updates MUST continue to attempt message creation without unhandled crashes.
    """
    bot = AsyncMock()
    sink = TelegramProgressSink(bot=bot, chat_id=123, thread_id=456)
    assert sink.status_msg_id is None

    # 1. NetworkError raised on initial status dispatch
    bot.send_message.side_effect = NetworkError("Connection refused by Telegram server")
    with caplog.at_level(logging.WARNING):
        caplog.clear()
        await sink.on_status("Initial status dispatch 1")
        assert sink.status_msg_id is None
        warning_logs = [rec for rec in caplog.records if rec.levelno >= logging.WARNING]
        assert len(warning_logs) >= 1
        assert any(
            "network" in rec.message.lower() or "initial status" in rec.message.lower()
            for rec in warning_logs
        )

    # 2. TelegramError raised on initial status dispatch
    bot_tg = AsyncMock()
    sink_tg = TelegramProgressSink(bot=bot_tg, chat_id=123, thread_id=456)
    bot_tg.send_message.side_effect = TelegramError("Internal Telegram server error")
    with caplog.at_level(logging.WARNING):
        caplog.clear()
        await sink_tg.on_status("Initial status dispatch 2")
        assert sink_tg.status_msg_id is None
        warning_logs_tg = [rec for rec in caplog.records if rec.levelno >= logging.WARNING]
        assert len(warning_logs_tg) >= 1
        assert any(
            "telegram" in rec.message.lower() or "initial status" in rec.message.lower()
            for rec in warning_logs_tg
        )

    # 3. Subsequent status updates continue attempting message creation gracefully
    bot.send_message.reset_mock()
    bot.send_message.side_effect = None
    bot.send_message.return_value = MagicMock(message_id=888)

    await sink.on_status("Subsequent status update after recovery")
    bot.send_message.assert_called_once_with(
        chat_id=123,
        message_thread_id=456,
        text="Subsequent status update after recovery",
        parse_mode=None,
    )
    assert sink.status_msg_id == 888


@pytest.mark.asyncio
@getattr(pytest.mark, "ERR-HEARTBEAT-EXCEPTION")
async def test_telegram_progress_sink_heartbeat_network_exception_resilience_ERR_HEARTBEAT_EXCEPTION(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """[ERR-HEARTBEAT-EXCEPTION]: NetworkError or TimedOut during on_heartbeat()
    is caught and logged at debug level without propagating or aborting background worker loop.
    """
    bot = AsyncMock()
    sink = TelegramProgressSink(bot=bot, chat_id=123, thread_id=456)
    assert sink._typing_suppressed is False

    # 1. NetworkError during heartbeat is caught and logged at debug level
    bot.send_chat_action.side_effect = NetworkError("Connection reset by peer")
    sink._last_typing_time = 0.0

    with caplog.at_level(logging.DEBUG):
        caplog.clear()
        # Must not raise to caller
        await sink.on_heartbeat()

    debug_logs = [rec for rec in caplog.records if rec.levelno == logging.DEBUG]
    warning_or_error_logs = [rec for rec in caplog.records if rec.levelno >= logging.WARNING]
    assert len(warning_or_error_logs) == 0
    assert any("Heartbeat typing action network error:" in rec.message for rec in debug_logs)

    # 2. TimedOut during heartbeat is caught and logged at debug level
    bot.send_chat_action.side_effect = TimedOut("Telegram API request timed out")
    sink._last_typing_time = 0.0

    with caplog.at_level(logging.DEBUG):
        caplog.clear()
        # Must not raise to caller
        await sink.on_heartbeat()

    debug_logs_timeout = [rec for rec in caplog.records if rec.levelno == logging.DEBUG]
    warning_or_error_logs_timeout = [rec for rec in caplog.records if rec.levelno >= logging.WARNING]
    assert len(warning_or_error_logs_timeout) == 0
    assert any("Heartbeat typing action network error:" in rec.message for rec in debug_logs_timeout)

    # 3. Background worker task does not abort when on_heartbeat encounters network exceptions
    bot.send_chat_action.side_effect = [
        NetworkError("Temporary DNS glitch"),
        TimedOut("Gateway timeout"),
        None,  # Recovery
    ]

    heartbeat_count = 0
    stop_event = asyncio.Event()

    async def _mock_heartbeat_worker() -> None:
        nonlocal heartbeat_count
        while not stop_event.is_set():
            sink._last_typing_time = 0.0
            await sink.on_heartbeat()
            heartbeat_count += 1
            if heartbeat_count >= 3:
                stop_event.set()
                break
            await asyncio.sleep(0.005)

    worker_task = asyncio.create_task(_mock_heartbeat_worker())
    await asyncio.wait_for(worker_task, timeout=1.0)
    assert heartbeat_count == 3
    assert worker_task.done()
    assert worker_task.exception() is None


@pytest.mark.asyncio
@getattr(pytest.mark, "ERR-HTML-BAD-REQUEST-FALLBACK")
async def test_deliver_text_bad_request_html_fallback_ERR_HTML_BAD_REQUEST_FALLBACK() -> None:
    """[ERR-HTML-BAD-REQUEST-FALLBACK]: GIVEN an outbound milestone or completion message where rendered HTML
    triggers BadRequest("Can't parse entities"),
    WHEN deliver_text encounters the BadRequest,
    THEN deliver_text MUST fall back to stripped plain text with parse_mode=None,
    AND the message content MUST be delivered successfully to the user without data loss.
    """
    # 1. Direct deliver_text with content containing characters that could cause parse errors or entity escaping
    bot = AsyncMock()
    fallback_msg = MagicMock(message_id=555)
    bot.send_message.side_effect = [
        BadRequest("Can't parse entities: can't find end tag"),
        fallback_msg,
    ]

    outbound_content = (
        "### Turn Progress\n"
        "Execution step 1 finished with status: `x < 10 & y > 20`.\n"
        "**Result**: Success & verified."
    )
    sent_msgs = await deliver_text(bot, chat_id=123, thread_id=456, text=outbound_content)

    assert sent_msgs == [fallback_msg]
    assert bot.send_message.call_count == 2

    # Primary call attempted HTML
    primary_call = bot.send_message.call_args_list[0]
    assert primary_call.kwargs["parse_mode"] == ParseMode.HTML

    # Fallback call explicitly uses parse_mode=None
    fallback_call = bot.send_message.call_args_list[1]
    assert "parse_mode" in fallback_call.kwargs
    assert fallback_call.kwargs["parse_mode"] is None
    # Verify no data loss: plain text preserves content without lingering HTML tags or escaped entities
    fallback_text = fallback_call.kwargs["text"]
    assert "x < 10 & y > 20" in fallback_text
    assert "&lt;" not in fallback_text
    assert "&amp;" not in fallback_text
    assert "&gt;" not in fallback_text
    assert "<pre>" not in fallback_text
    assert "<b>" not in fallback_text
    assert "Execution step 1 finished" in fallback_text
    assert "Success & verified" in fallback_text

    # 2. TelegramProgressSink on_milestone integration
    bot_milestone = AsyncMock()
    milestone_msg = MagicMock(message_id=556)
    bot_milestone.send_message.side_effect = [
        BadRequest("Can't parse entities: unsupported start tag"),
        milestone_msg,
    ]
    sink = TelegramProgressSink(bot=bot_milestone, chat_id=123, thread_id=456)
    milestone_content = "Milestone: `count < 50` threshold passed & verified."
    res = await sink.on_milestone(milestone_content)
    assert res is True
    assert bot_milestone.send_message.call_count == 2
    ms_fb = bot_milestone.send_message.call_args_list[1]
    assert "parse_mode" in ms_fb.kwargs
    assert ms_fb.kwargs["parse_mode"] is None
    assert "count < 50" in ms_fb.kwargs["text"]
    assert "&lt;" not in ms_fb.kwargs["text"]

    # 3. TelegramProgressSink on_complete integration
    bot_complete = AsyncMock()
    complete_msg = MagicMock(message_id=557)
    bot_complete.send_message.side_effect = [
        BadRequest("Can't parse entities: byte offset 12"),
        complete_msg,
    ]
    sink_complete = TelegramProgressSink(bot=bot_complete, chat_id=123, thread_id=456)
    complete_content = "Completion: **All done!** Values `a & b < c` updated successfully."
    await sink_complete.on_complete(complete_content, artifacts=[])
    assert bot_complete.send_message.call_count == 2
    cp_fb = bot_complete.send_message.call_args_list[1]
    assert "parse_mode" in cp_fb.kwargs
    assert cp_fb.kwargs["parse_mode"] is None
    assert "a & b < c" in cp_fb.kwargs["text"]
    assert "&amp;" not in cp_fb.kwargs["text"]


@pytest.mark.asyncio
@getattr(pytest.mark, "ERR-DELIVERY-RETRY-AFTER")
async def test_deliver_text_flood_control_retry_after_ERR_DELIVERY_RETRY_AFTER() -> None:
    """[ERR-DELIVERY-RETRY-AFTER]: GIVEN an outbound milestone or completion message,
    AND Telegram returns a RetryAfter(retry_after=2.0) exception,
    WHEN deliver_text executes,
    THEN _execute_with_retry MUST wait for the specified backoff delay,
    AND the message MUST be re-attempted and delivered upon backoff completion.
    """
    # 1. Direct deliver_text with RetryAfter(retry_after=2.0)
    bot = AsyncMock()
    sent_msg = MagicMock(message_id=777)
    bot.send_message.side_effect = [
        RetryAfter(retry_after=2.0),
        sent_msg,
    ]

    with patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
        msgs = await deliver_text(bot, chat_id=123, thread_id=456, text="Outbound progress update")
        assert msgs == [sent_msg]
        mock_sleep.assert_awaited_once_with(2.0)
        assert bot.send_message.call_count == 2

    # 2. TelegramProgressSink on_milestone with RetryAfter(retry_after=2.0)
    bot_milestone = AsyncMock()
    ms_sent_msg = MagicMock(message_id=778)
    bot_milestone.send_message.side_effect = [
        RetryAfter(retry_after=2.0),
        ms_sent_msg,
    ]
    sink_ms = TelegramProgressSink(bot=bot_milestone, chat_id=123, thread_id=456)
    with patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep_ms:
        res = await sink_ms.on_milestone("Milestone reaching checkpoint 3")
        assert res is True
        mock_sleep_ms.assert_awaited_once_with(2.0)
        assert bot_milestone.send_message.call_count == 2

    # 3. TelegramProgressSink on_complete with RetryAfter(retry_after=2.0)
    bot_complete = AsyncMock()
    cp_sent_msg = MagicMock(message_id=779)
    bot_complete.send_message.side_effect = [
        RetryAfter(retry_after=2.0),
        cp_sent_msg,
    ]
    sink_cp = TelegramProgressSink(bot=bot_complete, chat_id=123, thread_id=456)
    with patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep_cp:
        await sink_cp.on_complete("Turn completed successfully", artifacts=[])
        mock_sleep_cp.assert_awaited_once_with(2.0)
        assert bot_complete.send_message.call_count == 2


@pytest.mark.asyncio
@getattr(pytest.mark, "ERR-HTML-BAD-REQUEST-FALLBACK")
async def test_deliver_text_bad_request_case_variations_ERR_HTML_BAD_REQUEST_FALLBACK() -> None:
    """[ERR-HTML-BAD-REQUEST-FALLBACK]: Entity parse error variations (case, apostrophes, format)
    trigger plain-text fallback, while unrecoverable chat errors do not trigger futile retries.
    """
    variations = [
        "can't parse entities: byte offset 20",
        "CAN'T PARSE ENTITIES: UNCLOSED TAG",
        "Can’t parse entities: unexpected end tag",
        "Bad Request: can't parse entities",
    ]
    for err_text in variations:
        exc = BadRequest(err_text)
        assert _is_entity_parse_error(exc) is True
        bot = AsyncMock()
        fb_msg = MagicMock(message_id=901)
        bot.send_message.side_effect = [
            exc,
            fb_msg,
        ]
        res = await deliver_text(bot, chat_id=123, thread_id=456, text="Hello **world**!")
        assert res == [fb_msg]
        assert bot.send_message.call_count == 2
        assert bot.send_message.call_args_list[0].kwargs["parse_mode"] == ParseMode.HTML
        assert bot.send_message.call_args_list[1].kwargs["parse_mode"] is None
        assert "Hello world!" in bot.send_message.call_args_list[1].kwargs["text"]

    # Verify unrecoverable target error does not perform plain-text retry
    bot_unrec = AsyncMock()
    chat_exc = BadRequest("Bad Request: chat not found")
    assert _is_entity_parse_error(chat_exc) is False
    bot_unrec.send_message.side_effect = chat_exc
    res_unrec = await deliver_text(bot_unrec, chat_id=123, thread_id=None, text="Unreachable chat test")
    assert res_unrec == []
    assert bot_unrec.send_message.call_count == 1


@pytest.mark.asyncio
@getattr(pytest.mark, "ERR-HTML-BAD-REQUEST-FALLBACK")
async def test_deliver_text_html_fallback_preserves_links_and_entities_ERR_HTML_BAD_REQUEST_FALLBACK() -> None:
    """[ERR-HTML-BAD-REQUEST-FALLBACK]: Plain-text fallback preserves markdown links, URLs,
    and unescapes all entities without content loss.
    """
    bot = AsyncMock()
    fb_msg = MagicMock(message_id=902)
    bot.send_message.side_effect = [
        BadRequest("Can't parse entities: byte offset 10"),
        fb_msg,
    ]

    raw_text = (
        "Check [Release Notes](https://example.com/releases/v1) and [docs](https://example.com/docs).\n"
        "Reference: <a href=\"https://api.example.com\">API Docs</a>\n"
        "Autolink: [https://example.com/auto](https://example.com/auto)\n"
        "Formula: `x < 10 & y > 20 & z != 0`\n"
        "Special: \"hello\" & <test> 'world'"
    )
    res = await deliver_text(bot, chat_id=123, thread_id=None, text=raw_text)
    assert res == [fb_msg]
    fb_kwargs = bot.send_message.call_args_list[1].kwargs
    assert fb_kwargs["parse_mode"] is None
    delivered = fb_kwargs["text"]

    # Verify link targets are preserved
    assert "Release Notes (https://example.com/releases/v1)" in delivered
    assert "docs (https://example.com/docs)" in delivered
    assert "API Docs (https://api.example.com)" in delivered
    assert "https://example.com/auto" in delivered
    assert "https://example.com/auto (https://example.com/auto)" not in delivered

    # Verify HTML entities are unescaped and preserved without loss
    assert "x < 10 & y > 20 & z != 0" in delivered
    assert '"hello"' in delivered
    assert "<test>" in delivered
    assert "'world'" in delivered
    assert "&amp;" not in delivered
    assert "&lt;" not in delivered
    assert "&gt;" not in delivered
    assert "&quot;" not in delivered
    assert "&#39;" not in delivered


@pytest.mark.asyncio
@getattr(pytest.mark, "ERR-HTML-BAD-REQUEST-FALLBACK")
async def test_deliver_text_html_fallback_chunking_long_message_ERR_HTML_BAD_REQUEST_FALLBACK() -> None:
    """[ERR-HTML-BAD-REQUEST-FALLBACK]: Plain-text fallback divides long messages exceeding
    single-message limits into parts <= 4000 characters with parse_mode=None and attaches reply_markup to last part.
    """
    # 1. Multi-chunk delivery where all chunks fail HTML entity parsing
    bot = AsyncMock()
    msg1 = MagicMock(message_id=910)
    msg2 = MagicMock(message_id=911)
    bot.send_message.side_effect = [
        BadRequest("Can't parse entities: can't find end tag"),
        msg1,
        BadRequest("Can't parse entities: byte offset 30"),
        msg2,
    ]

    markup = MagicMock()
    # 5000+ char message that splits into 2 HTML chunks
    long_content = "Chunk 1 line: " + ("DataA " * 300) + "\n\nChunk 2 line: " + ("DataB " * 300)
    res = await deliver_text(bot, chat_id=123, thread_id=None, text=long_content, reply_markup=markup)

    assert res == [msg1, msg2]
    # Chunk 0: HTML try (failed) + Plain fallback (msg1)
    # Chunk 1: HTML try (failed) + Plain fallback (msg2)
    assert bot.send_message.call_count == 4
    c0_html = bot.send_message.call_args_list[0].kwargs
    c0_plain = bot.send_message.call_args_list[1].kwargs
    c1_html = bot.send_message.call_args_list[2].kwargs
    c1_plain = bot.send_message.call_args_list[3].kwargs

    assert c0_html["parse_mode"] == ParseMode.HTML
    assert c0_plain["parse_mode"] is None
    assert "reply_markup" not in c0_plain

    assert c1_html["parse_mode"] == ParseMode.HTML
    assert c1_plain["parse_mode"] is None
    assert c1_plain.get("reply_markup") == markup

    # 2. Oversized single chunk exceeding 4096 chars fallback splitting
    with patch("src.presentation.subdivide_html_chunks", return_value=["X" * 6000]):
        bot_oversized = AsyncMock()
        fb_part1 = MagicMock(message_id=912)
        fb_part2 = MagicMock(message_id=913)
        bot_oversized.send_message.side_effect = [fb_part1, fb_part2]

        res_oversized = await deliver_text(
            bot_oversized, chat_id=123, thread_id=None, text="Oversized content", reply_markup=markup
        )
        assert res_oversized == [fb_part1, fb_part2]
        # Because len > 4096, try_html is False; dispatches directly to fallback_parts
        assert bot_oversized.send_message.call_count == 2
        p1 = bot_oversized.send_message.call_args_list[0].kwargs
        p2 = bot_oversized.send_message.call_args_list[1].kwargs
        assert p1["parse_mode"] is None
        assert p2["parse_mode"] is None
        assert len(p1["text"]) <= 4000
        assert len(p2["text"]) <= 4000
        assert "reply_markup" not in p1
        assert p2.get("reply_markup") == markup


@pytest.mark.asyncio
@getattr(pytest.mark, "ERR-DELIVERY-RETRY-AFTER")
async def test_get_retry_delay_comprehensive_edge_cases_ERR_DELIVERY_RETRY_AFTER() -> None:
    """[ERR-DELIVERY-RETRY-AFTER]: get_retry_delay handles floats, ints, timedeltas, parameters.retry_after,
    and safely falls back to 1.0 for non-positive or malformed values.
    """
    # Float
    assert get_retry_delay(RetryAfter(retry_after=2.5)) == 2.5
    # Int
    assert get_retry_delay(RetryAfter(retry_after=5)) == 5.0
    # Timedelta
    assert get_retry_delay(RetryAfter(retry_after=timedelta(seconds=3.75))) == 3.75
    # Parameters attribute fallback
    mock_with_params = MagicMock(spec=Exception)
    mock_with_params.retry_after = None
    mock_with_params.parameters = MagicMock(retry_after=4.2)
    assert get_retry_delay(mock_with_params) == 4.2

    # Non-positive values clamp to 1.0
    assert get_retry_delay(RetryAfter(retry_after=0)) == 1.0
    assert get_retry_delay(RetryAfter(retry_after=-3.0)) == 1.0

    # NaN / Inf clamp to 1.0
    mock_nan = MagicMock(spec=Exception, retry_after=float("nan"))
    mock_inf = MagicMock(spec=Exception, retry_after=float("inf"))
    assert get_retry_delay(mock_nan) == 1.0
    assert get_retry_delay(mock_inf) == 1.0

    # Malformed strings or non-numeric types clamp to 1.0
    mock_invalid = MagicMock(spec=Exception, retry_after="invalid")
    assert get_retry_delay(mock_invalid) == 1.0

    # Generic exception without attributes clamps to 1.0
    assert get_retry_delay(Exception("Generic flood control")) == 1.0


@pytest.mark.asyncio
@getattr(pytest.mark, "ERR-DELIVERY-RETRY-AFTER")
async def test_deliver_text_flood_control_retry_exhaustion_ERR_DELIVERY_RETRY_AFTER() -> None:
    """[ERR-DELIVERY-RETRY-AFTER]: Persistent RetryAfter errors across MAX_RETRIES attempts
    exhaust retries and deliver_text returns gracefully without crashing.
    """
    bot = AsyncMock()
    bot.send_message.side_effect = RetryAfter(retry_after=1.0)

    with patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
        res = await deliver_text(bot, chat_id=123, thread_id=None, text="Retried update")
        assert res == []
        # MAX_RETRIES is 3 -> 4 total attempts
        assert bot.send_message.call_count == MAX_RETRIES + 1
        assert mock_sleep.await_count == MAX_RETRIES


@pytest.mark.asyncio
@getattr(pytest.mark, "ERR-DELIVERY-RETRY-AFTER")
async def test_deliver_text_plain_fallback_with_retry_after_ERR_DELIVERY_RETRY_AFTER() -> None:
    """[ERR-DELIVERY-RETRY-AFTER]: Flood control during plain text fallback retries with backoff
    and successfully delivers the fallback message.
    """
    bot = AsyncMock()
    sent_fallback = MagicMock(message_id=920)
    bot.send_message.side_effect = [
        BadRequest("Can't parse entities: byte offset 5"),
        RetryAfter(retry_after=1.5),
        sent_fallback,
    ]

    with patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
        res = await deliver_text(bot, chat_id=123, thread_id=None, text="Failed HTML `count < 5`")
        assert res == [sent_fallback]
        assert bot.send_message.call_count == 3
        mock_sleep.assert_awaited_once_with(1.5)
        # Check that final message was fallback with parse_mode=None
        final_call = bot.send_message.call_args_list[2].kwargs
        assert final_call["parse_mode"] is None
        assert "Failed HTML count < 5" in final_call["text"]


@pytest.mark.asyncio
@getattr(pytest.mark, "ERR-THREAD-NOT-FOUND-EMERGENCY-FALLBACK")
async def test_deliver_text_topic_deleted_emergency_root_fallback_ERR_THREAD_NOT_FOUND_EMERGENCY_FALLBACK() -> None:
    """[ERR-THREAD-NOT-FOUND-EMERGENCY-FALLBACK]: When Telegram returns BadRequest('message thread not found')
    for a message directed to a forum topic, deliver_text MUST invoke _emergency_root_fallback, prepend
    EMERGENCY_ROOT_FALLBACK_PREFIX, and deliver to root chat (message_thread_id=None).
    """
    bot = AsyncMock()
    fallback_msg = MagicMock(message_id=555)
    bot.send_message.side_effect = [
        BadRequest("message thread not found"),
        fallback_msg,
    ]

    with patch("src.presentation._emergency_root_fallback", wraps=_emergency_root_fallback) as spy_fallback:
        res = await deliver_text(bot, chat_id=123, thread_id=789, text="Milestone update payload")

        assert res == [fallback_msg]
        spy_fallback.assert_awaited_once()

        assert bot.send_message.call_count == 2
        # Attempt 1: sent to topic 789
        call_topic = bot.send_message.call_args_list[0].kwargs
        assert call_topic["message_thread_id"] == 789
        assert call_topic["chat_id"] == 123

        # Attempt 2: fallback to root chat
        call_root = bot.send_message.call_args_list[1].kwargs
        assert call_root["message_thread_id"] is None
        assert call_root["chat_id"] == 123
        assert call_root["text"].startswith(EMERGENCY_ROOT_FALLBACK_PREFIX)
        assert "Milestone update payload" in call_root["text"]


@pytest.mark.asyncio
@getattr(pytest.mark, "ERR-THREAD-NOT-FOUND-EMERGENCY-FALLBACK")
async def test_telegram_progress_sink_on_milestone_topic_deleted_emergency_root_fallback_ERR_THREAD_NOT_FOUND_EMERGENCY_FALLBACK() -> None:
    """[ERR-THREAD-NOT-FOUND-EMERGENCY-FALLBACK]: Outbound milestone message directed to a deleted
    forum topic (send_thread_id=789) executes emergency root fallback to message_thread_id=None
    and reports success.
    """
    bot = AsyncMock()
    fallback_msg = MagicMock(message_id=777)
    bot.send_message.side_effect = [
        BadRequest("message thread not found"),
        fallback_msg,
    ]

    sink = TelegramProgressSink(bot=bot, chat_id=456, thread_id=789)
    ok = await sink.on_milestone("Analysis completed successfully")

    assert ok is True
    assert sink._has_delivered_milestone is True
    assert bot.send_message.call_count == 2
    root_call = bot.send_message.call_args_list[1].kwargs
    assert root_call["message_thread_id"] is None
    assert root_call["text"].startswith(EMERGENCY_ROOT_FALLBACK_PREFIX)
    assert "Analysis completed successfully" in root_call["text"]


@pytest.mark.asyncio
@getattr(pytest.mark, "ERR-THREAD-NOT-FOUND-EMERGENCY-FALLBACK")
async def test_telegram_progress_sink_on_complete_topic_deleted_emergency_root_fallback_ERR_THREAD_NOT_FOUND_EMERGENCY_FALLBACK() -> None:
    """[ERR-THREAD-NOT-FOUND-EMERGENCY-FALLBACK]: Outbound completion message directed to a deleted
    forum topic executes emergency root fallback and applies thumbs-up reaction.
    """
    bot = AsyncMock()
    fallback_msg = MagicMock(message_id=888)
    bot.send_message.side_effect = [
        BadRequest("message thread not found"),
        fallback_msg,
    ]

    sink = TelegramProgressSink(bot=bot, chat_id=456, thread_id=789, user_message_id=10)
    await sink.on_complete("All tasks finished successfully", artifacts=[])

    assert bot.send_message.call_count == 2
    root_call = bot.send_message.call_args_list[1].kwargs
    assert root_call["message_thread_id"] is None
    assert root_call["text"].startswith(EMERGENCY_ROOT_FALLBACK_PREFIX)
    assert "All tasks finished successfully" in root_call["text"]
    bot.set_message_reaction.assert_awaited_once()


@pytest.mark.asyncio
@getattr(pytest.mark, "ERR-DELIVERY-PERSISTENT-NETWORK-ERROR")
async def test_deliver_text_persistent_network_error_ERR_DELIVERY_PERSISTENT_NETWORK_ERROR(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """[ERR-DELIVERY-PERSISTENT-NETWORK-ERROR]: When bot.send_message raises NetworkError persistently,
    the error MUST be logged at error level and deliver_text MUST return [] without unhandled exception.
    """
    bot = AsyncMock()
    bot.send_message.side_effect = NetworkError("Connection reset by peer")

    with caplog.at_level(logging.ERROR, logger="agy_telemote.presentation"):
        res = await deliver_text(bot, chat_id=123, thread_id=789, text="Milestone progress")

    assert res == []
    assert any(
        record.levelno == logging.ERROR
        and "deliver_text send failed with network error" in record.message
        for record in caplog.records
    )


@pytest.mark.asyncio
@getattr(pytest.mark, "ERR-DELIVERY-PERSISTENT-NETWORK-ERROR")
async def test_deliver_text_persistent_timed_out_ERR_DELIVERY_PERSISTENT_NETWORK_ERROR(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """[ERR-DELIVERY-PERSISTENT-NETWORK-ERROR]: When bot.send_message raises TimedOut persistently,
    the error MUST be logged at error level and deliver_text MUST return [] without unhandled exception.
    """
    bot = AsyncMock()
    bot.send_message.side_effect = TimedOut("Telegram API request timed out")

    with caplog.at_level(logging.ERROR, logger="agy_telemote.presentation"):
        res = await deliver_text(bot, chat_id=123, thread_id=None, text="Completion message")

    assert res == []
    assert any(
        record.levelno == logging.ERROR
        and "deliver_text send failed with network error" in record.message
        for record in caplog.records
    )


@pytest.mark.asyncio
@getattr(pytest.mark, "ERR-DELIVERY-PERSISTENT-NETWORK-ERROR")
async def test_deliver_text_multi_chunk_partial_delivery_on_network_error_ERR_DELIVERY_PERSISTENT_NETWORK_ERROR(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """[ERR-DELIVERY-PERSISTENT-NETWORK-ERROR]: In a multi-chunk delivery, if an earlier chunk succeeds
    and a subsequent chunk encounters a persistent NetworkError, deliver_text MUST return the messages
    successfully sent prior to the failure and log the error at error level.
    """
    bot = AsyncMock()
    msg1 = MagicMock(message_id=901)
    bot.send_message.side_effect = [
        msg1,
        NetworkError("Connection lost during chunk 2"),
    ]

    long_text = "Chunk 1: " + ("alpha " * 300) + "\n\nChunk 2: " + ("beta " * 300)

    with caplog.at_level(logging.ERROR, logger="agy_telemote.presentation"):
        res = await deliver_text(bot, chat_id=123, thread_id=789, text=long_text)

    assert res == [msg1]
    assert bot.send_message.call_count == 2
    assert any(
        record.levelno == logging.ERROR
        and "deliver_text send failed with network error" in record.message
        for record in caplog.records
    )


@pytest.mark.asyncio
@getattr(pytest.mark, "ERR-DELIVERY-PERSISTENT-NETWORK-ERROR")
async def test_telegram_progress_sink_on_milestone_persistent_network_error_ERR_DELIVERY_PERSISTENT_NETWORK_ERROR(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """[ERR-DELIVERY-PERSISTENT-NETWORK-ERROR]: When on_milestone encounters a persistent NetworkError,
    it returns False without raising an unhandled exception, logs appropriately, and keeps typing unsuppressed.
    """
    bot = AsyncMock()
    bot.send_message.side_effect = NetworkError("Network is down")

    sink = TelegramProgressSink(bot=bot, chat_id=123, thread_id=789)
    with caplog.at_level(logging.ERROR, logger="agy_telemote.presentation"):
        ok = await sink.on_milestone("Progress report")

    assert ok is False
    assert sink._has_delivered_milestone is False
    assert sink._typing_suppressed is False
    assert any(
        record.levelno == logging.ERROR
        and "deliver_text send failed with network error" in record.message
        for record in caplog.records
    )


@pytest.mark.asyncio
@getattr(pytest.mark, "ERR-DELIVERY-PERSISTENT-NETWORK-ERROR")
async def test_telegram_progress_sink_on_complete_persistent_network_error_ERR_DELIVERY_PERSISTENT_NETWORK_ERROR(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """[ERR-DELIVERY-PERSISTENT-NETWORK-ERROR]: When on_complete encounters a persistent TimedOut error,
    it safely attempts fallback warning reaction, logs at error level, and does not propagate an unhandled exception.
    """
    bot = AsyncMock()
    bot.send_message.side_effect = TimedOut("Operation timed out")

    sink = TelegramProgressSink(bot=bot, chat_id=123, thread_id=789, user_message_id=99)
    with caplog.at_level(logging.ERROR, logger="agy_telemote.presentation"):
        await sink.on_complete("Final answer payload", [])

    assert any(
        record.levelno == logging.ERROR
        and "deliver_text send failed with network error" in record.message
        for record in caplog.records
    )
    bot.set_message_reaction.assert_awaited_once()
    assert bot.set_message_reaction.call_args.kwargs["reaction"][0].emoji == "⚠️"


