from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from src.presentation import TelegramProgressSink
from src.turn_runner import (
    InMemoryProgressSink,
    ProgressSink,
    TurnRunner,
    TurnSession,
)


def test_progress_sink_protocol_conformance():
    sink = InMemoryProgressSink()
    assert isinstance(sink, ProgressSink)


@pytest.mark.asyncio
async def test_turn_runner_basic_execution_and_stream():
    sink = InMemoryProgressSink()
    runner = TurnRunner()

    session = TurnSession(
        chat_id=123,
        thread_id=456,
        conversation_id="conv-1",
        workspace_path="/tmp/test_ws",
        model="flash",
    )

    async def fake_stream(**kwargs):
        yield {"type": "init", "conversation_id": "conv-1"}
        yield {"type": "status", "status_text": "💭 Sedang berpikir..."}
        yield {"type": "action", "action_name": "Read File"}
        yield {
            "type": "final",
            "content": "Turn completed successfully.",
            "artifacts": [],
            "needs_feedback": False,
            "is_error": False,
            "conversation_id": "conv-1",
        }

    with patch("src.turn_runner.agentapi.execute_and_stream_response", side_effect=fake_stream):
        await runner.run_turn(prompt="Hello agent", session=session, sink=sink)

    assert sink.heartbeats >= 1
    assert "💭 Sedang berpikir..." in sink.statuses
    assert "⚙️ Sedang: `Read File`..." in sink.statuses
    assert sink.completed_text == "Turn completed successfully."
    assert sink.completed_artifacts == []
    assert len(sink.errors) == 0


@pytest.mark.asyncio
async def test_turn_runner_triage_hook_forwards_badge_to_sink():
    sink = InMemoryProgressSink()
    runner = TurnRunner()
    session = TurnSession(chat_id=1, thread_id=2, workspace_path="/tmp/test_ws")

    async def fake_stream(**kwargs):
        yield {"type": "final", "content": "Done", "artifacts": [], "is_error": False}

    with (
        patch("src.turn_runner.agentapi.execute_and_stream_response", side_effect=fake_stream),
        patch(
            "src.turn_runner.run_workspace_triage",
            return_value={"primary_specialist": "drew", "intent": "investigation"},
        ),
    ):
        await runner.run_turn(prompt="Investigate bug", session=session, sink=sink)

    assert any("🔍 [Drew] Memproses `investigation`..." in s for s in sink.statuses)
    assert sink.completed_text == "Done"


@pytest.mark.asyncio
async def test_turn_runner_triage_hook_failure_handled_safely():
    sink = InMemoryProgressSink()
    runner = TurnRunner()
    session = TurnSession(chat_id=1, thread_id=2, workspace_path="/tmp/test_ws")

    async def fake_stream(**kwargs):
        yield {"type": "final", "content": "Done", "artifacts": [], "is_error": False}

    with (
        patch("src.turn_runner.agentapi.execute_and_stream_response", side_effect=fake_stream),
        patch("src.turn_runner.run_workspace_triage", side_effect=RuntimeError("Hook crashed")),
    ):
        await runner.run_turn(prompt="Any prompt", session=session, sink=sink)

    assert sink.completed_text == "Done"


@pytest.mark.asyncio
async def test_turn_runner_periodic_heartbeats():
    sink = InMemoryProgressSink()
    runner = TurnRunner(heartbeat_interval=0.05)
    session = TurnSession(chat_id=1, thread_id=2, workspace_path="/tmp/test_ws")

    async def fake_stream(**kwargs):
        yield {"type": "status", "status_text": "Thinking..."}
        await asyncio.sleep(0.16)
        yield {"type": "final", "content": "Done", "artifacts": [], "is_error": False}

    with (
        patch("src.turn_runner.agentapi.execute_and_stream_response", side_effect=fake_stream),
        patch("src.turn_runner.run_workspace_triage", return_value=None),
    ):
        await runner.run_turn(prompt="Long task", session=session, sink=sink)

    # With 0.05s interval over 0.16s, we expect at least 3 heartbeats (initial + background)
    assert sink.heartbeats >= 3
    assert sink.completed_text == "Done"


@pytest.mark.asyncio
async def test_turn_runner_detects_and_forwards_artifacts_with_mime_type():
    sink = InMemoryProgressSink()
    runner = TurnRunner()
    session = TurnSession(chat_id=1, thread_id=2, workspace_path="/tmp/test_ws")

    async def fake_stream(**kwargs):
        # Stream emits an artifact during execution
        yield {"type": "artifact", "path": "/tmp/test_ws/output.json"}
        # Stream finishes with final artifacts list including another artifact
        yield {
            "type": "final",
            "content": "Finished generating artifacts",
            "artifacts": ["/tmp/test_ws/output.json", "/tmp/test_ws/chart.png"],
            "is_error": False,
        }

    with (
        patch("src.turn_runner.agentapi.execute_and_stream_response", side_effect=fake_stream),
        patch("src.turn_runner.run_workspace_triage", return_value=None),
    ):
        await runner.run_turn(prompt="Generate files", session=session, sink=sink)

    assert len(sink.artifacts) == 2
    paths = [p for p, _ in sink.artifacts]
    mimes = [m for _, m in sink.artifacts]

    assert Path("/tmp/test_ws/output.json") in paths
    assert Path("/tmp/test_ws/chart.png") in paths

    # Verify mime types
    idx_json = paths.index(Path("/tmp/test_ws/output.json"))
    idx_png = paths.index(Path("/tmp/test_ws/chart.png"))
    assert mimes[idx_json] == "application/json"
    assert mimes[idx_png] == "image/png"
    assert sink.completed_artifacts == ["/tmp/test_ws/output.json", "/tmp/test_ws/chart.png"]


@pytest.mark.asyncio
async def test_turn_runner_persists_conversation_id_and_step_index_to_db(tmp_db_path):
    from src import db

    await db.init_db(tmp_db_path)
    await db.save_topic(
        thread_id=101,
        chat_id=202,
        topic_name="Task Thread",
        conversation_id=None,
        last_synced_step_index=0,
        db_path=tmp_db_path,
    )

    sink = InMemoryProgressSink()
    runner = TurnRunner(db_path=tmp_db_path)
    session = TurnSession(chat_id=202, thread_id=101, conversation_id=None)

    async def fake_stream(**kwargs):
        yield {"type": "init", "conversation_id": "persisted-conv-999"}
        yield {"type": "final", "content": "Done", "artifacts": [], "is_error": False}

    fake_steps = [
        {"type": "PLANNER_RESPONSE", "step_index": 7, "content": "Doing step 7", "status": "DONE"}
    ]

    with (
        patch("src.turn_runner.agentapi.execute_and_stream_response", side_effect=fake_stream),
        patch("src.turn_runner.agentapi.get_cascade_trajectory_steps", return_value=fake_steps),
        patch("src.turn_runner.agentapi.extract_step_content", side_effect=lambda s: s),
        patch("src.turn_runner.run_workspace_triage", return_value=None),
    ):
        await runner.run_turn(prompt="Persist test", session=session, sink=sink)

    # Topic in SQLite DB should have updated conversation_id and last_synced_step_index
    topic = await db.get_topic(chat_id=202, thread_id=101, db_path=tmp_db_path)
    assert topic is not None
    assert topic["conversation_id"] == "persisted-conv-999"
    assert topic["last_synced_step_index"] == 7
    assert session.conversation_id == "persisted-conv-999"
    assert session.last_synced_step_index == 7


@pytest.mark.asyncio
async def test_turn_runner_stream_error_forwards_to_sink_on_error():
    sink = InMemoryProgressSink()
    runner = TurnRunner()
    session = TurnSession(chat_id=1, thread_id=2)

    async def fake_stream(**kwargs):
        yield {
            "type": "final",
            "content": "Execution failed: model crashed",
            "artifacts": [],
            "is_error": True,
        }

    with (
        patch("src.turn_runner.agentapi.execute_and_stream_response", side_effect=fake_stream),
        patch("src.turn_runner.run_workspace_triage", return_value=None),
    ):
        await runner.run_turn(prompt="Failing prompt", session=session, sink=sink)

    assert sink.completed_text is None
    assert len(sink.errors) == 1
    assert "Execution failed: model crashed" in sink.errors[0]


@pytest.mark.asyncio
async def test_turn_runner_exception_forwards_to_sink_on_error():
    sink = InMemoryProgressSink()
    runner = TurnRunner()
    session = TurnSession(chat_id=1, thread_id=2)

    async def fake_stream(**kwargs):
        raise RuntimeError("Subprocess pipe broken")
        yield {}  # make it a generator

    with (
        patch("src.turn_runner.agentapi.execute_and_stream_response", side_effect=fake_stream),
        patch("src.turn_runner.run_workspace_triage", return_value=None),
    ):
        await runner.run_turn(prompt="Pipe fail", session=session, sink=sink)

    assert sink.completed_text is None
    assert len(sink.errors) == 1
    assert "Subprocess pipe broken" in sink.errors[0]


@pytest.mark.asyncio
async def test_turn_runner_dict_session_compatibility():
    sink = InMemoryProgressSink()
    runner = TurnRunner()
    raw_session = {
        "chat_id": 99,
        "thread_id": 88,
        "conversation_id": "dict-conv",
        "workspace_path": "/tmp/dict_ws",
        "model": "pro",
    }

    async def fake_stream(**kwargs):
        assert kwargs["conversation_id"] == "dict-conv"
        assert kwargs["model"] == "pro"
        assert kwargs["cwd"] == "/tmp/dict_ws"
        yield {
            "type": "final",
            "content": "Success from dict session",
            "artifacts": [],
            "is_error": False,
        }

    with (
        patch("src.turn_runner.agentapi.execute_and_stream_response", side_effect=fake_stream),
        patch("src.turn_runner.run_workspace_triage", return_value=None),
    ):
        await runner.run_turn(prompt="Dict test", session=raw_session, sink=sink)

    assert sink.completed_text == "Success from dict session"


@pytest.mark.asyncio
async def test_turn_runner_cancellation_preserved():
    sink = InMemoryProgressSink()
    runner = TurnRunner(heartbeat_interval=0.01)
    session = TurnSession(chat_id=1, thread_id=2)

    async def fake_stream(**kwargs):
        await asyncio.sleep(5.0)
        yield {"type": "final", "content": "Done", "artifacts": [], "is_error": False}

    task = asyncio.create_task(runner.run_turn(prompt="Cancel test", session=session, sink=sink))
    with (
        patch("src.turn_runner.agentapi.execute_and_stream_response", side_effect=fake_stream),
        patch("src.turn_runner.run_workspace_triage", return_value=None),
    ):
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


@pytest.mark.asyncio
async def test_telegram_progress_sink_protocol_conformance():
    bot = AsyncMock()
    sink = TelegramProgressSink(bot=bot, chat_id=1, thread_id=2)
    assert isinstance(sink, ProgressSink)


@pytest.mark.asyncio
async def test_telegram_progress_sink_typing_heartbeat():
    bot = AsyncMock()
    sink = TelegramProgressSink(bot=bot, chat_id=10, thread_id=20)

    # First heartbeat calls send_chat_action
    await sink.on_heartbeat()
    assert bot.send_chat_action.call_count == 1
    call_args = bot.send_chat_action.call_args.kwargs
    assert call_args["chat_id"] == 10
    assert call_args["message_thread_id"] == 20
    assert call_args["action"] == "typing"

    # Rapid second heartbeat is throttled (<= 4s)
    await sink.on_heartbeat()
    assert bot.send_chat_action.call_count == 1


@pytest.mark.asyncio
async def test_telegram_progress_sink_status_bubble_and_debounce():
    bot = AsyncMock()
    status_msg = MagicMock(message_id=777)
    bot.send_message.return_value = status_msg

    sink = TelegramProgressSink(bot=bot, chat_id=10, thread_id=20, debounce_interval=0.1)

    # Initial status sends message
    await sink.on_status("Initial thinking...")
    assert sink.status_msg_id == 777
    assert bot.send_message.call_count == 1

    # Second status immediately triggers debounce
    await sink.on_status("Running tool...")
    # Not edited immediately due to debounce
    assert bot.edit_message_text.call_count == 0

    # Wait for debounce interval to fire
    await asyncio.sleep(0.15)
    assert bot.edit_message_text.call_count == 1
    assert "Running tool..." in bot.edit_message_text.call_args.kwargs["text"]


@pytest.mark.asyncio
async def test_telegram_progress_sink_on_artifact(tmp_path):
    bot = AsyncMock()
    sink = TelegramProgressSink(bot=bot, chat_id=10, thread_id=20)

    artifact_file = tmp_path / "report.md"
    artifact_file.write_text("# Test Deliverable")

    await sink.on_artifact(artifact_file, "text/markdown")
    assert bot.send_document.call_count == 1
    call_args = bot.send_document.call_args.kwargs
    assert call_args["chat_id"] == 10
    assert call_args["message_thread_id"] == 20
    assert "report.md" in call_args["caption"]


@pytest.mark.asyncio
async def test_telegram_progress_sink_on_complete_deletes_bubble_and_delivers():
    bot = AsyncMock()
    sink = TelegramProgressSink(
        bot=bot,
        chat_id=10,
        thread_id=20,
        status_msg_id=777,
        user_message_id=123,
    )

    with patch("src.presentation.deliver_markdown_message", new_callable=AsyncMock) as mock_deliver:
        await sink.on_complete("Here is the final code.", artifacts=[])
        assert bot.delete_message.call_count == 1
        assert bot.delete_message.call_args.kwargs["message_id"] == 777
        assert sink.status_msg_id is None

        # Reaction set to ✅
        assert bot.set_message_reaction.call_count == 1

        # Final text delivered
        mock_deliver.assert_called_once_with(bot, 10, 20, "Here is the final code.")


@pytest.mark.asyncio
async def test_telegram_progress_sink_on_error():
    bot = AsyncMock()
    sink = TelegramProgressSink(
        bot=bot,
        chat_id=10,
        thread_id=20,
        status_msg_id=777,
        user_message_id=123,
    )

    with patch("src.presentation.deliver_markdown_message", new_callable=AsyncMock) as mock_deliver:
        await sink.on_error("Process killed with exit code 1")
        assert bot.delete_message.call_count == 1
        # Reaction cleared (None/empty)
        assert bot.set_message_reaction.call_count == 1
        call_reaction = bot.set_message_reaction.call_args.kwargs["reaction"]
        assert call_reaction == []

        # Error delivered
        mock_deliver.assert_called_once()
        assert "Process killed" in mock_deliver.call_args.args[3]
