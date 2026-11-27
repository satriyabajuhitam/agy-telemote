
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch
import pytest
from telegram.error import NetworkError, TelegramError, TimedOut

from src.presentation import TelegramProgressSink
from src.turn_runner import (
    InMemoryProgressSink,
    ProgressSink,
    TurnRunner,
    TurnSession,
    TurnResult,
    calculate_max_retries,
    is_deliverable_artifact,
    resolve_and_validate_artifact_path,
)


@pytest.fixture(autouse=True)
def _allow_test_workspaces(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src import config
    roots = list(config.ALLOWED_WORKSPACE_ROOTS)
    if tmp_path.parent not in roots:
        roots.append(tmp_path.parent)
        monkeypatch.setattr(config, "ALLOWED_WORKSPACE_ROOTS", tuple(roots))


def test_progress_sink_protocol_conformance():
    sink = InMemoryProgressSink()
    assert isinstance(sink, ProgressSink)


@pytest.fixture
def mock_process_factory():
    def _factory(stream_lines=None, returncode=0, stderr_data=b""):
        lines = stream_lines or []
        lines = list(lines) # copy

        async def mock_launcher(*args, **kwargs):
            proc = AsyncMock()
            proc.pid = 999
            proc.returncode = returncode
            proc.wait = AsyncMock(return_value=returncode)

            async def readline():
                if lines:
                    return lines.pop(0)
                return b''
            proc.stdout.readline = AsyncMock(side_effect=readline)

            async def stderr_read(n=4096):
                # Return data once then EOF
                if getattr(stderr_read, 'done', False):
                    return b''
                setattr(stderr_read, 'done', True)
                return stderr_data

            proc.stderr.read = AsyncMock(side_effect=stderr_read)

            transport_mock = AsyncMock()
            transport_mock.is_closing = lambda: False
            transport_mock.close = lambda: None
            proc._transport = transport_mock

            return proc


        return mock_launcher
    return _factory


@pytest.mark.asyncio
async def test_turn_runner_basic_execution_and_stream(mock_process_factory, tmp_path):
    sink = InMemoryProgressSink()

    stream = [
        b'{"event": "init", "conversation_id": "conv-1"}\n',
        b'{"event": "step_update", "step_update": {"step_type": "thought", "text_delta": "Berpikir...", "thinking": "Berpikir...", "state": "ACTIVE"}}\n',
        b'{"event": "step_update", "step_update": {"step_type": "tool", "tool_name": "view_file", "state": "ACTIVE"}}\n',
        b'{"event": "result", "result": {"conversation_id": "conv-1", "response": "Turn completed successfully.", "status": "SUCCESS"}}\n',
    ]
    runner = TurnRunner(process_launcher=mock_process_factory(stream))

    test_ws = tmp_path / "test_ws"
    test_ws.mkdir()

    session = TurnSession(
        chat_id=123,
        thread_id=456,
        conversation_id="conv-1",
        workspace_path=str(test_ws),
        model="flash",
    )

    result = await runner.run_turn(prompt="Hello agent", session=session, sink=sink)

    assert sink.heartbeats >= 1
    assert "💭 Berpikir: Berpikir..." in sink.statuses
    assert "⚙️ Running: `Reading file`..." in sink.statuses
    assert sink.completed_text == "Turn completed successfully."
    assert sink.completed_artifacts == []
    assert len(sink.errors) == 0

    assert isinstance(result, TurnResult)
    assert result.conversation_id == "conv-1"
    assert result.final_text == "Turn completed successfully."


@pytest.mark.asyncio
async def test_turn_runner_periodic_heartbeats(mock_process_factory, tmp_path):
    sink = InMemoryProgressSink()

    async def slow_launcher(*args, **kwargs):
        proc = AsyncMock()
        proc.pid = 999
        proc.returncode = 0
        proc.wait = AsyncMock(return_value=0)

        lines = [
            b'{"event": "step_update", "step_update": {"step_type": "thought", "text_delta": "Thinking...", "state": "ACTIVE"}}\n',
            b'SLOW',
            b'{"event": "result", "result": {"response": "Done", "status": "SUCCESS"}}\n',
        ]
        async def readline():
            if lines:
                val = lines.pop(0)
                if val == b'SLOW':
                    await asyncio.sleep(0.16)
                    return await readline()
                return val
            return b''
        proc.stdout.readline = AsyncMock(side_effect=readline)

        proc.stderr.read = AsyncMock(return_value=b'')

        transport_mock = AsyncMock()
        transport_mock.is_closing = lambda: False
        transport_mock.close = lambda: None
        proc._transport = transport_mock

        return proc


    runner = TurnRunner(heartbeat_interval=0.05, process_launcher=slow_launcher)
    test_ws = tmp_path / "test_ws"
    test_ws.mkdir()
    session = TurnSession(chat_id=1, thread_id=2, workspace_path=str(test_ws))

    await runner.run_turn(prompt="Long task", session=session, sink=sink)

    assert sink.heartbeats >= 3
    assert sink.completed_text == "Done"


@pytest.mark.asyncio
async def test_turn_runner_detects_and_forwards_artifacts_with_mime_type(mock_process_factory, tmp_path):
    sink = InMemoryProgressSink()
    out_file = tmp_path / "output.json"
    out_file.write_text('{"status": "ok"}')

    import json
    stream = [
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "write_to_file",
                "tool_info": {
                    "parameters": {
                        "TargetFile": str(out_file),
                        "ArtifactMetadata": {"Summary": "Output data"},
                    }
                },
                "state": "DONE",
            },
        }).encode() + b"\n",
        b'{"event": "result", "result": {"response": "Finished generating artifacts", "status": "SUCCESS"}}\n',
    ]
    runner = TurnRunner(process_launcher=mock_process_factory(stream))
    session = TurnSession(chat_id=1, thread_id=2, workspace_path=str(tmp_path))

    await runner.run_turn(prompt="Generate files", session=session, sink=sink)

    assert len(sink.artifacts) >= 1
    paths = [p for p, _ in sink.artifacts]
    mimes = [m for _, m in sink.artifacts]

    assert out_file in paths

    idx_json = paths.index(out_file)
    assert mimes[idx_json] == "application/json"

    # Check results
    assert len(sink.completed_artifacts) == 1
    assert sink.completed_artifacts[0] == str(out_file)


@pytest.mark.asyncio
async def test_turn_runner_persists_conversation_id_and_step_index_to_db(mock_process_factory, tmp_db_path):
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
    stream = [
        b'{"event": "init", "conversation_id": "persisted-conv-999"}\n',
        b'{"event": "step_update", "step_update": {"step_index": 7, "state": "ACTIVE"}}\n',
        b'{"event": "result", "result": {"response": "Done", "status": "SUCCESS"}}\n',
    ]
    runner = TurnRunner(db_path=tmp_db_path, process_launcher=mock_process_factory(stream))
    session = TurnSession(chat_id=202, thread_id=101, conversation_id=None)

    await runner.run_turn(prompt="Persist test", session=session, sink=sink)

    topic = await db.get_topic(chat_id=202, thread_id=101, db_path=tmp_db_path)
    assert topic is not None
    assert topic["conversation_id"] == "persisted-conv-999"
    assert topic["last_synced_step_index"] == 7
    assert session.conversation_id == "persisted-conv-999"
    assert session.last_synced_step_index == 7


@pytest.mark.asyncio
async def test_turn_runner_flat_dm_persists_conversation_id_and_step_index(mock_process_factory, tmp_db_path):
    from src import db

    await db.init_db(tmp_db_path)
    await db.save_topic(
        chat_id=303,
        thread_id=0,
        topic_name="Flat DM Session",
        conversation_id=None,
        last_synced_step_index=0,
        db_path=tmp_db_path,
    )

    sink = InMemoryProgressSink()
    stream = [
        b'{"event": "init", "conversation_id": "flat-dm-conv-123"}\n',
        b'{"event": "step_update", "step_update": {"step_index": 5, "state": "ACTIVE"}}\n',
        b'{"event": "result", "result": {"response": "Turn finished", "status": "SUCCESS"}}\n',
    ]
    runner = TurnRunner(db_path=tmp_db_path, process_launcher=mock_process_factory(stream))
    session = TurnSession(chat_id=303, thread_id=0, conversation_id=None)

    await runner.run_turn(prompt="Flat DM persist test", session=session, sink=sink)

    topic = await db.get_topic(chat_id=303, thread_id=0, db_path=tmp_db_path)
    assert topic is not None
    assert topic["conversation_id"] == "flat-dm-conv-123"
    assert topic["last_synced_step_index"] == 5
    assert session.conversation_id == "flat-dm-conv-123"
    assert session.last_synced_step_index == 5


@pytest.mark.asyncio
async def test_turn_runner_multi_user_flat_dm_persistence_isolation(mock_process_factory, tmp_db_path):
    from src import db

    await db.init_db(tmp_db_path)
    # User 1 and User 2 both have flat DM topics (thread_id = 0)
    await db.save_topic(
        chat_id=101,
        thread_id=0,
        topic_name="User 1 DM",
        conversation_id="u1-conv-initial",
        last_synced_step_index=2,
        db_path=tmp_db_path,
    )
    await db.save_topic(
        chat_id=202,
        thread_id=0,
        topic_name="User 2 DM",
        conversation_id="u2-conv-initial",
        last_synced_step_index=10,
        db_path=tmp_db_path,
    )

    sink = InMemoryProgressSink()
    stream = [
        b'{"event": "init", "conversation_id": "u1-conv-new"}\n',
        b'{"event": "step_update", "step_update": {"step_index": 7, "state": "ACTIVE"}}\n',
        b'{"event": "result", "result": {"response": "Turn done", "status": "SUCCESS"}}\n',
    ]
    runner = TurnRunner(db_path=tmp_db_path, process_launcher=mock_process_factory(stream))
    session1 = TurnSession(chat_id=101, thread_id=0, conversation_id="u1-conv-initial", last_synced_step_index=2)

    await runner.run_turn(prompt="User 1 prompt", session=session1, sink=sink)

    # User 1 must be updated
    u1_topic = await db.get_topic(chat_id=101, thread_id=0, db_path=tmp_db_path)
    assert u1_topic["conversation_id"] == "u1-conv-new"
    assert u1_topic["last_synced_step_index"] == 7

    # User 2 must remain completely untouched
    u2_topic = await db.get_topic(chat_id=202, thread_id=0, db_path=tmp_db_path)
    assert u2_topic["conversation_id"] == "u2-conv-initial"
    assert u2_topic["last_synced_step_index"] == 10


@pytest.mark.asyncio
async def test_turn_runner_stream_error_forwards_to_sink_on_error(mock_process_factory):
    sink = InMemoryProgressSink()

    stream = [
        b'{"event": "result", "result": {"error": "Execution failed: model crashed", "status": "ERROR"}}\n',
    ]
    runner = TurnRunner(process_launcher=mock_process_factory(stream))
    session = TurnSession(chat_id=1, thread_id=2)

    res = await runner.run_turn(prompt="Failing prompt", session=session, sink=sink)

    assert sink.completed_text is None
    assert len(sink.errors) == 1
    assert "Execution failed: model crashed" in sink.errors[0]
    assert res.is_error is True


@pytest.mark.asyncio
async def test_turn_runner_exception_forwards_to_sink_on_error(mock_process_factory):
    sink = InMemoryProgressSink()

    async def crash_launcher(*args, **kwargs):
        raise RuntimeError("Subprocess pipe broken")

    runner = TurnRunner(process_launcher=crash_launcher)
    session = TurnSession(chat_id=1, thread_id=2)

    res = await runner.run_turn(prompt="Pipe fail", session=session, sink=sink)

    assert sink.completed_text is None
    assert len(sink.errors) == 1
    assert "Subprocess pipe broken" in sink.errors[0]
    assert res.is_error is True


@pytest.mark.asyncio
async def test_turn_runner_dict_session_compatibility(mock_process_factory, tmp_path):
    sink = InMemoryProgressSink()

    stream = [
        b'{"event": "result", "result": {"response": "Success from dict session", "status": "SUCCESS"}}\n',
    ]

    runner = TurnRunner(process_launcher=mock_process_factory(stream))
    dict_ws = tmp_path / "dict_ws"
    dict_ws.mkdir()
    raw_session = {
        "chat_id": 99,
        "thread_id": 88,
        "conversation_id": "dict-conv",
        "workspace_path": str(dict_ws),
        "model": "pro",
    }

    await runner.run_turn(prompt="Dict test", session=raw_session, sink=sink)

    assert sink.completed_text == "Success from dict session"


@pytest.mark.asyncio
async def test_turn_runner_cancellation_preserved(mock_process_factory):
    sink = InMemoryProgressSink()

    async def sleep_launcher(*args, **kwargs):
        proc = AsyncMock()
        proc.pid = 999
        proc.returncode = None
        proc.wait = AsyncMock(return_value=0)

        async def readline():
            await asyncio.sleep(5.0)
            return b''

        proc.stdout.readline = AsyncMock(side_effect=readline)

        proc.stderr.read = AsyncMock(return_value=b'')

        transport_mock = AsyncMock()
        transport_mock.is_closing = lambda: False
        transport_mock.close = lambda: None
        proc._transport = transport_mock

        return proc


    runner = TurnRunner(heartbeat_interval=0.01, process_launcher=sleep_launcher)
    session = TurnSession(chat_id=1, thread_id=2)

    task = asyncio.create_task(runner.run_turn(prompt="Cancel test", session=session, sink=sink))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_turn_runner_idle_timeout():
    sink = InMemoryProgressSink()

    async def hanging_launcher(*args, **kwargs):
        proc = AsyncMock()
        proc.pid = 888
        proc.returncode = None
        proc.wait = AsyncMock(return_value=0)

        async def readline():
            await asyncio.sleep(1.0)
            return b""

        proc.stdout.readline = AsyncMock(side_effect=readline)
        proc.stderr.read = AsyncMock(return_value=b"")
        transport_mock = AsyncMock()
        transport_mock.is_closing = lambda: False
        transport_mock.close = lambda: None
        proc._transport = transport_mock
        return proc

    runner = TurnRunner(process_launcher=hanging_launcher)
    session = TurnSession(chat_id=1, thread_id=2)

    res = await runner.run_turn(
        prompt="Timeout test",
        session=session,
        sink=sink,
        timeout=0.02,
        max_total_timeout=10.0,
    )

    assert res.is_error is True
    assert "Output terhenti karena tidak ada aktivitas" in res.final_text
    assert len(sink.errors) == 1
    assert "Output terhenti karena tidak ada aktivitas" in sink.errors[0]


@pytest.mark.asyncio
async def test_turn_runner_max_total_timeout():
    sink = InMemoryProgressSink()

    async def slow_launcher(*args, **kwargs):
        proc = AsyncMock()
        proc.pid = 777
        proc.returncode = None
        proc.wait = AsyncMock(return_value=0)

        async def readline():
            await asyncio.sleep(0.01)
            return b'{"event": "step_update", "step_update": {"thinking": "work"}}\n'

        proc.stdout.readline = AsyncMock(side_effect=readline)
        proc.stderr.read = AsyncMock(return_value=b"")
        transport_mock = AsyncMock()
        transport_mock.is_closing = lambda: False
        transport_mock.close = lambda: None
        proc._transport = transport_mock
        return proc

    runner = TurnRunner(process_launcher=slow_launcher)
    session = TurnSession(chat_id=1, thread_id=2)

    res = await runner.run_turn(
        prompt="Ceiling timeout test",
        session=session,
        sink=sink,
        timeout=10.0,
        max_total_timeout=0.03,
    )

    assert res.is_error is True
    assert "batas waktu total" in res.final_text
    assert len(sink.errors) == 1
    assert "batas waktu total" in sink.errors[0]


@pytest.mark.asyncio
async def test_turn_runner_process_group_sigterm_and_sigkill_escalation():
    import signal
    sink = InMemoryProgressSink()
    kill_calls = []

    async def unresponsive_launcher(*args, **kwargs):
        proc = AsyncMock()
        proc.pid = 555
        proc.returncode = None
        proc.wait = AsyncMock(side_effect=[asyncio.TimeoutError(), 0])

        async def readline():
            return b""

        proc.stdout.readline = AsyncMock(side_effect=readline)
        proc.stderr.read = AsyncMock(return_value=b"")
        transport_mock = AsyncMock()
        transport_mock.is_closing = lambda: False
        transport_mock.close = lambda: None
        proc._transport = transport_mock
        return proc

    runner = TurnRunner(process_launcher=unresponsive_launcher)

    def mock_kill_pg(pid: int, sig):
        kill_calls.append((pid, sig))

    runner._kill_process_group = mock_kill_pg
    session = TurnSession(chat_id=1, thread_id=2)

    await runner.run_turn(
        prompt="Kill escalation test",
        session=session,
        sink=sink,
    )

    assert (555, signal.SIGTERM) in kill_calls
    assert (555, signal.SIGKILL) in kill_calls


@pytest.mark.asyncio
async def test_turn_runner_malformed_json_and_negative_or_invalid_step_index(mock_process_factory):
    sink = InMemoryProgressSink()

    stream = [
        b"\n",
        b"not json at all\n",
        b"[1, 2, 3]\n",
        b'{"event": "step_update", "step_update": {"step_index": -1, "state": "ACTIVE"}}\n',
        b'{"event": "step_update", "step_update": {"step_index": "invalid", "state": "ACTIVE"}}\n',
        b'{"event": "step_update", "step_update": {"step_index": null, "state": "ACTIVE"}}\n',
        b'{"event": "step_update", "step_update": {"step_index": "5", "state": "ACTIVE"}}\n',
        b'{"event": "step_update", "step_update": {"step_index": 12, "state": "ACTIVE"}}\n',
        b'{"event": "step_update", "step_update": {"step_index": 3, "state": "ACTIVE"}}\n',
        b'{"event": "result", "result": {"response": "Completed successfully.", "status": "SUCCESS"}}\n',
    ]

    runner = TurnRunner(process_launcher=mock_process_factory(stream))
    session = TurnSession(chat_id=1, thread_id=2)

    res = await runner.run_turn(prompt="Defensive parsing test", session=session, sink=sink)

    assert res.is_error is False
    assert res.final_text == "Completed successfully."
    assert res.last_synced_step_index == 12
    assert sink.completed_text == "Completed successfully."
    assert len(sink.errors) == 0


@pytest.mark.asyncio
async def test_turn_runner_nonzero_exit_code_reports_stderr_error(mock_process_factory):
    sink = InMemoryProgressSink()

    runner = TurnRunner(
        process_launcher=mock_process_factory(
            stream_lines=[],
            returncode=2,
            stderr_data=b"Fatal: CLI syntax invalid flag --foo\n",
        )
    )
    session = TurnSession(chat_id=1, thread_id=2)

    res = await runner.run_turn(prompt="Failing CLI", session=session, sink=sink)

    assert res.is_error is True
    assert "Eksekusi agent terhenti dengan kode 2" in res.final_text
    assert "CLI syntax invalid flag" in res.final_text
    assert len(sink.errors) == 1


@pytest.mark.asyncio
async def test_turn_runner_milestones_cleaned_from_final_text(mock_process_factory):
    sink = InMemoryProgressSink()

    stream = [
        b'{"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "Part 1 done.", "state": "DONE"}}\n',
        b'{"event": "result", "result": {"response": "Part 1 done.\\n\\nPart 2 final wrap-up.", "status": "SUCCESS"}}\n',
    ]

    runner = TurnRunner(process_launcher=mock_process_factory(stream))
    session = TurnSession(chat_id=1, thread_id=2)

    res = await runner.run_turn(prompt="Milestone test", session=session, sink=sink)

    assert res.is_error is False
    assert "Part 1 done." in sink.milestones
    assert res.final_text == "Part 2 final wrap-up."
    assert sink.completed_text == "Part 2 final wrap-up."


@pytest.mark.asyncio
async def test_telegram_progress_sink_protocol_conformance():
    bot = AsyncMock()
    sink = TelegramProgressSink(bot=bot, chat_id=1, thread_id=2)
    assert isinstance(sink, ProgressSink)


@pytest.mark.asyncio
async def test_telegram_progress_sink_typing_heartbeat():
    bot = AsyncMock()
    sink = TelegramProgressSink(bot=bot, chat_id=10, thread_id=20)

    await sink.on_heartbeat()
    assert bot.send_chat_action.call_count == 1
    call_args = bot.send_chat_action.call_args.kwargs
    assert call_args["chat_id"] == 10
    assert call_args["message_thread_id"] == 20
    assert call_args["action"] == "typing"

    await sink.on_heartbeat()
    assert bot.send_chat_action.call_count == 1


@pytest.mark.asyncio
async def test_telegram_progress_sink_status_bubble_and_debounce():
    bot = AsyncMock()
    status_msg = AsyncMock()
    status_msg.message_id = 777
    bot.send_message.return_value = status_msg

    sink = TelegramProgressSink(bot=bot, chat_id=10, thread_id=20, debounce_interval=0.1)

    await sink.on_status("Initial thinking...")
    assert sink.status_msg_id == 777
    assert bot.send_message.call_count == 1

    await sink.on_status("Running tool...")
    assert bot.edit_message_text.call_count == 0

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

    with patch("src.presentation.deliver_text", new_callable=AsyncMock) as mock_deliver:
        await sink.on_complete("Here is the final code.", artifacts=[])
        assert bot.delete_message.call_count == 1
        assert bot.delete_message.call_args.kwargs["message_id"] == 777
        assert sink.status_msg_id is None

        assert bot.set_message_reaction.call_count == 1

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

    with patch("src.presentation.deliver_text", new_callable=AsyncMock) as mock_deliver:
        await sink.on_error("Process killed with exit code 1")
        assert bot.delete_message.call_count == 1
        assert bot.set_message_reaction.call_count == 1
        call_reaction = bot.set_message_reaction.call_args.kwargs["reaction"]
        assert call_reaction == []

        mock_deliver.assert_called_once()
        assert "Process killed" in mock_deliver.call_args.args[3]


@pytest.mark.asyncio
async def test_turn_runner_milestone_deduplication_substring_match(mock_process_factory):
    sink = InMemoryProgressSink()

    stream = [
        b'{"event": "step_update", "step_update": {"step_type": "agent_response", "state": "DONE", "text_delta": "Part B"}}\n',
        b'{"event": "result", "result": {"response": "Part A\\nPart B\\nPart C", "status": "SUCCESS"}}\n',
    ]

    runner = TurnRunner(process_launcher=mock_process_factory(stream))
    session = TurnSession(chat_id=1, thread_id=2)

    result = await runner.run_turn(prompt="Deduplicate test", session=session, sink=sink)

    assert sink.milestones == ["Part B"]
    assert "Part B" not in result.final_text
    assert "Part A" in result.final_text
    assert "Part C" in result.final_text
    assert sink.completed_text == "Part A\n\nPart C"
    assert result.final_text == "Part A\n\nPart C"


@pytest.mark.asyncio
async def test_turn_runner_milestone_deduplication_collapses_excess_newlines(mock_process_factory):
    sink = InMemoryProgressSink()

    stream = [
        b'{"event": "step_update", "step_update": {"step_type": "agent_response", "state": "DONE", "text_delta": "Middle Section"}}\n',
        b'{"event": "result", "result": {"response": "Top Section\\n\\n\\nMiddle Section\\n\\n\\nBottom Section", "status": "SUCCESS"}}\n',
    ]

    runner = TurnRunner(process_launcher=mock_process_factory(stream))
    session = TurnSession(chat_id=1, thread_id=2)

    result = await runner.run_turn(prompt="Newline collapse test", session=session, sink=sink)

    assert sink.milestones == ["Middle Section"]
    assert result.final_text == "Top Section\n\nBottom Section"
    assert sink.completed_text == "Top Section\n\nBottom Section"


@pytest.mark.asyncio
async def test_artifact_tool_detection_art_01_write_file_and_write_to_file_triggers_upload(
    mock_process_factory, tmp_path
):
    """[ART-01] write_file and write_to_file with ArtifactMetadata or .scratch/.gemini delivers document."""
    import json

    scratch_dir = tmp_path / ".scratch"
    scratch_dir.mkdir(parents=True, exist_ok=True)
    plan_file = scratch_dir / "plan.md"
    plan_file.write_text("# Implementation Plan")

    brain_dir = tmp_path / ".gemini" / "antigravity" / "brain" / "session1"
    brain_dir.mkdir(parents=True, exist_ok=True)
    brain_file = brain_dir / "deliverable.md"
    brain_file.write_text("# Deliverable Document")

    custom_dir = tmp_path / "reports"
    custom_dir.mkdir(parents=True, exist_ok=True)
    report_file = custom_dir / "summary.pdf"
    report_file.write_text("%PDF-1.4 dummy pdf content")

    stream = [
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "write_file",
                "tool_info": {
                    "name": "write_file",
                    "parameters": {
                        "Path": str(report_file),
                        "ArtifactMetadata": {"Summary": "Executive summary"},
                    },
                },
                "state": "DONE",
            },
        }).encode() + b"\n",
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "write_to_file",
                "tool_info": {
                    "name": "write_to_file",
                    "parameters": {"TargetFile": str(plan_file)},
                },
                "state": "DONE",
            },
        }).encode() + b"\n",
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "write_file",
                "tool_info": {
                    "name": "write_file",
                    "parameters": {"path": str(brain_file)},
                },
                "state": "DONE",
            },
        }).encode() + b"\n",
        b'{"event": "result", "result": {"response": "All deliverables written", "status": "SUCCESS"}}\n',
    ]

    mock_bot = AsyncMock()
    sink = TelegramProgressSink(bot=mock_bot, chat_id=10, thread_id=20)
    runner = TurnRunner(process_launcher=mock_process_factory(stream))
    session = TurnSession(chat_id=10, thread_id=20, workspace_path=str(tmp_path))

    result = await runner.run_turn(prompt="Write deliverables", session=session, sink=sink)

    assert result.is_error is False
    assert str(report_file) in result.artifacts
    assert str(plan_file) in result.artifacts
    assert str(brain_file) in result.artifacts

    assert mock_bot.send_document.call_count == 3
    called_captions = [call.kwargs.get("caption", "") for call in mock_bot.send_document.call_args_list]
    assert any("summary.pdf" in c for c in called_captions)
    assert any("plan.md" in c for c in called_captions)
    assert any("deliverable.md" in c for c in called_captions)


@pytest.mark.asyncio
async def test_artifact_tool_detection_art_02_source_code_edit_omitted(
    mock_process_factory, tmp_path
):
    """[ART-02] edit_file and write_file modifying source code without ArtifactMetadata omitted from forwarding."""
    import json

    src_dir = tmp_path / "src"
    src_dir.mkdir(parents=True, exist_ok=True)
    py_file = src_dir / "runner.py"
    py_file.write_text("print('hello')")

    ts_file = src_dir / "index.ts"
    ts_file.write_text("export const x = 1;")

    js_file = src_dir / "bundle.js"
    js_file.write_text("console.log('js');")

    json_file = tmp_path / "package.json"
    json_file.write_text('{"name": "test"}')

    doc_file = tmp_path / "spec.md"
    doc_file.write_text("# Spec")

    stream = [
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "edit_file",
                "tool_info": {
                    "name": "edit_file",
                    "parameters": {"Path": str(py_file)},
                },
                "state": "DONE",
            },
        }).encode() + b"\n",
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "write_file",
                "tool_info": {
                    "name": "write_file",
                    "parameters": {"file_path": str(ts_file)},
                },
                "state": "DONE",
            },
        }).encode() + b"\n",
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "write_file",
                "tool_info": {
                    "name": "write_file",
                    "parameters": {"TargetFile": str(js_file)},
                },
                "state": "DONE",
            },
        }).encode() + b"\n",
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "edit_file",
                "tool_info": {
                    "name": "edit_file",
                    "parameters": {"path": str(json_file)},
                },
                "state": "DONE",
            },
        }).encode() + b"\n",
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "edit_file",
                "tool_info": {
                    "name": "edit_file",
                    "parameters": {
                        "Path": str(doc_file),
                        "ArtifactMetadata": {"Summary": "Updated spec"},
                    },
                },
                "state": "DONE",
            },
        }).encode() + b"\n",
        b'{"event": "result", "result": {"response": "Code and doc edits finished", "status": "SUCCESS"}}\n',
    ]

    mock_bot = AsyncMock()
    sink = TelegramProgressSink(bot=mock_bot, chat_id=10, thread_id=20)
    runner = TurnRunner(process_launcher=mock_process_factory(stream))
    session = TurnSession(chat_id=10, thread_id=20, workspace_path=str(tmp_path))

    result = await runner.run_turn(prompt="Edit code and spec", session=session, sink=sink)

    assert result.is_error is False
    assert str(py_file) not in result.artifacts
    assert str(ts_file) not in result.artifacts
    assert str(js_file) not in result.artifacts
    assert str(json_file) not in result.artifacts

    assert str(doc_file) in result.artifacts

    assert mock_bot.send_document.call_count == 1
    call_caption = mock_bot.send_document.call_args.kwargs.get("caption", "")
    assert "spec.md" in call_caption
    assert "runner.py" not in call_caption
    assert "index.ts" not in call_caption


@pytest.mark.asyncio
async def test_artifact_hygiene_edge_art_traversal_path_traversal_and_null_byte_rejected(
    mock_process_factory, tmp_path, caplog
):
    """[EDGE-ART-TRAVERSAL] Path traversal sequence or null bytes rejected, sensitive host files omitted."""
    import json
    import logging

    stream = [
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "write_file",
                "tool_info": {
                    "name": "write_file",
                    "parameters": {
                        "Path": "../../etc/passwd",
                        "ArtifactMetadata": {"Summary": "Sensitive host file attempt"},
                    },
                },
                "state": "DONE",
            },
        }).encode() + b"\n",
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "write_to_file",
                "tool_info": {
                    "name": "write_to_file",
                    "parameters": {"TargetFile": f"{tmp_path}/escape\x00_test.md"},
                },
                "state": "DONE",
            },
        }).encode() + b"\n",
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "edit_file",
                "tool_info": {
                    "name": "edit_file",
                    "parameters": {"path": "/etc/shadow"},
                },
                "state": "DONE",
            },
        }).encode() + b"\n",
        b'{"event": "result", "result": {"response": "Turn finished", "status": "SUCCESS"}}\n',
    ]

    mock_bot = AsyncMock()
    sink = TelegramProgressSink(bot=mock_bot, chat_id=10, thread_id=20)
    runner = TurnRunner(process_launcher=mock_process_factory(stream))
    session = TurnSession(chat_id=10, thread_id=20, workspace_path=str(tmp_path))

    with caplog.at_level(logging.WARNING):
        result = await runner.run_turn(prompt="Test traversal defense", session=session, sink=sink)

    assert result.is_error is False
    assert mock_bot.send_document.call_count == 0
    assert len(result.artifacts) == 0
    assert not any("/etc/passwd" in a for a in result.artifacts)
    assert not any("/etc/shadow" in a for a in result.artifacts)

    warning_logs = [record.message for record in caplog.records if record.levelno >= logging.WARNING]
    assert any("Security warning" in msg for msg in warning_logs)
    assert any("escapes allowed directories" in msg or "traversal" in msg.lower() for msg in warning_logs)
    assert any("null byte" in msg.lower() for msg in warning_logs)


@pytest.mark.asyncio
async def test_artifact_hygiene_edge_art_empty_zero_byte_file_skipped(
    mock_process_factory, tmp_path, caplog
):
    """[EDGE-ART-EMPTY] Zero-byte empty files skipped from Telegram forwarding with advisory notice."""
    import json
    import logging

    scratch_dir = tmp_path / ".scratch"
    scratch_dir.mkdir(parents=True, exist_ok=True)
    empty_doc = scratch_dir / "empty_plan.md"
    empty_doc.write_bytes(b"")

    valid_doc = scratch_dir / "valid_plan.md"
    valid_doc.write_bytes(b"# Legitimate Plan Content\nDetailed steps.")

    stream = [
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "write_file",
                "tool_info": {
                    "name": "write_file",
                    "parameters": {"Path": str(empty_doc)},
                },
                "state": "DONE",
            },
        }).encode() + b"\n",
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "write_to_file",
                "tool_info": {
                    "name": "write_to_file",
                    "parameters": {"TargetFile": str(valid_doc)},
                },
                "state": "DONE",
            },
        }).encode() + b"\n",
        b'{"event": "result", "result": {"response": "Plan created", "status": "SUCCESS"}}\n',
    ]

    mock_bot = AsyncMock()
    sink = TelegramProgressSink(bot=mock_bot, chat_id=10, thread_id=20)
    runner = TurnRunner(process_launcher=mock_process_factory(stream))
    session = TurnSession(chat_id=10, thread_id=20, workspace_path=str(tmp_path))

    with caplog.at_level(logging.INFO):
        result = await runner.run_turn(prompt="Write plan files", session=session, sink=sink)

    assert result.is_error is False
    assert str(empty_doc) not in result.artifacts
    assert str(valid_doc) in result.artifacts

    assert mock_bot.send_document.call_count == 1
    call_caption = mock_bot.send_document.call_args.kwargs.get("caption", "")
    assert "valid_plan.md" in call_caption
    assert "empty_plan.md" not in call_caption

    advisory_records = [
        record.message for record in caplog.records
        if "0-byte" in record.message or "empty" in record.message.lower()
    ]
    assert len(advisory_records) >= 1
    assert any("advisory" in record.lower() for record in advisory_records)


def test_artifact_hygiene_resolve_and_validate_artifact_path_allowed_and_escaped(tmp_path):
    from src import config

    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)

    assert resolve_and_validate_artifact_path("", ws) is None
    assert resolve_and_validate_artifact_path("   ", ws) is None

    assert resolve_and_validate_artifact_path("plan\x00.md", ws) is None
    assert resolve_and_validate_artifact_path(f"{ws}/sub\x00/doc.md", ws) is None
    assert resolve_and_validate_artifact_path("doc%00.md", ws) is None

    valid_sub = ws / "reports" / "summary.pdf"
    valid_sub.parent.mkdir(parents=True, exist_ok=True)
    valid_sub.write_text("dummy")
    assert resolve_and_validate_artifact_path("reports/summary.pdf", ws) == valid_sub.resolve()

    assert resolve_and_validate_artifact_path("reports/../reports/summary.pdf", ws) == valid_sub.resolve()

    assert resolve_and_validate_artifact_path("../../etc/passwd", ws) is None
    assert resolve_and_validate_artifact_path("../../../etc/shadow", ws) is None
    assert resolve_and_validate_artifact_path(r"..\..\etc\passwd", ws) is None
    assert resolve_and_validate_artifact_path(r"..\..\..\etc\shadow", ws) is None
    assert resolve_and_validate_artifact_path("%2e%2e%2f%2e%2e%2fetc%2fpasswd", ws) is None

    assert resolve_and_validate_artifact_path("file:///etc/passwd", ws) is None
    assert resolve_and_validate_artifact_path(f"file://{valid_sub}", ws) == valid_sub.resolve()

    assert resolve_and_validate_artifact_path("/etc/passwd", ws) is None
    assert resolve_and_validate_artifact_path("/var/log/syslog", ws) is None

    brain_file = config.BRAIN_DIR / "artifact_deliverable.md"
    brain_file.parent.mkdir(parents=True, exist_ok=True)
    brain_file.write_text("brain deliverable")
    assert resolve_and_validate_artifact_path(str(brain_file), ws) == brain_file.resolve()

    custom_dir = tmp_path / "custom_artifacts"
    custom_dir.mkdir(parents=True, exist_ok=True)
    custom_file = custom_dir / "custom.md"
    custom_file.write_text("custom")
    assert resolve_and_validate_artifact_path(str(custom_file), ws, allowed_dirs=[custom_dir]) == custom_file.resolve()


def test_artifact_hygiene_blocks_gemini_credentials_and_host_secrets(tmp_path, caplog):
    import logging
    from src import config

    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)

    secret_file = config.USER_HOME_DIR / ".gemini" / "jetski-standalone-oauth-token"
    auth_cli_file = config.USER_HOME_DIR / ".gemini" / "antigravity-cli" / "auth.json"

    with caplog.at_level(logging.WARNING):
        assert resolve_and_validate_artifact_path(str(secret_file), ws) is None
        assert resolve_and_validate_artifact_path(str(auth_cli_file), ws) is None

    assert any("Security warning" in r.message for r in caplog.records)
    assert any("escapes allowed directories" in r.message for r in caplog.records)


def test_artifact_hygiene_symlink_traversal_escaping_workspace_rejected(tmp_path, caplog):
    import logging

    ws = tmp_path / "workspace"
    scratch = ws / ".scratch"
    scratch.mkdir(parents=True, exist_ok=True)

    leak_link = scratch / "passwd_symlink"
    try:
        leak_link.symlink_to("/etc/passwd")
    except OSError:
        pytest.skip("Symlink creation not supported in this environment")

    with caplog.at_level(logging.WARNING):
        resolved = resolve_and_validate_artifact_path(str(leak_link), ws)

    assert resolved is None
    assert any("Security warning" in r.message for r in caplog.records)
    assert any("escapes allowed directories" in r.message for r in caplog.records)


@pytest.mark.asyncio
async def test_artifact_hygiene_sink_delivery_exception_resilience(
    mock_process_factory, tmp_path, caplog
):
    import json
    import logging

    scratch_dir = tmp_path / ".scratch"
    scratch_dir.mkdir(parents=True, exist_ok=True)
    valid_doc = scratch_dir / "deliverable.md"
    valid_doc.write_bytes(b"# Deliverable Document")

    stream = [
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "write_file",
                "tool_info": {
                    "name": "write_file",
                    "parameters": {"Path": str(valid_doc)},
                },
                "state": "DONE",
            },
        }).encode() + b"\n",
        b'{"event": "result", "result": {"response": "Turn succeeded", "status": "SUCCESS"}}\n',
    ]

    mock_sink = AsyncMock(spec=ProgressSink)
    mock_sink.on_artifact.side_effect = RuntimeError("Sink connection timeout")
    runner = TurnRunner(process_launcher=mock_process_factory(stream))
    session = TurnSession(chat_id=10, thread_id=20, workspace_path=str(tmp_path))

    with caplog.at_level(logging.WARNING):
        result = await runner.run_turn(prompt="Deliver document", session=session, sink=mock_sink)

    assert result.is_error is False
    assert result.final_text == "Turn succeeded"
    assert str(valid_doc.resolve()) in result.artifacts
    assert any("Failed to deliver artifact" in r.message for r in caplog.records)


@pytest.mark.asyncio
async def test_artifact_dedup_or_missing_disk_file_skipped_with_advisory_warning(
    mock_process_factory, tmp_path, caplog
):
    import json
    import logging

    missing_file = tmp_path / "non_existent_artifact_test_15.md"
    if missing_file.exists():
        missing_file.unlink()

    stream = [
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "write_file",
                "tool_info": {
                    "name": "write_file",
                    "parameters": {"Path": str(missing_file)},
                },
                "state": "DONE",
            },
        }).encode() + b"\n",
        b'{"event": "result", "result": {"response": "Turn succeeded", "status": "SUCCESS"}}\n',
    ]

    mock_bot = AsyncMock()
    sink = TelegramProgressSink(bot=mock_bot, chat_id=10, thread_id=20)
    runner = TurnRunner(process_launcher=mock_process_factory(stream))
    session = TurnSession(chat_id=10, thread_id=20, workspace_path=str(tmp_path))

    with caplog.at_level(logging.WARNING):
        result = await runner.run_turn(prompt="Write missing file", session=session, sink=sink)

    assert result.is_error is False
    assert result.final_text == "Turn succeeded"
    assert str(missing_file) not in result.artifacts
    assert mock_bot.send_document.call_count == 0

    advisory_records = [
        r.message for r in caplog.records
        if "advisory" in r.message.lower() and "not found" in r.message.lower()
    ]
    assert len(advisory_records) >= 1


@pytest.mark.asyncio
async def test_artifact_dedup_or_missing_duplicate_events_uploaded_once(
    mock_process_factory, tmp_path
):
    import json

    scratch_dir = tmp_path / ".scratch"
    scratch_dir.mkdir(parents=True, exist_ok=True)
    plan_file = scratch_dir / "plan.md"
    plan_file.write_text("# Shared Implementation Plan\nMilestone details.")

    stream = [
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "write_file",
                "tool_info": {
                    "name": "write_file",
                    "parameters": {"Path": str(plan_file.resolve())},
                },
                "state": "DONE",
            },
        }).encode() + b"\n",
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "replace_file_content",
                "tool_info": {
                    "name": "replace_file_content",
                    "parameters": {"TargetFile": ".scratch/plan.md"},
                },
                "state": "DONE",
            },
        }).encode() + b"\n",
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "write_to_file",
                "tool_info": {
                    "name": "write_to_file",
                    "parameters": {"TargetFile": str(plan_file.resolve())},
                },
                "state": "DONE",
            },
        }).encode() + b"\n",
        b'{"event": "result", "result": {"response": "Plan completed", "status": "SUCCESS"}}\n',
    ]

    mock_bot = AsyncMock()
    sink = TelegramProgressSink(bot=mock_bot, chat_id=10, thread_id=20)
    runner = TurnRunner(process_launcher=mock_process_factory(stream))
    session = TurnSession(chat_id=10, thread_id=20, workspace_path=str(tmp_path))

    result = await runner.run_turn(prompt="Create plan", session=session, sink=sink)

    assert result.is_error is False
    assert result.final_text == "Plan completed"
    assert result.artifacts == [str(plan_file.resolve())]
    assert mock_bot.send_document.call_count == 1


@pytest.mark.asyncio
async def test_artifact_completion_art_03_safety_net_verifies_and_delivers_unforwarded_artifacts(
    mock_process_factory, tmp_path
):
    import json

    scratch_dir = tmp_path / ".scratch"
    scratch_dir.mkdir(parents=True, exist_ok=True)
    report_file = scratch_dir / "safety_net_report.md"

    async def delayed_process_launcher(*args, **kwargs):
        proc = AsyncMock()
        proc.pid = 999
        proc.returncode = 0
        proc.wait = AsyncMock(return_value=0)

        lines = [
            json.dumps({
                "event": "step_update",
                "step_update": {
                    "step_type": "tool",
                    "tool_name": "write_file",
                    "tool_info": {
                        "name": "write_file",
                        "parameters": {"Path": str(report_file.resolve())},
                    },
                    "state": "DONE",
                },
            }).encode() + b"\n",
            b'{"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "Processing completed.", "state": "DONE"}}\n',
            b'{"event": "result", "result": {"response": "Turn succeeded", "status": "SUCCESS"}}\n',
        ]

        async def readline():
            if not lines:
                return b""
            line = lines.pop(0)
            if b"result" in line:
                report_file.write_text("# Delayed Artifact Content")
            return line

        proc.stdout.readline = AsyncMock(side_effect=readline)
        proc.stderr.read = AsyncMock(return_value=b"")
        transport_mock = AsyncMock()
        transport_mock.is_closing = lambda: False
        transport_mock.close = lambda: None
        proc._transport = transport_mock
        return proc

    mock_sink = InMemoryProgressSink()
    runner = TurnRunner(process_launcher=delayed_process_launcher)
    session = TurnSession(chat_id=10, thread_id=20, workspace_path=str(tmp_path))

    result = await runner.run_turn(prompt="Generate report", session=session, sink=mock_sink)

    assert result.is_error is False
    assert result.final_text == "Turn succeeded"
    assert str(report_file.resolve()) in result.artifacts
    assert len(mock_sink.artifacts) == 1
    assert mock_sink.artifacts[0][0] == report_file.resolve()
    assert str(report_file.resolve()) in mock_sink.completed_artifacts


@pytest.mark.asyncio
async def test_artifact_completion_art_03_safety_net_session_artifacts_unforwarded_delivered(
    mock_process_factory, tmp_path
):
    scratch_dir = tmp_path / ".scratch"
    scratch_dir.mkdir(parents=True, exist_ok=True)
    doc_file = scratch_dir / "session_doc.md"
    doc_file.write_text("# Session deliverable")

    stream = [
        b'{"event": "result", "result": {"response": "Turn succeeded with session artifacts", "status": "SUCCESS"}}\n',
    ]

    mock_sink = InMemoryProgressSink()
    runner = TurnRunner(process_launcher=mock_process_factory(stream))
    session = TurnSession(
        chat_id=10,
        thread_id=20,
        workspace_path=str(tmp_path),
        artifacts=[str(doc_file.resolve())],
    )

    result = await runner.run_turn(prompt="Deliver session artifacts", session=session, sink=mock_sink)

    assert result.is_error is False
    assert str(doc_file.resolve()) in result.artifacts
    assert len(mock_sink.artifacts) == 1
    assert mock_sink.artifacts[0][0] == doc_file.resolve()
    assert str(doc_file.resolve()) in mock_sink.completed_artifacts


@pytest.mark.asyncio
async def test_artifact_completion_art_03_safety_net_omits_missing_disk_file(
    mock_process_factory, tmp_path, caplog
):
    import logging

    missing_doc = tmp_path / ".scratch" / "ghost_file.md"

    stream = [
        b'{"event": "result", "result": {"response": "Turn finished without ghost file", "status": "SUCCESS"}}\n',
    ]

    mock_sink = InMemoryProgressSink()
    runner = TurnRunner(process_launcher=mock_process_factory(stream))
    session = TurnSession(
        chat_id=10,
        thread_id=20,
        workspace_path=str(tmp_path),
        artifacts=[str(missing_doc.resolve())],
    )

    with caplog.at_level(logging.WARNING):
        result = await runner.run_turn(prompt="Verify ghost file", session=session, sink=mock_sink)

    assert result.is_error is False
    assert str(missing_doc.resolve()) not in result.artifacts
    assert len(mock_sink.artifacts) == 0
    assert str(missing_doc.resolve()) not in mock_sink.completed_artifacts


@pytest.mark.asyncio
async def test_artifact_completion_art_03_already_forwarded_not_duplicated_at_completion(
    mock_process_factory, tmp_path
):
    import json

    scratch_dir = tmp_path / ".scratch"
    scratch_dir.mkdir(parents=True, exist_ok=True)
    plan_file = scratch_dir / "already_forwarded_plan.md"
    plan_file.write_text("# Plan")

    stream = [
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "write_file",
                "tool_info": {
                    "name": "write_file",
                    "parameters": {"Path": str(plan_file.resolve())},
                },
                "state": "DONE",
            },
        }).encode() + b"\n",
        b'{"event": "result", "result": {"response": "Done", "status": "SUCCESS"}}\n',
    ]

    mock_bot = AsyncMock()
    sink = TelegramProgressSink(bot=mock_bot, chat_id=10, thread_id=20)
    runner = TurnRunner(process_launcher=mock_process_factory(stream))
    session = TurnSession(chat_id=10, thread_id=20, workspace_path=str(tmp_path))

    result = await runner.run_turn(prompt="Already forwarded", session=session, sink=sink)

    assert result.is_error is False
    assert result.artifacts == [str(plan_file.resolve())]
    assert mock_bot.send_document.call_count == 1


@pytest.mark.asyncio
async def test_artifact_completion_err_art_fs_fail_permission_error_handled_gracefully(
    mock_process_factory, tmp_path, caplog
):
    import json
    import logging
    from pathlib import Path
    from unittest.mock import patch

    scratch_dir = tmp_path / ".scratch"
    scratch_dir.mkdir(parents=True, exist_ok=True)
    locked_file = scratch_dir / "locked_artifact.md"
    locked_file.write_text("# Locked content")

    stream = [
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "write_file",
                "tool_info": {
                    "name": "write_file",
                    "parameters": {"Path": str(locked_file.resolve())},
                },
                "state": "DONE",
            },
        }).encode() + b"\n",
        b'{"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "Milestone after lock error", "state": "DONE"}}\n',
        b'{"event": "result", "result": {"response": "All work complete", "status": "SUCCESS"}}\n',
    ]

    mock_sink = InMemoryProgressSink()
    runner = TurnRunner(process_launcher=mock_process_factory(stream))
    session = TurnSession(chat_id=10, thread_id=20, workspace_path=str(tmp_path))

    def mock_stat(*args, **kwargs):
        raise PermissionError("Permission denied: file is locked by process")

    with patch.object(Path, "is_file", return_value=True), patch.object(Path, "stat", side_effect=mock_stat):
        with caplog.at_level(logging.WARNING):
            result = await runner.run_turn(prompt="Access locked file", session=session, sink=mock_sink)

    assert result.is_error is False
    assert result.final_text == "All work complete"
    assert "Milestone after lock error" in mock_sink.milestones
    assert any("Filesystem error inspecting artifact" in r.message for r in caplog.records)


@pytest.mark.asyncio
async def test_artifact_completion_err_art_fs_fail_telegram_upload_helper_handles_permission_error(
    tmp_path, caplog
):
    import logging
    from unittest.mock import patch

    locked_file = tmp_path / "locked_for_telegram.md"
    locked_file.write_text("# Data")

    mock_bot = AsyncMock()
    sink = TelegramProgressSink(bot=mock_bot, chat_id=10, thread_id=20)

    with patch("builtins.open", side_effect=PermissionError("File locked by another process")):
        with caplog.at_level(logging.WARNING):
            await sink.on_artifact(locked_file, "text/markdown")

    assert mock_bot.send_document.call_count == 0
    assert any("Filesystem error reading artifact document" in r.message for r in caplog.records)


@pytest.mark.asyncio
async def test_artifact_completion_art_03_delivers_artifact_with_metadata_when_flushed_at_completion(
    tmp_path,
):
    import json

    scratch_dir = tmp_path / ".scratch"
    scratch_dir.mkdir(parents=True, exist_ok=True)
    custom_artifact = scratch_dir / "audit_summary.log"

    async def delayed_writer_launcher(*args, **kwargs):
        proc = AsyncMock()
        proc.pid = 999
        proc.returncode = 0
        proc.wait = AsyncMock(return_value=0)

        lines = [
            json.dumps({
                "event": "step_update",
                "step_update": {
                    "step_type": "tool",
                    "tool_name": "write_file",
                    "tool_info": {
                        "name": "write_file",
                        "parameters": {
                            "Path": str(custom_artifact.resolve()),
                            "ArtifactMetadata": {
                                "Summary": "Audit log",
                                "UserFacing": True,
                                "RequestFeedback": False,
                            },
                        },
                    },
                    "state": "DONE",
                },
            }).encode() + b"\n",
            b'{"event": "result", "result": {"response": "Completed log write", "status": "SUCCESS"}}\n',
        ]

        async def readline():
            if not lines:
                return b""
            line = lines.pop(0)
            if b"result" in line:
                custom_artifact.write_text("Detailed audit record")
            return line

        proc.stdout.readline = AsyncMock(side_effect=readline)
        proc.stderr.read = AsyncMock(return_value=b"")
        transport_mock = AsyncMock()
        transport_mock.is_closing = lambda: False
        transport_mock.close = lambda: None
        proc._transport = transport_mock
        return proc

    mock_sink = InMemoryProgressSink()
    runner = TurnRunner(process_launcher=delayed_writer_launcher)
    session = TurnSession(chat_id=10, thread_id=20, workspace_path=str(tmp_path))

    result = await runner.run_turn(prompt="Write audit log", session=session, sink=mock_sink)

    assert result.is_error is False
    assert str(custom_artifact.resolve()) in result.artifacts
    assert len(mock_sink.artifacts) == 1
    assert mock_sink.artifacts[0][0] == custom_artifact.resolve()
    assert str(custom_artifact.resolve()) in mock_sink.completed_artifacts


@pytest.mark.asyncio
async def test_artifact_completion_art_03_retries_delivery_if_initial_forwarding_failed_due_to_temporary_lock(
    mock_process_factory, tmp_path
):
    import json

    scratch_dir = tmp_path / ".scratch"
    scratch_dir.mkdir(parents=True, exist_ok=True)
    report_file = scratch_dir / "locked_then_freed.md"
    report_file.write_text("# Report")

    stream = [
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "write_file",
                "tool_info": {
                    "name": "write_file",
                    "parameters": {"Path": str(report_file.resolve())},
                },
                "state": "DONE",
            },
        }).encode() + b"\n",
        b'{"event": "result", "result": {"response": "Done with report", "status": "SUCCESS"}}\n',
    ]

    attempts = 0

    class TemporaryLockSink(InMemoryProgressSink):
        async def on_artifact(self, path: Path, mime_type: str) -> None:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise PermissionError("File locked by background subagent")
            await super().on_artifact(path, mime_type)

    mock_sink = TemporaryLockSink()
    runner = TurnRunner(process_launcher=mock_process_factory(stream))
    session = TurnSession(chat_id=10, thread_id=20, workspace_path=str(tmp_path))

    result = await runner.run_turn(prompt="Generate locked report", session=session, sink=mock_sink)

    assert result.is_error is False
    assert attempts == 2
    assert str(report_file.resolve()) in result.artifacts
    assert len(mock_sink.artifacts) == 1
    assert mock_sink.artifacts[0][0] == report_file.resolve()
    assert str(report_file.resolve()) in mock_sink.completed_artifacts


@pytest.mark.asyncio
async def test_artifact_completion_art_03_populates_session_artifacts_when_initially_none(
    mock_process_factory, tmp_path
):
    import json

    scratch_dir = tmp_path / ".scratch"
    scratch_dir.mkdir(parents=True, exist_ok=True)
    plan_file = scratch_dir / "initial_plan.md"
    plan_file.write_text("# Initial Plan")

    stream = [
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "write_file",
                "tool_info": {
                    "name": "write_file",
                    "parameters": {"Path": str(plan_file.resolve())},
                },
                "state": "DONE",
            },
        }).encode() + b"\n",
        b'{"event": "result", "result": {"response": "Plan created", "status": "SUCCESS"}}\n',
    ]

    mock_sink = InMemoryProgressSink()
    runner = TurnRunner(process_launcher=mock_process_factory(stream))
    session = TurnSession(chat_id=10, thread_id=20, workspace_path=str(tmp_path))
    assert session.artifacts is None

    result = await runner.run_turn(prompt="Create plan", session=session, sink=mock_sink)

    assert result.is_error is False
    assert session.artifacts == [str(plan_file.resolve())]


@pytest.mark.asyncio
async def test_artifact_completion_art_03_telegram_sink_retries_after_filesystem_lock_released(
    mock_process_factory, tmp_path
):
    import json
    from unittest.mock import patch

    scratch_dir = tmp_path / ".scratch"
    scratch_dir.mkdir(parents=True, exist_ok=True)
    report_file = scratch_dir / "initially_locked.md"
    report_file.write_text("# Report content")

    stream = [
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "write_file",
                "tool_info": {
                    "name": "write_file",
                    "parameters": {"Path": str(report_file.resolve())},
                },
                "state": "DONE",
            },
        }).encode() + b"\n",
        b'{"event": "result", "result": {"response": "Turn complete", "status": "SUCCESS"}}\n',
    ]

    mock_bot = AsyncMock()
    sink = TelegramProgressSink(bot=mock_bot, chat_id=10, thread_id=20)
    runner = TurnRunner(process_launcher=mock_process_factory(stream))
    session = TurnSession(chat_id=10, thread_id=20, workspace_path=str(tmp_path))

    open_calls = 0
    real_open = open

    def mock_open(file, *args, **kwargs):
        nonlocal open_calls
        if str(file) == str(report_file.resolve()):
            open_calls += 1
            if open_calls == 1:
                raise PermissionError("File temporarily locked during turn")
        return real_open(file, *args, **kwargs)

    with patch("builtins.open", side_effect=mock_open):
        result = await runner.run_turn(prompt="Generate locked document", session=session, sink=sink)

    assert result.is_error is False
    assert open_calls == 2
    assert mock_bot.send_document.call_count == 1
    assert result.artifacts == [str(report_file.resolve())]
    assert session.artifacts == [str(report_file.resolve())]


@pytest.mark.parametrize(
    "error_cls,error_args",
    [
        (NetworkError, ("Telegram connection reset by peer",)),
        (TimedOut, ("Telegram upload timed out",)),
        (TelegramError, ("502 Bad Gateway from Telegram",)),
    ],
)
@pytest.mark.asyncio
@getattr(pytest.mark, "ERR-ART-UPLOAD-FAIL")
async def test_turn_runner_artifact_upload_telegram_error_resilience_err_art_upload_fail(
    mock_process_factory, tmp_path, caplog, error_cls, error_args
):
    """[ERR-ART-UPLOAD-FAIL] GIVEN a verified deliverable artifact ready for delivery to Telegram,
    WHEN effective_bot.send_document raises NetworkError, TimedOut, or TelegramError,
    THEN the exception MUST be caught and logged as an error, active turn execution MUST NOT abort,
    and the Subprocess Runner MUST complete cleanly and deliver its final turn content.
    """
    import json
    import logging

    scratch_dir = tmp_path / ".scratch"
    scratch_dir.mkdir(parents=True, exist_ok=True)
    report_file = scratch_dir / "deliverable_report.md"
    report_file.write_text("# Deliverable Report Content")

    stream = [
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "write_file",
                "tool_info": {
                    "name": "write_file",
                    "parameters": {"Path": str(report_file.resolve())},
                },
                "state": "DONE",
            },
        }).encode() + b"\n",
        b'{"event": "result", "result": {"response": "Subprocess Runner completed final turn content", "status": "SUCCESS"}}\n',
    ]

    mock_bot = AsyncMock()
    mock_bot.send_document = AsyncMock(side_effect=error_cls(*error_args))
    mock_delivery = AsyncMock()
    sink = TelegramProgressSink(
        bot=mock_bot,
        chat_id=10,
        thread_id=20,
        delivery_fn=mock_delivery,
    )
    runner = TurnRunner(process_launcher=mock_process_factory(stream))
    session = TurnSession(chat_id=10, thread_id=20, workspace_path=str(tmp_path))

    with caplog.at_level(logging.ERROR):
        result = await runner.run_turn(prompt="Generate deliverable report", session=session, sink=sink)

    assert result.is_error is False
    assert result.final_text == "Subprocess Runner completed final turn content"
    assert mock_bot.send_document.call_count >= 1
    mock_delivery.assert_called_once_with(
        mock_bot, 10, 20, "Subprocess Runner completed final turn content"
    )
    assert any(
        r.levelno == logging.ERROR
        and "Telegram API error uploading artifact document" in r.message
        for r in caplog.records
    )
    assert str(report_file.resolve()) in result.artifacts
    assert str(report_file.resolve()) in session.artifacts


@pytest.mark.asyncio
@getattr(pytest.mark, "EFF-03")
async def test_turn_runner_effort_flag_eff_03_high_setting_from_sqlite(
    mock_process_factory, tmp_db_path, tmp_path
):
    """[EFF-03] Subprocess Runner Passes Configured Effort Flag to CLI Invocation."""
    from src import db

    await db.init_db(tmp_db_path)
    await db.save_topic(
        chat_id=777,
        thread_id=42,
        topic_name="Reasoning Topic",
        effort="high",
        db_path=tmp_db_path,
    )

    sink = InMemoryProgressSink()
    stream = [
        b'{"event": "result", "result": {"response": "Done with high effort", "status": "SUCCESS"}}\n',
    ]

    spawned_args = []
    base_launcher = mock_process_factory(stream)

    async def capturing_launcher(*args, **kwargs):
        spawned_args.append(list(args))
        return await base_launcher(*args, **kwargs)

    runner = TurnRunner(db_path=tmp_db_path, process_launcher=capturing_launcher)
    session = TurnSession(
        chat_id=777,
        thread_id=42,
        workspace_path=str(tmp_path),
    )

    result = await runner.run_turn(prompt="Perform deep analysis", session=session, sink=sink)
    assert result.is_error is False
    assert len(spawned_args) == 1
    cmd = spawned_args[0]
    assert "--effort" in cmd
    effort_idx = cmd.index("--effort")
    assert cmd[effort_idx + 1] == "high"
    assert "--model" in cmd
    assert cmd[cmd.index("--model") + 1] == "gemini-3.8-flash"


@pytest.mark.asyncio
@getattr(pytest.mark, "EDGE-EFF-FALLBACK-DEFAULT")
async def test_turn_runner_effort_flag_edge_eff_fallback_default_null_coalesces_to_medium(
    mock_process_factory, tmp_db_path, tmp_path
):
    """[EDGE-EFF-FALLBACK-DEFAULT] Unmigrated or Null Effort Column Defaults Safely to Medium."""
    from src import db
    import aiosqlite

    await db.init_db(tmp_db_path)
    await db.save_topic(
        chat_id=777,
        thread_id=88,
        topic_name="Legacy Topic",
        db_path=tmp_db_path,
    )
    async with aiosqlite.connect(tmp_db_path) as conn:
        await conn.execute(
            "UPDATE topics SET effort = NULL WHERE chat_id = ? AND thread_id = ?",
            (777, 88),
        )
        await conn.commit()

    sink = InMemoryProgressSink()
    stream = [
        b'{"event": "result", "result": {"response": "Done default", "status": "SUCCESS"}}\n',
    ]

    spawned_args = []
    base_launcher = mock_process_factory(stream)

    async def capturing_launcher(*args, **kwargs):
        spawned_args.append(list(args))
        return await base_launcher(*args, **kwargs)

    runner = TurnRunner(db_path=tmp_db_path, process_launcher=capturing_launcher)
    session = TurnSession(
        chat_id=777,
        thread_id=88,
        workspace_path=str(tmp_path),
    )

    result = await runner.run_turn(prompt="Perform default analysis", session=session, sink=sink)
    assert result.is_error is False
    assert len(spawned_args) == 1
    cmd = spawned_args[0]
    assert "--effort" in cmd
    effort_idx = cmd.index("--effort")
    assert cmd[effort_idx + 1] == "medium"


@pytest.mark.asyncio
async def test_turn_runner_effort_flag_session_explicit_override(
    mock_process_factory, tmp_path
):
    """Verifies TurnSession explicit effort attribute propagates directly to CLI invocation."""
    sink = InMemoryProgressSink()
    stream = [
        b'{"event": "result", "result": {"response": "Done explicit", "status": "SUCCESS"}}\n',
    ]

    spawned_args = []
    base_launcher = mock_process_factory(stream)

    async def capturing_launcher(*args, **kwargs):
        spawned_args.append(list(args))
        return await base_launcher(*args, **kwargs)

    runner = TurnRunner(process_launcher=capturing_launcher)
    session = TurnSession(
        chat_id=123,
        thread_id=456,
        workspace_path=str(tmp_path),
        effort="low",
    )

    result = await runner.run_turn(prompt="Quick query", session=session, sink=sink)
    assert result.is_error is False
    assert len(spawned_args) == 1
    cmd = spawned_args[0]
    assert "--effort" in cmd
    effort_idx = cmd.index("--effort")
    assert cmd[effort_idx + 1] == "low"


@pytest.mark.asyncio
@getattr(pytest.mark, "EFF-03")
async def test_turn_runner_effort_flag_from_session_dict_eff_03(
    mock_process_factory, tmp_db_path, tmp_path
):
    """[EFF-03] TurnSession passed as dict extracts effort from SQLite and spawns agy with --effort flag."""
    from src import db

    await db.init_db(tmp_db_path)
    await db.save_topic(
        chat_id=888,
        thread_id=55,
        topic_name="Dict Topic",
        effort="high",
        db_path=tmp_db_path,
    )

    sink = InMemoryProgressSink()
    stream = [
        b'{"event": "result", "result": {"response": "Done dict session", "status": "SUCCESS"}}\n',
    ]

    spawned_args = []
    base_launcher = mock_process_factory(stream)

    async def capturing_launcher(*args, **kwargs):
        spawned_args.append(list(args))
        return await base_launcher(*args, **kwargs)

    runner = TurnRunner(db_path=tmp_db_path, process_launcher=capturing_launcher)
    dict_session = {
        "chat_id": 888,
        "thread_id": 55,
        "workspace_path": str(tmp_path),
    }

    result = await runner.run_turn(prompt="Dict prompt", session=dict_session, sink=sink)
    assert result.is_error is False
    assert len(spawned_args) == 1
    cmd = spawned_args[0]
    assert "--effort" in cmd
    effort_idx = cmd.index("--effort")
    assert cmd[effort_idx + 1] == "high"
    assert "--model" in cmd
    assert cmd[cmd.index("--model") + 1] == "gemini-3.8-flash"


@pytest.mark.asyncio
@getattr(pytest.mark, "EFF-03")
async def test_turn_runner_effort_flag_invalid_session_effort_falls_back_to_sqlite_eff_03(
    mock_process_factory, tmp_db_path, tmp_path
):
    """[EFF-03] Invalid session.effort value falls back to SQLite value."""
    from src import db

    await db.init_db(tmp_db_path)
    await db.save_topic(
        chat_id=999,
        thread_id=66,
        topic_name="Ultra Topic",
        effort="high",
        db_path=tmp_db_path,
    )

    sink = InMemoryProgressSink()
    stream = [
        b'{"event": "result", "result": {"response": "Done ultra fallback", "status": "SUCCESS"}}\n',
    ]

    spawned_args = []
    base_launcher = mock_process_factory(stream)

    async def capturing_launcher(*args, **kwargs):
        spawned_args.append(list(args))
        return await base_launcher(*args, **kwargs)

    runner = TurnRunner(db_path=tmp_db_path, process_launcher=capturing_launcher)
    session = TurnSession(
        chat_id=999,
        thread_id=66,
        workspace_path=str(tmp_path),
        effort="ultra_invalid",
    )

    result = await runner.run_turn(prompt="Ultra prompt", session=session, sink=sink)
    assert result.is_error is False
    assert len(spawned_args) == 1
    cmd = spawned_args[0]
    assert "--effort" in cmd
    effort_idx = cmd.index("--effort")
    assert cmd[effort_idx + 1] == "high"
    assert "--model" in cmd
    assert cmd[cmd.index("--model") + 1] == "gemini-3.8-flash"
    assert session.effort == "high"


@pytest.mark.asyncio
async def test_turn_runner_effort_flag_explicit_arg_overrides_session_and_sqlite(
    mock_process_factory, tmp_db_path, tmp_path
):
    """Explicit effort argument passed to run_turn overrides session.effort and SQLite."""
    from src import db

    await db.init_db(tmp_db_path)
    await db.save_topic(
        chat_id=777,
        thread_id=42,
        topic_name="Reasoning Topic",
        effort="high",
        db_path=tmp_db_path,
    )

    sink = InMemoryProgressSink()
    stream = [
        b'{"event": "result", "result": {"response": "Done explicit override", "status": "SUCCESS"}}\n',
    ]

    spawned_args = []
    base_launcher = mock_process_factory(stream)

    async def capturing_launcher(*args, **kwargs):
        spawned_args.append(list(args))
        return await base_launcher(*args, **kwargs)

    runner = TurnRunner(db_path=tmp_db_path, process_launcher=capturing_launcher)
    session = TurnSession(
        chat_id=777,
        thread_id=42,
        workspace_path=str(tmp_path),
        effort="high",
    )

    result = await runner.run_turn(
        prompt="Override prompt", session=session, sink=sink, effort="low"
    )
    assert result.is_error is False
    assert len(spawned_args) == 1
    cmd = spawned_args[0]
    assert "--effort" in cmd
    effort_idx = cmd.index("--effort")
    assert cmd[effort_idx + 1] == "low"
    assert session.effort == "low"


@pytest.mark.asyncio
async def test_turn_runner_effort_flag_db_error_resilience_falls_back_to_medium(
    mock_process_factory, tmp_path
):
    """When db.get_topic raises an error during effort lookup, run_turn logs warning and safely defaults to medium."""
    import sqlite3

    sink = InMemoryProgressSink()
    stream = [
        b'{"event": "result", "result": {"response": "Done with fallback", "status": "SUCCESS"}}\n',
    ]

    spawned_args = []
    base_launcher = mock_process_factory(stream)

    async def capturing_launcher(*args, **kwargs):
        spawned_args.append(list(args))
        return await base_launcher(*args, **kwargs)

    runner = TurnRunner(process_launcher=capturing_launcher)
    session = TurnSession(
        chat_id=777,
        thread_id=42,
        workspace_path=str(tmp_path),
    )

    with patch("src.db.get_topic", side_effect=sqlite3.OperationalError("disk I/O error")):
        result = await runner.run_turn(prompt="DB failure prompt", session=session, sink=sink)

    assert result.is_error is False
    assert len(spawned_args) == 1
    cmd = spawned_args[0]
    assert "--effort" in cmd
    effort_idx = cmd.index("--effort")
    assert cmd[effort_idx + 1] == "medium"
    assert session.effort == "medium"


@pytest.mark.asyncio
async def test_turn_runner_omits_effort_for_claude_models(
    mock_process_factory, tmp_path
):
    """Verifies TurnRunner omits --effort flag for Claude models since agy rejects effort for Claude."""
    sink = InMemoryProgressSink()
    stream = [
        b'{"event": "result", "result": {"response": "Done with Claude", "status": "SUCCESS"}}\n',
    ]

    spawned_args = []
    base_launcher = mock_process_factory(stream)

    async def capturing_launcher(*args, **kwargs):
        spawned_args.append(list(args))
        return await base_launcher(*args, **kwargs)

    runner = TurnRunner(process_launcher=capturing_launcher)
    session = TurnSession(
        chat_id=777,
        thread_id=42,
        workspace_path=str(tmp_path),
        model="claude-sonnet-4-6",
        effort="high",
    )

    result = await runner.run_turn(prompt="Analyze with Claude", session=session, sink=sink)
    assert result.is_error is False
    assert len(spawned_args) == 1
    cmd = spawned_args[0]
    assert "--model" in cmd
    assert cmd[cmd.index("--model") + 1] == "claude-sonnet-4-6"
    assert "--effort" not in cmd


@pytest.mark.asyncio
async def test_turn_runner_omits_effort_for_gpt_oss_models(
    mock_process_factory, tmp_path
):
    """Verifies TurnRunner omits --effort flag for GPT-OSS models since agy rejects effort for GPT-OSS."""
    sink = InMemoryProgressSink()
    stream = [
        b'{"event": "result", "result": {"response": "Done with GPT-OSS", "status": "SUCCESS"}}\n',
    ]

    spawned_args = []
    base_launcher = mock_process_factory(stream)

    async def capturing_launcher(*args, **kwargs):
        spawned_args.append(list(args))
        return await base_launcher(*args, **kwargs)

    runner = TurnRunner(process_launcher=capturing_launcher)
    session = TurnSession(
        chat_id=777,
        thread_id=42,
        workspace_path=str(tmp_path),
        model="gpt-oss-120b-medium",
        effort="high",
    )

    result = await runner.run_turn(prompt="Analyze with GPT-OSS", session=session, sink=sink)
    assert result.is_error is False
    assert len(spawned_args) == 1
    cmd = spawned_args[0]
    assert "--model" in cmd
    assert cmd[cmd.index("--model") + 1] == "gpt-oss-120b-medium"
    assert "--effort" not in cmd


@pytest.mark.asyncio
async def test_turn_runner_ignores_stale_trajectory_error_when_response_present(
    mock_process_factory,
):
    """Verifies TurnRunner does not flag turn as error when response is present despite stale trajectory error."""
    sink = InMemoryProgressSink()
    stream = [
        b'{"event": "step_update", "step_update": {"step_type": "agent_response", "state": "DONE", "text_delta": "Hello from Gemini Flash!"}}\n',
        b'{"event": "result", "result": {"response": "Hello from Gemini Flash!", "status": "ERROR", "error": "UNAVAILABLE (code 503): No capacity available for model gpt-oss-120b-medium on the server"}}\n',
    ]

    runner = TurnRunner(process_launcher=mock_process_factory(stream))
    session = TurnSession(chat_id=1, thread_id=2, model="gemini-3.8-flash")

    res = await runner.run_turn(prompt="Test resume after switch", session=session, sink=sink)

    assert res.is_error is False
    assert "Hello from Gemini Flash!" in res.final_text or len(sink.milestones) == 1
    assert len(sink.errors) == 0


@pytest.mark.asyncio
async def test_turn_runner_deduplicates_milestone_on_error_without_repeating_delivered_text(
    mock_process_factory,
):
    """Verifies already-delivered milestone is not repeated in final error payload if process crashes."""
    sink = InMemoryProgressSink()
    stream = [
        b'{"event": "step_update", "step_update": {"step_type": "agent_response", "state": "DONE", "text_delta": "First milestone delivered."}}\n',
    ]

    base_launcher = mock_process_factory(stream)

    async def crashing_launcher(*args, **kwargs):
        proc = await base_launcher(*args, **kwargs)
        proc.returncode = 1
        return proc

    runner = TurnRunner(process_launcher=crashing_launcher)
    session = TurnSession(chat_id=1, thread_id=2)

    res = await runner.run_turn(prompt="Failing after milestone", session=session, sink=sink)

    assert res.is_error is True
    assert len(sink.milestones) == 1
    assert sink.milestones[0] == "First milestone delivered."
    assert len(sink.errors) == 1
    assert "First milestone delivered." not in sink.errors[0]
    assert "Eksekusi terhenti dengan kode 1" in sink.errors[0]


@pytest.mark.asyncio
async def test_failover_detection_stream_and_stderr_on_stream_result_event(mock_process_factory):
    """[FAILOVER-DET-001] Verify TurnRunner detects quota exhaustion on stream result event and triggers failover."""
    from src.turn_runner import is_quota_exhaustion_error

    stream_payload = {
        "event": "result",
        "result": {
            "status": "ERROR",
            "error": "Quota exceeded for model gemini-3.8-flash: RESOURCE_EXHAUSTED",
        },
    }
    assert is_quota_exhaustion_error(stream_payload) is True
    assert is_quota_exhaustion_error(stream_payload["result"]) is True
    assert is_quota_exhaustion_error("Quota exceeded for model gemini-3.8-flash: RESOURCE_EXHAUSTED") is True

    sink = InMemoryProgressSink()
    stream = [
        b'{"event": "result", "result": {"status": "ERROR", "error": "Quota exceeded for model gemini-3.8-flash: RESOURCE_EXHAUSTED"}}\n',
    ]
    mock_failover = AsyncMock()
    runner = TurnRunner(
        process_launcher=mock_process_factory(stream, returncode=0),
        failover_handler=mock_failover,
    )
    session = TurnSession(chat_id=1, thread_id=1, model="gemini-3.8-flash")

    res = await runner.run_turn(
        prompt="Test quota stream error",
        session=session,
        sink=sink,
        model="gemini-3.8-flash",
    )

    assert res.is_error is True
    assert res.is_quota_exhausted is True
    assert mock_failover.await_count == 1
    mock_failover.assert_awaited_once_with(model="gemini-3.8-flash", session=session)
    assert len(sink.errors) == 1
    assert "RESOURCE_EXHAUSTED" in sink.errors[0]


@pytest.mark.asyncio
async def test_failover_detection_stream_and_stderr_on_process_exit_code(mock_process_factory):
    """[FAILOVER-DET-002] Verify TurnRunner detects quota exhaustion on non-zero exit code and stderr, triggering failover."""
    from src.turn_runner import is_quota_exhaustion_error

    stderr_msg = "rpc error: code = ResourceExhausted desc = Quota limit reached for project"
    assert is_quota_exhaustion_error(stderr=stderr_msg) is True
    assert is_quota_exhaustion_error(stderr_msg) is True

    sink = InMemoryProgressSink()
    mock_failover = AsyncMock()
    runner = TurnRunner(
        process_launcher=mock_process_factory(
            stream_lines=[],
            returncode=1,
            stderr_data=stderr_msg.encode("utf-8"),
        ),
        failover_handler=mock_failover,
    )
    session = TurnSession(chat_id=1, thread_id=1, model="gemini-3.8-flash")

    res = await runner.run_turn(
        prompt="Test quota stderr crash",
        session=session,
        sink=sink,
        model="gemini-3.8-flash",
    )

    assert res.is_error is True
    assert res.is_quota_exhausted is True
    assert mock_failover.await_count == 1
    mock_failover.assert_awaited_once_with(model="gemini-3.8-flash", session=session)
    assert len(sink.errors) == 1
    assert "ResourceExhausted" in sink.errors[0] or "Eksekusi agent terhenti" in sink.errors[0]


@pytest.mark.asyncio
async def test_failover_detection_stream_and_stderr_adversarial_patterns():
    """Adversarially verify all case-sensitivity, substring, and status variations of quota/rate-limit errors."""
    from src.turn_runner import is_quota_exhaustion_error

    positive_cases = [
        "RESOURCE_EXHAUSTED",
        "ResourceExhausted",
        "resource_exhausted",
        "resource-exhausted",
        "resource exhausted",
        "resource has been exhausted",
        "Quota exceeded for model gemini-3.8-flash: RESOURCE_EXHAUSTED",
        "rpc error: code = ResourceExhausted desc = Quota limit reached for project",
        "Quota limit reached",
        "quota limit exceeded",
        "googleapi: Error 429: Rate limit exceeded or quota exhausted, rateLimitExceeded",
        "Rate limit exceeded",
        "rate_limit_exceeded",
        "RateLimitExceeded",
        "rate limit",
        "Too Many Requests",
        "429 Too Many Requests",
        "insufficient_quota",
        "out of quota",
        "exceeded your current quota",
        "no quota remaining",
        b"RESOURCE_EXHAUSTED",
        b"Rate limit exceeded",
    ]
    for case in positive_cases:
        assert is_quota_exhaustion_error(case) is True, f"Failed for case: {case}"
        assert is_quota_exhaustion_error(stderr=case) is True, f"Failed for stderr case: {case}"


@pytest.mark.asyncio
async def test_failover_detection_stream_and_stderr_false_positive_immunity(mock_process_factory):
    """Verify that informational and benign messages containing 'quota' do not falsely trigger failover."""
    from src.turn_runner import is_quota_exhaustion_error

    negative_cases = [
        "Quota balance is 100",
        "Your quota is 500",
        "User quota intact",
        "Checking model quota...",
        "quota policy updated",
        "Execution successful",
        "File not found: test.py",
        "SyntaxError: invalid syntax",
        "",
        None,
        429,
    ]
    for case in negative_cases:
        assert is_quota_exhaustion_error(case) is False, f"False positive for case: {case}"
        assert is_quota_exhaustion_error(stderr=case) is False, f"False positive for stderr: {case}"

    # Verify a successful turn discussing quota does NOT trigger failover
    sink = InMemoryProgressSink()
    mock_failover = AsyncMock()
    stream = [
        b'{"event": "result", "result": {"status": "SUCCESS", "response": "Your quota is 500 requests per day."}}\n',
    ]
    runner = TurnRunner(
        process_launcher=mock_process_factory(stream, returncode=0),
        failover_handler=mock_failover,
    )
    session = TurnSession(chat_id=1, thread_id=1, model="gemini-3.8-flash")
    res = await runner.run_turn(
        prompt="Check my quota",
        session=session,
        sink=sink,
        model="gemini-3.8-flash",
    )
    assert res.is_error is False
    assert res.is_quota_exhausted is False
    assert mock_failover.await_count == 0


@pytest.mark.asyncio
async def test_failover_detection_stream_and_stderr_fragile_dict_payloads():
    """Verify robust extraction across unconventional, deeply nested, or malformed dict payloads."""
    from src.turn_runner import is_quota_exhaustion_error

    cases = [
        # Top-level error with event=result
        ({"event": "result", "error": "RESOURCE_EXHAUSTED"}, True),
        # result=None with top-level error
        ({"event": "result", "result": None, "error": "Quota limit reached"}, True),
        # message instead of error
        ({"event": "result", "result": {"status": "ERROR", "message": "Rate limit exceeded"}}, True),
        # status directly indicates exhaustion
        ({"event": "result", "result": {"status": "RESOURCE_EXHAUSTED"}}, True),
        # Nested GCP error structure with details list
        (
            {
                "error": {
                    "code": 429,
                    "status": "RESOURCE_EXHAUSTED",
                    "details": [{"message": "Rate limit reached for project"}],
                }
            },
            True,
        ),
        # List of error payloads
        ([{"error": "RESOURCE_EXHAUSTED"}], True),
        # Exception object
        (RuntimeError("Quota limit reached for project"), True),
        # Benign successful result
        ({"event": "result", "result": {"status": "SUCCESS", "response": "OK"}}, False),
    ]
    for payload, expected in cases:
        act = is_quota_exhaustion_error(payload)
        assert act is expected, f"Failed for payload: {payload}, expected: {expected}, got: {act}"


@pytest.mark.asyncio
async def test_failover_detection_stream_and_stderr_stdout_fallback_when_stderr_empty(mock_process_factory):
    """Verify that when stderr is empty on non-zero exit code, TurnRunner detects quota exhaustion in stdout."""
    sink = InMemoryProgressSink()
    mock_failover = AsyncMock()
    stream = [
        b'{"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "rpc error: code = ResourceExhausted desc = Quota limit reached"}}\n',
    ]
    runner = TurnRunner(
        process_launcher=mock_process_factory(
            stream_lines=stream,
            returncode=1,
            stderr_data=b"",
        ),
        failover_handler=mock_failover,
    )
    session = TurnSession(chat_id=1, thread_id=1, model="gemini-3.8-flash")
    res = await runner.run_turn(
        prompt="Crash with stdout error and empty stderr",
        session=session,
        sink=sink,
        model="gemini-3.8-flash",
    )
    assert res.is_error is True
    assert res.is_quota_exhausted is True
    assert mock_failover.await_count == 1
    mock_failover.assert_awaited_once_with(model="gemini-3.8-flash", session=session)


@pytest.mark.asyncio
async def test_http_429_and_casing_patterns(mock_process_factory: pytest.FixtureRequest) -> None:
    """[FAILOVER-DET-003, FAILOVER-EDGE-001] Verify HTTP 429 and mixed-casing patterns trigger quota rotation.

    FAILOVER-DET-003: stderr containing Google API Error 429 string with rateLimitExceeded keyword triggers rotation.
    FAILOVER-EDGE-001: stderr with mixed-case resource_exhausted triggers case-insensitive matching and rotation.
    """
    from src.turn_runner import match_quota_exhaustion_pattern

    # --- Unit-level seam assertions ---

    # FAILOVER-DET-003: canonical HTTP 429 indicator with rateLimitExceeded
    det_003_stderr = "googleapi: Error 429: Rate limit exceeded or quota exhausted, rateLimitExceeded"
    assert match_quota_exhaustion_pattern(det_003_stderr) is True, (
        "FAILOVER-DET-003: 429 indicator must match via re.IGNORECASE"
    )
    assert match_quota_exhaustion_pattern("rateLimitExceeded") is True, (
        "FAILOVER-DET-003: rateLimitExceeded keyword must match case-insensitively"
    )
    assert match_quota_exhaustion_pattern("Error 429") is True, (
        "FAILOVER-DET-003: 'Error 429' pattern must be recognised"
    )

    # FAILOVER-EDGE-001: mixed-case resource_exhausted with quota substring
    edge_001_stderr = "resource_exhausted: Daily Quota Limit Reached"
    assert match_quota_exhaustion_pattern(edge_001_stderr) is True, (
        "FAILOVER-EDGE-001: resource_exhausted (mixed case) must trigger case-insensitive match"
    )
    assert match_quota_exhaustion_pattern("RESOURCE_EXHAUSTED") is True, (
        "FAILOVER-EDGE-001: upper-case RESOURCE_EXHAUSTED must match"
    )
    assert match_quota_exhaustion_pattern("429") is True, (
        "FAILOVER-EDGE-001: standalone '429' digit string must match via re.IGNORECASE pattern"
    )

    # --- Integration: FAILOVER-DET-003 end-to-end (returncode=2, stderr=429 string) ---
    sink_det = InMemoryProgressSink()
    mock_failover_det = AsyncMock()
    runner_det = TurnRunner(
        process_launcher=mock_process_factory(
            stream_lines=[],
            returncode=2,
            stderr_data=det_003_stderr.encode("utf-8"),
        ),
        failover_handler=mock_failover_det,
    )
    session_det = TurnSession(chat_id=1, thread_id=1, model="gemini-3.8-flash")
    res_det = await runner_det.run_turn(
        prompt="Trigger 429 rotation",
        session=session_det,
        sink=sink_det,
        model="gemini-3.8-flash",
    )
    assert res_det.is_error is True, "FAILOVER-DET-003: turn must report error on returncode=2"
    assert res_det.is_quota_exhausted is True, "FAILOVER-DET-003: 429 stderr must set is_quota_exhausted"
    assert mock_failover_det.await_count == 1, "FAILOVER-DET-003: failover handler must be called exactly once"

    # --- Integration: FAILOVER-EDGE-001 end-to-end (mixed-case resource_exhausted) ---
    sink_edge = InMemoryProgressSink()
    mock_failover_edge = AsyncMock()
    runner_edge = TurnRunner(
        process_launcher=mock_process_factory(
            stream_lines=[],
            returncode=1,
            stderr_data=edge_001_stderr.encode("utf-8"),
        ),
        failover_handler=mock_failover_edge,
    )
    session_edge = TurnSession(chat_id=1, thread_id=1, model="gemini-3.8-flash")
    res_edge = await runner_edge.run_turn(
        prompt="Trigger mixed-case resource_exhausted rotation",
        session=session_edge,
        sink=sink_edge,
        model="gemini-3.8-flash",
    )
    assert res_edge.is_error is True, "FAILOVER-EDGE-001: turn must report error on non-zero returncode"
    assert res_edge.is_quota_exhausted is True, (
        "FAILOVER-EDGE-001: mixed-case resource_exhausted must set is_quota_exhausted"
    )
    assert mock_failover_edge.await_count == 1, (
        "FAILOVER-EDGE-001: failover handler must be called exactly once"
    )


@pytest.mark.asyncio
async def test_non_quota_bypass_and_malformed_json_err_002(mock_process_factory) -> None:
    """[FAILOVER-ERR-002] Non-quota subprocess failure bypasses auto_rotate_on_exhaustion.

    GIVEN the agy subprocess exits with code 1 AND stderr contains a SyntaxError
    AND neither stream output nor stderr contains quota keywords or 429 indicators,
    WHEN TurnRunner evaluates the error conditions,
    THEN it determines the failure is not quota-related, bypasses failover entirely,
    and returns the agent execution error directly to the progress sink.
    """
    syntax_error_stderr = "SyntaxError in user script: unexpected EOF while parsing"
    sink = InMemoryProgressSink()
    mock_failover = AsyncMock()
    runner = TurnRunner(
        process_launcher=mock_process_factory(
            stream_lines=[],
            returncode=1,
            stderr_data=syntax_error_stderr.encode("utf-8"),
        ),
        failover_handler=mock_failover,
    )
    session = TurnSession(chat_id=1, thread_id=1, model="gemini-3.8-flash")

    res = await runner.run_turn(
        prompt="Run script with syntax error",
        session=session,
        sink=sink,
        model="gemini-3.8-flash",
    )

    # Must be an error — the subprocess crashed
    assert res.is_error is True, "ERR-002: non-zero exit must mark turn as error"
    # Must NOT be quota exhausted — SyntaxError is not a quota error
    assert res.is_quota_exhausted is False, (
        "ERR-002: SyntaxError stderr must NOT be classified as quota exhaustion"
    )
    # Failover handler must NOT be called — non-quota error bypasses rotation
    assert mock_failover.await_count == 0, (
        "ERR-002: auto_rotate_on_exhaustion must be bypassed for non-quota errors"
    )
    # The agent error must have been delivered to the progress sink
    assert len(sink.errors) == 1, "ERR-002: error must be forwarded to progress sink"
    assert "SyntaxError" in sink.errors[0] or "kode 1" in sink.errors[0], (
        "ERR-002: sink error message must reflect the subprocess error"
    )


@pytest.mark.asyncio
async def test_non_quota_bypass_and_malformed_json_err_003(mock_process_factory) -> None:
    """[FAILOVER-ERR-003] Malformed JSON stream lines are silently ignored; stderr quota detection still fires.

    GIVEN stdout contains corrupt, truncated, or non-JSON lines
    AND the process exits with code 1 and stderr containing RESOURCE_EXHAUSTED,
    WHEN TurnRunner parses each stream line,
    THEN it safely ignores the malformed JSON without raising uncaught exceptions,
    and falls back to inspecting process returncode and stderr to trigger failover.
    """
    corrupted_stream = [
        b"not-json-at-all\n",
        b"}{broken{json\n",
        b"\xff\xfe truncated binary garbage\n",
        b'{"event": "step_update", "step_update": {"step_type": "agent_resp\n',  # truncated
    ]
    stderr_msg = "rpc error: code = ResourceExhausted desc = RESOURCE_EXHAUSTED quota hit"
    sink = InMemoryProgressSink()
    mock_failover = AsyncMock()
    runner = TurnRunner(
        process_launcher=mock_process_factory(
            stream_lines=corrupted_stream,
            returncode=1,
            stderr_data=stderr_msg.encode("utf-8"),
        ),
        failover_handler=mock_failover,
    )
    session = TurnSession(chat_id=1, thread_id=1, model="gemini-3.8-flash")

    # Must NOT raise any uncaught exception from malformed JSON parsing
    res = await runner.run_turn(
        prompt="Trigger corrupted stream with quota stderr",
        session=session,
        sink=sink,
        model="gemini-3.8-flash",
    )

    # Quota must be detected via stderr even when stdout was garbage
    assert res.is_error is True, "ERR-003: non-zero exit with quota stderr must report error"
    assert res.is_quota_exhausted is True, (
        "ERR-003: RESOURCE_EXHAUSTED in stderr must set is_quota_exhausted even after corrupted stream"
    )
    # Failover must have been triggered exactly once via stderr detection
    assert mock_failover.await_count == 1, (
        "ERR-003: failover handler must be called once after stderr quota detection"
    )
    mock_failover.assert_awaited_once_with(model="gemini-3.8-flash", session=session)
    # Error must reach the sink
    assert len(sink.errors) == 1, "ERR-003: error must be forwarded to progress sink"


@pytest.mark.asyncio
async def test_truncated_stderr_and_partial_milestones_edge_002(mock_process_factory) -> None:
    """[FAILOVER-EDGE-002] Truncated or empty stderr on non-zero exit code handled gracefully without false rotation.

    GIVEN an active turn where the subprocess exits with code 137 (SIGKILL)
    AND stderr is completely empty due to immediate buffer truncation,
    WHEN TurnRunner processes the exit code,
    THEN it notes the absence of quota keywords in stderr and handles the termination
    as an abnormal exit without triggering infinite false-rotation loops.
    """
    sink = InMemoryProgressSink()
    mock_failover = AsyncMock()
    runner = TurnRunner(
        process_launcher=mock_process_factory(
            stream_lines=[],
            returncode=137,
            stderr_data=b"",
        ),
        failover_handler=mock_failover,
    )
    session = TurnSession(chat_id=1, thread_id=1, model="gemini-3.8-flash")

    res = await runner.run_turn(
        prompt="Test SIGKILL exit with empty stderr",
        session=session,
        sink=sink,
        model="gemini-3.8-flash",
    )

    assert res.is_error is True, "EDGE-002: code 137 exit must mark turn as error"
    assert res.is_quota_exhausted is False, (
        "EDGE-002: empty stderr on 137 must NOT trigger quota exhaustion"
    )
    assert mock_failover.await_count == 0, (
        "EDGE-002: failover rotation must NOT be triggered when stderr lacks quota keywords"
    )
    assert len(sink.errors) == 1, "EDGE-002: abnormal exit error must reach sink"
    assert "137" in sink.errors[0], "EDGE-002: error message must report exit code 137"


@pytest.mark.asyncio
async def test_truncated_stderr_and_partial_milestones_edge_003(mock_process_factory) -> None:
    """[FAILOVER-EDGE-003] Partial output delivered before mid-stream connection reset and quota failure.

    GIVEN an active turn where 5 milestones and partial responses were already delivered to the user,
    AND the model abruptly cuts off mid-stream with {"error": {"message": "Resource has been exhausted"}},
    WHEN TurnRunner detects the mid-turn failure,
    THEN it preserves previously delivered milestones and triggers auto-rotation for the remaining turn retry.
    """
    milestones = [
        "Milestone 1: Environment initialized.",
        "Milestone 2: Database schemas synchronized.",
        "Milestone 3: Telegram webhook listeners attached.",
        "Milestone 4: Auth middleware mounted.",
        "Milestone 5: Routing pipelines established.",
    ]
    stream = [
        b'{"event": "init", "conversation_id": "conv-edge-003"}\n',
    ]
    for idx, m in enumerate(milestones):
        stream.append(
            json.dumps({
                "event": "step_update",
                "step_update": {
                    "step_type": "agent_response",
                    "state": "DONE",
                    "step_index": idx,
                    "text_delta": f"{m}\n",
                },
            }).encode("utf-8") + b"\n"
        )

    # Partial response delivered before mid-stream cutoff
    stream.append(
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "agent_response",
                "step_index": 5,
                "text_delta": "Commencing final integration verification... ",
            },
        }).encode("utf-8") + b"\n"
    )

    # Mid-stream error event abruptly cutting off the turn
    stream.append(
        b'{"error": {"message": "Resource has been exhausted"}}\n'
    )

    sink = InMemoryProgressSink()
    mock_failover = AsyncMock()
    runner = TurnRunner(
        process_launcher=mock_process_factory(
            stream_lines=stream,
            returncode=1,
            stderr_data=b"",
        ),
        failover_handler=mock_failover,
    )
    session = TurnSession(chat_id=1, thread_id=1, model="gemini-3.8-flash")

    res = await runner.run_turn(
        prompt="Deploy complete architecture",
        session=session,
        sink=sink,
        model="gemini-3.8-flash",
    )

    assert res.is_error is True, "EDGE-003: mid-stream quota error must mark turn as error"
    assert res.is_quota_exhausted is True, (
        "EDGE-003: mid-stream 'Resource has been exhausted' must set is_quota_exhausted"
    )
    assert mock_failover.await_count == 1, (
        "EDGE-003: auto-rotation must be triggered exactly once on mid-stream quota cutoff"
    )
    mock_failover.assert_awaited_once_with(model="gemini-3.8-flash", session=session)

    # 5 milestones delivered to the user must be preserved
    assert len(sink.milestones) == 5, "EDGE-003: all 5 delivered milestones must be preserved in sink"
    assert sink.milestones == milestones, "EDGE-003: sink milestone content must match delivered list"
    assert res.delivered_milestones == tuple(milestones), (
        "EDGE-003: TurnResult must preserve delivered milestones tuple"
    )

    # Delivered milestones must NOT be repeated in final error payload
    assert len(sink.errors) == 1, "EDGE-003: error must be forwarded to progress sink"
    assert "Resource has been exhausted" in sink.errors[0], (
        "EDGE-003: sink error must reflect mid-stream quota exhaustion message"
    )
    for m in milestones:
        assert m not in sink.errors[0], (
            f"EDGE-003: delivered milestone '{m}' must not be repeated in error payload"
        )


@pytest.mark.asyncio
async def test_failover_retry_single_and_consecutive_loop_001() -> None:
    """[RETRY-LOOP-001] First-attempt failover retry succeeds with rotated account.

    GIVEN a turn execution where the initial attempt fails with quota exhaustion,
    AND auto_rotate_on_exhaustion() successfully swaps credentials to standby account "acc2",
    AND retry counter is 0 (budget = 2),
    WHEN TurnRunner initiates retry attempt 1,
    THEN it re-launches agy with the identical prompt, model, and --conversation <uuid>,
    AND the second subprocess succeeds with returncode 0,
    AND TurnRunner delivers the completed response to the user with is_error=False.
    """
    try:
        from agy_switcher.models import RotationResult
    except ImportError:
        import sys
        sys.path.insert(0, "/srv/agy-workspaces/booster/agy-switcher/scripts")
        from agy_switcher.models import RotationResult

    conv_id = "conv-retry-001"
    prompt_text = "Perform task needing retry"
    selected_model = "gemini-3.8-flash"

    # Attempt 1 fails with quota exhaustion
    stream_attempt_1 = [
        b'{"event": "init", "conversation_id": "conv-retry-001"}\n',
        b'{"error": {"message": "Resource has been exhausted"}}\n',
    ]
    # Attempt 2 (retry 1) succeeds with code 0
    stream_attempt_2 = [
        b'{"event": "init", "conversation_id": "conv-retry-001"}\n',
        b'{"event": "result", "result": {"conversation_id": "conv-retry-001", "response": "Retry succeeded!", "status": "SUCCESS"}}\n',
    ]

    launched_cmds: list[list[str]] = []

    async def mock_launcher(*args: Any, **kwargs: Any) -> AsyncMock:
        launched_cmds.append(list(args))
        attempt = len(launched_cmds)
        proc = AsyncMock()
        proc.pid = 1000 + attempt
        lines = list(stream_attempt_1 if attempt == 1 else stream_attempt_2)
        retcode = 1 if attempt == 1 else 0
        proc.returncode = retcode
        proc.wait = AsyncMock(return_value=retcode)

        async def readline() -> bytes:
            if lines:
                return lines.pop(0)
            return b""

        proc.stdout.readline = AsyncMock(side_effect=readline)
        proc.stderr.read = AsyncMock(return_value=b"")

        transport_mock = AsyncMock()
        transport_mock.is_closing = lambda: False
        transport_mock.close = lambda: None
        proc._transport = transport_mock
        return proc

    mock_failover = AsyncMock(
        return_value=RotationResult(
            success=True,
            previous_account="acc1",
            new_account="acc2",
            model="gemini",
            message="Swapped to acc2",
        )
    )

    runner = TurnRunner(
        process_launcher=mock_launcher,
        failover_handler=mock_failover,
    )
    sink = InMemoryProgressSink()
    session = TurnSession(
        chat_id=10,
        thread_id=20,
        conversation_id=conv_id,
        model=selected_model,
    )

    result = await runner.run_turn_with_failover(
        prompt=prompt_text,
        session=session,
        sink=sink,
        model=selected_model,
    )

    assert len(launched_cmds) == 2, "RETRY-LOOP-001: must launch initial attempt and exactly 1 retry"
    # Verify identical prompt, model, and conversation across launches
    assert "-p" in launched_cmds[0] and prompt_text in launched_cmds[0]
    assert "-p" in launched_cmds[1] and prompt_text in launched_cmds[1]
    assert "--conversation" in launched_cmds[0] and conv_id in launched_cmds[0]
    assert "--conversation" in launched_cmds[1] and conv_id in launched_cmds[1]

    assert mock_failover.await_count == 1
    mock_failover.assert_awaited_once_with(model=selected_model, session=session)

    assert result.is_error is False, "RETRY-LOOP-001: completed retry must yield is_error=False"
    assert result.final_text == "Retry succeeded!"
    assert sink.completed_text == "Retry succeeded!"
    assert len(sink.errors) == 0, "RETRY-LOOP-001: sink.errors must be empty when retry recovers"


@pytest.mark.asyncio
async def test_failover_retry_single_and_consecutive_loop_002() -> None:
    """[RETRY-LOOP-002] Second-attempt failover retry succeeds after consecutive quota exhaustion.

    GIVEN a turn where initial attempt fails on account "acc1" and triggers rotation to "acc2",
    AND retry attempt 1 also fails due to quota exhaustion on "acc2",
    AND auto_rotate_on_exhaustion() successfully rotates from "acc2" to standby account "acc3",
    WHEN TurnRunner executes retry attempt 2,
    THEN it launches the subprocess with account "acc3" using the continuous --conversation <uuid>,
    AND when attempt 2 completes successfully, TurnRunner marks the turn as resolved.
    """
    try:
        from agy_switcher.models import RotationResult
    except ImportError:
        import sys
        sys.path.insert(0, "/srv/agy-workspaces/booster/agy-switcher/scripts")
        from agy_switcher.models import RotationResult

    conv_id = "conv-retry-002"
    prompt_text = "Perform consecutive retry task"
    selected_model = "gemini-3.8-flash"

    # Attempt 1 fails on acc1
    stream_attempt_1 = [
        b'{"event": "init", "conversation_id": "conv-retry-002"}\n',
        b'{"error": {"message": "Quota exceeded: RESOURCE_EXHAUSTED"}}\n',
    ]
    # Attempt 2 fails on acc2 (consecutive exhaustion)
    stream_attempt_2 = [
        b'{"event": "init", "conversation_id": "conv-retry-002"}\n',
        b'{"error": {"message": "Rate limit exceeded (HTTP 429)"}}\n',
    ]
    # Attempt 3 succeeds on acc3
    stream_attempt_3 = [
        b'{"event": "init", "conversation_id": "conv-retry-002"}\n',
        b'{"event": "result", "result": {"conversation_id": "conv-retry-002", "response": "Consecutive retry succeeded on acc3!", "status": "SUCCESS"}}\n',
    ]

    launched_cmds: list[list[str]] = []

    async def mock_launcher(*args: Any, **kwargs: Any) -> AsyncMock:
        launched_cmds.append(list(args))
        attempt = len(launched_cmds)
        proc = AsyncMock()
        proc.pid = 2000 + attempt
        if attempt == 1:
            lines = list(stream_attempt_1)
            retcode = 1
        elif attempt == 2:
            lines = list(stream_attempt_2)
            retcode = 1
        else:
            lines = list(stream_attempt_3)
            retcode = 0
        proc.returncode = retcode
        proc.wait = AsyncMock(return_value=retcode)

        async def readline() -> bytes:
            if lines:
                return lines.pop(0)
            return b""

        proc.stdout.readline = AsyncMock(side_effect=readline)
        proc.stderr.read = AsyncMock(return_value=b"")

        transport_mock = AsyncMock()
        transport_mock.is_closing = lambda: False
        transport_mock.close = lambda: None
        proc._transport = transport_mock
        return proc

    # Rotation 1 (acc1 -> acc2), Rotation 2 (acc2 -> acc3)
    rotation_results = [
        RotationResult(
            success=True,
            previous_account="acc1",
            new_account="acc2",
            model="gemini",
            message="Swapped to acc2",
        ),
        RotationResult(
            success=True,
            previous_account="acc2",
            new_account="acc3",
            model="gemini",
            message="Swapped to acc3",
        ),
    ]
    mock_failover = AsyncMock(side_effect=rotation_results)

    runner = TurnRunner(
        process_launcher=mock_launcher,
        failover_handler=mock_failover,
    )
    sink = InMemoryProgressSink()
    session = TurnSession(
        chat_id=10,
        thread_id=20,
        conversation_id=conv_id,
        model=selected_model,
    )

    result = await runner.run_turn_with_failover(
        prompt=prompt_text,
        session=session,
        sink=sink,
        model=selected_model,
    )

    assert len(launched_cmds) == 3, "RETRY-LOOP-002: initial + retry 1 + retry 2 = 3 launches"
    for idx, cmd in enumerate(launched_cmds):
        assert "-p" in cmd and prompt_text in cmd, f"Attempt {idx+1} must contain original prompt"
        assert "--conversation" in cmd and conv_id in cmd, f"Attempt {idx+1} must preserve continuous conversation ID"

    assert mock_failover.await_count == 2, "RETRY-LOOP-002: must trigger rotation twice"
    assert result.is_error is False, "RETRY-LOOP-002: successful 2nd retry marks turn as resolved (not error)"
    assert result.final_text == "Consecutive retry succeeded on acc3!"
    assert sink.completed_text == "Consecutive retry succeeded on acc3!"
    assert len(sink.errors) == 0


@pytest.mark.asyncio
async def test_conversation_id_preservation_and_status_retry_loop_003(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[RETRY-LOOP-003] Conversation ID preserved across failover retries maintaining Antigravity brain transcript.

    GIVEN a user session with active conversation ID "conv-uuid-1234",
    AND the initial turn fails mid-stream after appending 3 steps into ~/.gemini/antigravity-cli/brain/conv-uuid-1234/,
    WHEN TurnRunner rotates account credentials and executes the retry subprocess,
    THEN the subprocess command strictly includes --conversation conv-uuid-1234,
    and the Antigravity CLI resumes reading and appending to conv-uuid-1234/ without creating a split or orphaned conversation.
    """
    from src import config

    brain_base = tmp_path / ".gemini" / "antigravity-cli" / "brain"
    monkeypatch.setattr(config, "BRAIN_DIR", brain_base)

    conv_id = "conv-uuid-1234"
    conv_brain_dir = brain_base / conv_id
    conv_brain_dir.mkdir(parents=True, exist_ok=True)

    prompt_text = "Execute step-based task with transcript continuity"
    launched_cmds: list[list[str]] = []

    stream_1 = [
        b'{"event": "init", "conversation_id": "conv-uuid-1234"}\n',
        b'{"event": "step_update", "step_update": {"step_index": 0, "step_type": "tool", "state": "DONE"}}\n',
        b'{"event": "step_update", "step_update": {"step_index": 1, "step_type": "tool", "state": "DONE"}}\n',
        b'{"event": "step_update", "step_update": {"step_index": 2, "step_type": "tool", "state": "DONE"}}\n',
        b'{"error": {"message": "Quota exceeded: RESOURCE_EXHAUSTED"}}\n',
    ]

    stream_2 = [
        b'{"event": "init", "conversation_id": "conv-uuid-1234"}\n',
        b'{"event": "step_update", "step_update": {"step_index": 3, "step_type": "tool", "state": "DONE"}}\n',
        b'{"event": "result", "result": {"conversation_id": "conv-uuid-1234", "response": "Completed seamlessly on conv-uuid-1234", "status": "SUCCESS"}}\n',
    ]

    async def mock_launcher(*args: Any, **kwargs: Any) -> AsyncMock:
        cmd_args = list(args)
        launched_cmds.append(cmd_args)
        attempt = len(launched_cmds)
        proc = AsyncMock()
        proc.pid = 3000 + attempt

        if attempt == 1:
            (conv_brain_dir / "step_0.json").write_text(json.dumps({"step": 0, "status": "done"}))
            (conv_brain_dir / "step_1.json").write_text(json.dumps({"step": 1, "status": "done"}))
            (conv_brain_dir / "step_2.json").write_text(json.dumps({"step": 2, "status": "done"}))
            lines = list(stream_1)
            retcode = 1
        else:
            assert "--conversation" in cmd_args
            conv_idx = cmd_args.index("--conversation")
            assert cmd_args[conv_idx + 1] == conv_id
            (conv_brain_dir / "step_3.json").write_text(json.dumps({"step": 3, "status": "done"}))
            lines = list(stream_2)
            retcode = 0

        proc.returncode = retcode
        proc.wait = AsyncMock(return_value=retcode)

        async def readline() -> bytes:
            if lines:
                return lines.pop(0)
            return b""

        proc.stdout.readline = AsyncMock(side_effect=readline)
        proc.stderr.read = AsyncMock(return_value=b"")

        transport_mock = AsyncMock()
        transport_mock.is_closing = lambda: False
        transport_mock.close = lambda: None
        proc._transport = transport_mock
        return proc

    mock_failover = AsyncMock(return_value={"success": True, "message": "Rotated"})
    runner = TurnRunner(
        process_launcher=mock_launcher,
        failover_handler=mock_failover,
    )
    sink = InMemoryProgressSink()
    session = TurnSession(
        chat_id=10,
        thread_id=20,
        conversation_id=conv_id,
        workspace_path=str(tmp_path),
    )

    result = await runner.run_turn_with_failover(
        prompt=prompt_text,
        session=session,
        sink=sink,
    )

    assert len(launched_cmds) == 2, "RETRY-LOOP-003: initial + retry = 2 launches"
    for idx, cmd in enumerate(launched_cmds):
        assert "--conversation" in cmd, f"Attempt {idx+1} command must strictly include --conversation"
        assert cmd[cmd.index("--conversation") + 1] == conv_id, f"Attempt {idx+1} must target {conv_id}"

    assert (conv_brain_dir / "step_0.json").exists()
    assert (conv_brain_dir / "step_1.json").exists()
    assert (conv_brain_dir / "step_2.json").exists()
    assert (conv_brain_dir / "step_3.json").exists()
    all_brain_dirs = [d.name for d in brain_base.iterdir() if d.is_dir()]
    assert all_brain_dirs == [conv_id], "No orphaned or split conversation directories created"

    assert result.conversation_id == conv_id
    assert result.is_error is False
    assert result.final_text == "Completed seamlessly on conv-uuid-1234"


@pytest.mark.asyncio
async def test_conversation_id_preservation_and_status_retry_loop_004() -> None:
    """[RETRY-LOOP-004] Transient status notification emitted to ProgressSink during retry pause.

    GIVEN a turn encountering quota exhaustion during inferencing,
    WHEN TurnRunner performs rotation and prepares the retry attempt,
    THEN it calls sink.on_status("🔄 Kuota akun habis, beralih ke akun cadangan..."),
    the Telegram bot UI reflects the transient status indicator to inform the user,
    and the transient message is replaced upon turn completion without leaving duplicate chat history messages.
    """

    prompt_text = "Task that hits quota then succeeds"
    selected_model = "gemini-2.5-flash"

    stream_1 = [
        b'{"event": "step_update", "step_update": {"step_type": "tool", "tool_name": "read_file", "state": "ACTIVE"}}\n',
        b'{"error": {"message": "RESOURCE_EXHAUSTED: Rate limit exceeded"}}\n',
    ]
    stream_2 = [
        b'{"event": "result", "result": {"response": "Success after account failover!", "status": "SUCCESS"}}\n',
    ]

    launched = 0

    async def mock_launcher(*args: Any, **kwargs: Any) -> AsyncMock:
        nonlocal launched
        launched += 1
        attempt = launched
        proc = AsyncMock()
        proc.pid = 4000 + attempt
        lines = list(stream_1) if attempt == 1 else list(stream_2)
        retcode = 1 if attempt == 1 else 0
        proc.returncode = retcode
        proc.wait = AsyncMock(return_value=retcode)

        async def readline() -> bytes:
            if attempt == 2:
                await asyncio.sleep(0.03)
            if lines:
                return lines.pop(0)
            return b""

        proc.stdout.readline = AsyncMock(side_effect=readline)
        proc.stderr.read = AsyncMock(return_value=b"")

        transport_mock = AsyncMock()
        transport_mock.is_closing = lambda: False
        transport_mock.close = lambda: None
        proc._transport = transport_mock
        return proc

    mock_failover = AsyncMock(return_value={"success": True, "message": "Rotated"})
    runner = TurnRunner(
        process_launcher=mock_launcher,
        failover_handler=mock_failover,
    )

    mock_bot = AsyncMock()
    status_msg = AsyncMock()
    status_msg.message_id = 888
    mock_bot.send_message.return_value = status_msg

    telegram_sink = TelegramProgressSink(
        bot=mock_bot,
        chat_id=10,
        thread_id=20,
        debounce_interval=0.01,
    )

    session = TurnSession(
        chat_id=10,
        thread_id=20,
        conversation_id="conv-status-004",
        model=selected_model,
    )

    result = await runner.run_turn_with_failover(
        prompt=prompt_text,
        session=session,
        sink=telegram_sink,
        model=selected_model,
    )

    expected_status = "🔄 Kuota akun habis, beralih ke akun cadangan..."

    sent_texts = [
        call.kwargs.get("text", "")
        for call in mock_bot.send_message.call_args_list
    ]
    edited_texts = [
        call.kwargs.get("text", "")
        for call in mock_bot.edit_message_text.call_args_list
    ]
    all_status_texts = sent_texts + edited_texts
    assert any(expected_status in t for t in all_status_texts), (
        f"Expected transient status '{expected_status}' to be reflected in Telegram bot UI messages, got: {all_status_texts}"
    )

    assert mock_bot.delete_message.call_count >= 1, "Transient status message must be deleted upon completion"
    delete_call = mock_bot.delete_message.call_args_list[-1]
    assert delete_call.kwargs.get("chat_id") == 10
    assert delete_call.kwargs.get("message_id") == 888

    assert result.is_error is False
    assert result.final_text == "Success after account failover!"

    in_memory_sink = InMemoryProgressSink()
    launched = 0
    await runner.run_turn_with_failover(
        prompt=prompt_text,
        session=session,
        sink=in_memory_sink,
        model=selected_model,
    )
    assert expected_status in in_memory_sink.statuses, (
        f"InMemoryProgressSink must record '{expected_status}', got: {in_memory_sink.statuses}"
    )
    assert in_memory_sink.completed_text == "Success after account failover!"
    assert len(in_memory_sink.errors) == 0


@pytest.mark.asyncio
async def test_conversation_id_preservation_dynamic_discovery_retry_loop_003(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[RETRY-LOOP-003] Dynamically discovered conversation ID is preserved across failover retries."""
    from src import config

    brain_base = tmp_path / ".gemini" / "antigravity-cli" / "brain"
    monkeypatch.setattr(config, "BRAIN_DIR", brain_base)

    prompt_text = "Task starting without conversation ID"
    discovered_conv_id = "conv-dynamically-discovered-003"
    conv_brain_dir = brain_base / discovered_conv_id
    conv_brain_dir.mkdir(parents=True, exist_ok=True)

    launched_cmds: list[list[str]] = []
    stream_1 = [
        f'{{"event": "init", "conversation_id": "{discovered_conv_id}"}}\n'.encode(),
        b'{"event": "step_update", "step_update": {"step_index": 0, "step_type": "tool", "state": "DONE"}}\n',
        b'{"event": "step_update", "step_update": {"step_index": 1, "step_type": "tool", "state": "DONE"}}\n',
        b'{"error": {"message": "RESOURCE_EXHAUSTED: Model quota limit reached"}}\n',
    ]
    stream_2 = [
        f'{{"event": "init", "conversation_id": "{discovered_conv_id}"}}\n'.encode(),
        b'{"event": "step_update", "step_update": {"step_index": 2, "step_type": "tool", "state": "DONE"}}\n',
        f'{{"event": "result", "result": {{"conversation_id": "{discovered_conv_id}", "response": "Recovered dynamically!", "status": "SUCCESS"}}}}\n'.encode(),
    ]

    async def mock_launcher(*args: Any, **kwargs: Any) -> AsyncMock:
        cmd_args = list(args)
        launched_cmds.append(cmd_args)
        attempt = len(launched_cmds)
        proc = AsyncMock()
        proc.pid = 5000 + attempt

        if attempt == 1:
            assert "--conversation" not in cmd_args, "Attempt 1 has no conversation_id yet"
            (conv_brain_dir / "step_0.json").write_text(json.dumps({"step": 0}))
            (conv_brain_dir / "step_1.json").write_text(json.dumps({"step": 1}))
            lines = list(stream_1)
            retcode = 1
        else:
            assert "--conversation" in cmd_args, "Attempt 2 must forward dynamically discovered conversation_id"
            assert cmd_args[cmd_args.index("--conversation") + 1] == discovered_conv_id
            (conv_brain_dir / "step_2.json").write_text(json.dumps({"step": 2}))
            lines = list(stream_2)
            retcode = 0

        proc.returncode = retcode
        proc.wait = AsyncMock(return_value=retcode)

        async def readline() -> bytes:
            if lines:
                return lines.pop(0)
            return b""

        proc.stdout.readline = AsyncMock(side_effect=readline)
        proc.stderr.read = AsyncMock(return_value=b"")
        transport_mock = AsyncMock()
        transport_mock.is_closing = lambda: False
        transport_mock.close = lambda: None
        proc._transport = transport_mock
        return proc

    mock_failover = AsyncMock(return_value={"success": True, "message": "Rotated"})
    runner = TurnRunner(
        process_launcher=mock_launcher,
        failover_handler=mock_failover,
    )
    sink = InMemoryProgressSink()
    session = TurnSession(
        chat_id=1,
        thread_id=2,
        conversation_id=None,
        workspace_path=str(tmp_path),
    )

    result = await runner.run_turn_with_failover(
        prompt=prompt_text,
        session=session,
        sink=sink,
    )

    assert len(launched_cmds) == 2
    assert result.conversation_id == discovered_conv_id
    assert session.conversation_id == discovered_conv_id
    assert result.is_error is False
    assert result.final_text == "Recovered dynamically!"
    assert (conv_brain_dir / "step_0.json").exists()
    assert (conv_brain_dir / "step_1.json").exists()
    assert (conv_brain_dir / "step_2.json").exists()


@pytest.mark.asyncio
async def test_conversation_id_whitespace_normalization_retry_loop_003(tmp_path: Path) -> None:
    """[RETRY-LOOP-003] Whitespace conversation_id is stripped and treated as None, not passed as invalid flag."""
    launched_cmds: list[list[str]] = []
    clean_conv_id = "conv-normalized-123"

    stream_1 = [
        f'{{"event": "init", "conversation_id": "{clean_conv_id}"}}\n'.encode(),
        b'{"error": {"message": "Resource has been exhausted"}}\n',
    ]
    stream_2 = [
        f'{{"event": "result", "result": {{"conversation_id": "{clean_conv_id}", "response": "Recovered clean", "status": "SUCCESS"}}}}\n'.encode(),
    ]

    async def mock_launcher(*args: Any, **kwargs: Any) -> AsyncMock:
        cmd_args = list(args)
        launched_cmds.append(cmd_args)
        attempt = len(launched_cmds)
        proc = AsyncMock()
        proc.pid = 6000 + attempt
        lines = list(stream_1) if attempt == 1 else list(stream_2)
        retcode = 1 if attempt == 1 else 0
        proc.returncode = retcode
        proc.wait = AsyncMock(return_value=retcode)

        async def readline() -> bytes:
            if lines:
                return lines.pop(0)
            return b""

        proc.stdout.readline = AsyncMock(side_effect=readline)
        proc.stderr.read = AsyncMock(return_value=b"")
        transport_mock = AsyncMock()
        transport_mock.is_closing = lambda: False
        transport_mock.close = lambda: None
        proc._transport = transport_mock
        return proc

    mock_failover = AsyncMock(return_value={"success": True})
    runner = TurnRunner(process_launcher=mock_launcher, failover_handler=mock_failover)
    sink = InMemoryProgressSink()

    # Pass whitespace conversation_id
    session = TurnSession(chat_id=1, thread_id=2, conversation_id="   \t  ", workspace_path=str(tmp_path))

    result = await runner.run_turn_with_failover(
        prompt="Test whitespace normalization",
        session=session,
        sink=sink,
    )

    assert len(launched_cmds) == 2
    # Attempt 1 must NOT have passed "--conversation" with whitespace
    assert "--conversation" not in launched_cmds[0]
    # Attempt 2 must pass the clean discovered conversation ID
    assert "--conversation" in launched_cmds[1]
    assert launched_cmds[1][launched_cmds[1].index("--conversation") + 1] == clean_conv_id
    assert session.conversation_id == clean_conv_id
    assert result.is_error is False


@pytest.mark.asyncio
async def test_status_notification_sink_exception_resilience_retry_loop_004() -> None:
    """[RETRY-EDGE-002] ProgressSink exception on on_status does not break failover retry execution."""
    stream_1 = [
        b'{"error": {"message": "quota exceeded (RESOURCE_EXHAUSTED)"}}\n',
    ]
    stream_2 = [
        b'{"event": "result", "result": {"response": "Turn succeeded despite sink timeout", "status": "SUCCESS"}}\n',
    ]

    launched = 0

    async def mock_launcher(*args: Any, **kwargs: Any) -> AsyncMock:
        nonlocal launched
        launched += 1
        proc = AsyncMock()
        proc.pid = 7000 + launched
        lines = list(stream_1) if launched == 1 else list(stream_2)
        retcode = 1 if launched == 1 else 0
        proc.returncode = retcode
        proc.wait = AsyncMock(return_value=retcode)

        async def readline() -> bytes:
            if lines:
                return lines.pop(0)
            return b""

        proc.stdout.readline = AsyncMock(side_effect=readline)
        proc.stderr.read = AsyncMock(return_value=b"")
        transport_mock = AsyncMock()
        transport_mock.is_closing = lambda: False
        transport_mock.close = lambda: None
        proc._transport = transport_mock
        return proc

    mock_failover = AsyncMock(return_value={"success": True})
    runner = TurnRunner(process_launcher=mock_launcher, failover_handler=mock_failover)

    # Sink that raises NetworkError when on_status is called
    faulty_sink = AsyncMock()
    faulty_sink.on_status.side_effect = NetworkError("Telegram network connection timeout")
    faulty_sink.on_complete = AsyncMock()

    session = TurnSession(chat_id=1, thread_id=2, conversation_id="conv-fault-sink")

    result = await runner.run_turn_with_failover(
        prompt="Test resilient status",
        session=session,
        sink=faulty_sink,
    )

    assert launched == 2, "Failover retry must still execute even if sink.on_status throws exception"
    assert result.is_error is False
    assert result.final_text == "Turn succeeded despite sink timeout"
    assert faulty_sink.on_status.called
    assert faulty_sink.on_complete.called


@pytest.mark.asyncio
async def test_failover_retry_with_none_sink_resilience() -> None:
    """Passing sink=None does not cause AttributeError or break failover execution."""
    stream_1 = [
        b'{"error": {"message": "RESOURCE_EXHAUSTED: Rate limit"}}\n',
    ]
    stream_2 = [
        b'{"event": "result", "result": {"response": "Completed with None sink", "status": "SUCCESS"}}\n',
    ]

    launched = 0

    async def mock_launcher(*args: Any, **kwargs: Any) -> AsyncMock:
        nonlocal launched
        launched += 1
        proc = AsyncMock()
        proc.pid = 8000 + launched
        lines = list(stream_1) if launched == 1 else list(stream_2)
        retcode = 1 if launched == 1 else 0
        proc.returncode = retcode
        proc.wait = AsyncMock(return_value=retcode)

        async def readline() -> bytes:
            if lines:
                return lines.pop(0)
            return b""

        proc.stdout.readline = AsyncMock(side_effect=readline)
        proc.stderr.read = AsyncMock(return_value=b"")
        transport_mock = AsyncMock()
        transport_mock.is_closing = lambda: False
        transport_mock.close = lambda: None
        proc._transport = transport_mock
        return proc

    mock_failover = AsyncMock(return_value={"success": True})
    runner = TurnRunner(process_launcher=mock_launcher, failover_handler=mock_failover)
    session = TurnSession(chat_id=1, thread_id=2, conversation_id="conv-none-sink")

    result = await runner.run_turn_with_failover(
        prompt="Test none sink",
        session=session,
        sink=None,
    )

    assert launched == 2
    assert result.is_error is False
    assert result.final_text == "Completed with None sink"


@pytest.mark.asyncio
async def test_status_notification_cleaned_up_on_retry_exhaustion_failure_retry_loop_004() -> None:
    """[RETRY-LOOP-004] Transient status notification is deleted even when all failover retries fail."""
    stream_fail = [
        b'{"error": {"message": "RESOURCE_EXHAUSTED: Rate limit exceeded"}}\n',
    ]

    async def mock_launcher(*args: Any, **kwargs: Any) -> AsyncMock:
        proc = AsyncMock()
        proc.pid = 9000
        lines = list(stream_fail)
        proc.returncode = 1
        proc.wait = AsyncMock(return_value=1)

        async def readline() -> bytes:
            if lines:
                return lines.pop(0)
            return b""

        proc.stdout.readline = AsyncMock(side_effect=readline)
        proc.stderr.read = AsyncMock(return_value=b"")
        transport_mock = AsyncMock()
        transport_mock.is_closing = lambda: False
        transport_mock.close = lambda: None
        proc._transport = transport_mock
        return proc

    mock_failover = AsyncMock(return_value={"success": True})
    runner = TurnRunner(process_launcher=mock_launcher, failover_handler=mock_failover)

    mock_bot = AsyncMock()
    status_msg = AsyncMock()
    status_msg.message_id = 999
    mock_bot.send_message.return_value = status_msg

    telegram_sink = TelegramProgressSink(
        bot=mock_bot,
        chat_id=10,
        thread_id=20,
        debounce_interval=0.01,
    )

    session = TurnSession(chat_id=10, thread_id=20, conversation_id="conv-status-fail")

    result = await runner.run_turn_with_failover(
        prompt="Task that exhausts all retries",
        session=session,
        sink=telegram_sink,
        max_retries=1,
    )

    assert result.is_error is True
    assert mock_bot.delete_message.call_count >= 1, "Status message must be deleted upon final turn error"
    delete_call = mock_bot.delete_message.call_args_list[-1]
    assert delete_call.kwargs.get("chat_id") == 10
    assert delete_call.kwargs.get("message_id") == 999


@pytest.mark.asyncio
async def test_conversation_id_dict_session_full_synchronization(tmp_path: Path) -> None:
    """[RETRY-LOOP-003] Dict session receives updated conversation_id and step state upon turn completion."""
    discovered_cid = "conv-dict-sync-999"
    stream_1 = [
        f'{{"event": "init", "conversation_id": "{discovered_cid}"}}\n'.encode(),
        b'{"event": "step_update", "step_update": {"step_index": 4, "state": "ACTIVE"}}\n',
        b'{"error": {"message": "Resource has been exhausted"}}\n',
    ]
    stream_2 = [
        b'{"event": "step_update", "step_update": {"step_index": 5, "state": "ACTIVE"}}\n',
        f'{{"event": "result", "result": {{"conversation_id": "{discovered_cid}", "response": "Dict sync success", "status": "SUCCESS"}}}}\n'.encode(),
    ]

    launched = 0

    async def mock_launcher(*args: Any, **kwargs: Any) -> AsyncMock:
        nonlocal launched
        launched += 1
        proc = AsyncMock()
        proc.pid = 9500 + launched
        lines = list(stream_1) if launched == 1 else list(stream_2)
        retcode = 1 if launched == 1 else 0
        proc.returncode = retcode
        proc.wait = AsyncMock(return_value=retcode)

        async def readline() -> bytes:
            if lines:
                return lines.pop(0)
            return b""

        proc.stdout.readline = AsyncMock(side_effect=readline)
        proc.stderr.read = AsyncMock(return_value=b"")
        transport_mock = AsyncMock()
        transport_mock.is_closing = lambda: False
        transport_mock.close = lambda: None
        proc._transport = transport_mock
        return proc

    mock_failover = AsyncMock(return_value={"success": True})
    runner = TurnRunner(process_launcher=mock_launcher, failover_handler=mock_failover)
    sink = InMemoryProgressSink()

    dict_session = {
        "chat_id": 50,
        "thread_id": 60,
        "conversation_id": None,
        "workspace_path": str(tmp_path),
    }

    result = await runner.run_turn_with_failover(
        prompt="Sync dict session test",
        session=dict_session,
        sink=sink,
    )

    assert result.is_error is False
    assert result.conversation_id == discovered_cid
    assert dict_session["conversation_id"] == discovered_cid
    assert dict_session["last_synced_step_index"] >= 5

@pytest.mark.asyncio
async def test_retry_budget_bounding_and_abort_loop_005() -> None:
    """[RETRY-LOOP-005] Dynamic retry budget bounded by total registered vault accounts.

    GIVEN a vault configured with exactly 2 accounts ("acc1", "acc2"),
    WHEN TurnRunner calculates the retry limit,
    THEN it evaluates max_retries = min(2, max(0, total_accounts - 1)) yielding 1,
    preventing redundant retry attempts when no further unexhausted standby accounts exist.
    """
    try:
        from agy_switcher.models import RotationResult
    except ImportError:
        import sys
        sys.path.insert(0, "/srv/agy-workspaces/booster/agy-switcher/scripts")
        from agy_switcher.models import RotationResult

    # Verify calculation seam directly:
    assert TurnRunner.calculate_max_retries(2) == 1
    assert TurnRunner.calculate_max_retries(["acc1", "acc2"]) == 1
    assert calculate_max_retries(2) == 1
    assert calculate_max_retries(["acc1", "acc2"]) == 1

    stream_quota_exhausted = [
        b'{"event": "init", "conversation_id": "conv-loop-005"}\n',
        b'{"error": {"message": "Resource has been exhausted"}}\n',
    ]

    launched_cmds: list[list[str]] = []

    async def mock_launcher(*args: Any, **kwargs: Any) -> AsyncMock:
        launched_cmds.append(list(args))
        attempt = len(launched_cmds)
        proc = AsyncMock()
        proc.pid = 2000 + attempt
        lines = list(stream_quota_exhausted)
        proc.returncode = 1
        proc.wait = AsyncMock(return_value=1)

        async def readline() -> bytes:
            if lines:
                return lines.pop(0)
            return b""

        proc.stdout.readline = AsyncMock(side_effect=readline)
        proc.stderr.read = AsyncMock(return_value=b"")

        transport_mock = AsyncMock()
        transport_mock.is_closing = lambda: False
        transport_mock.close = lambda: None
        proc._transport = transport_mock
        return proc

    mock_failover = AsyncMock(
        return_value=RotationResult(
            success=True,
            previous_account="acc1",
            new_account="acc2",
            model="gemini",
            message="Swapped to acc2",
        )
    )

    runner = TurnRunner(
        process_launcher=mock_launcher,
        failover_handler=mock_failover,
        total_accounts=2,
    )
    assert runner.calculate_max_retries() == 1

    sink = InMemoryProgressSink()
    session = TurnSession(chat_id=10, thread_id=20, conversation_id="conv-loop-005")

    result = await runner.run_turn_with_failover(
        prompt="Execute task with 2 accounts in vault",
        session=session,
        sink=sink,
    )

    # Initial attempt (1) + retry 1 (1) = 2 launches total
    # Since budget is 1 for 2 accounts, it MUST NOT launch retry 2 (launch 3)
    assert len(launched_cmds) == 2, (
        f"RETRY-LOOP-005: Expected exactly 2 launches (initial + 1 retry) for 2 accounts, got {len(launched_cmds)}"
    )
    assert result.is_error is True
    assert result.is_quota_exhausted is True
    assert len(sink.errors) >= 1


@pytest.mark.asyncio
async def test_retry_budget_bounding_and_abort_err_001() -> None:
    """[RETRY-ERR-001] Max retry budget exhaustion aborts turn and reports failure.

    GIVEN a turn where initial attempt, retry 1, and retry 2 all fail due to repeated quota exhaustion,
    WHEN the retry counter exceeds the maximum budget of 2,
    THEN TurnRunner breaks the retry loop immediately,
    does not spawn a third subprocess attempt,
    and transitions to the Fleet Exhaustion handling protocol.
    """
    try:
        from agy_switcher.models import RotationResult
    except ImportError:
        import sys
        sys.path.insert(0, "/srv/agy-workspaces/booster/agy-switcher/scripts")
        from agy_switcher.models import RotationResult

    stream_quota_exhausted = [
        b'{"event": "init", "conversation_id": "conv-err-001"}\n',
        b'{"error": {"message": "RESOURCE_EXHAUSTED: Rate limit reached"}}\n',
    ]

    launched_cmds: list[list[str]] = []

    async def mock_launcher(*args: Any, **kwargs: Any) -> AsyncMock:
        launched_cmds.append(list(args))
        attempt = len(launched_cmds)
        proc = AsyncMock()
        proc.pid = 3000 + attempt
        lines = list(stream_quota_exhausted)
        proc.returncode = 1
        proc.wait = AsyncMock(return_value=1)

        async def readline() -> bytes:
            if lines:
                return lines.pop(0)
            return b""

        proc.stdout.readline = AsyncMock(side_effect=readline)
        proc.stderr.read = AsyncMock(return_value=b"")

        transport_mock = AsyncMock()
        transport_mock.is_closing = lambda: False
        transport_mock.close = lambda: None
        proc._transport = transport_mock
        return proc

    mock_failover = AsyncMock(
        return_value=RotationResult(
            success=True,
            previous_account="acc1",
            new_account="acc2",
            model="gemini",
            message="Rotated",
        )
    )

    runner = TurnRunner(
        process_launcher=mock_launcher,
        failover_handler=mock_failover,
        total_accounts=3,
    )
    assert runner.calculate_max_retries() == 2

    sink = InMemoryProgressSink()
    session = TurnSession(chat_id=10, thread_id=20, conversation_id="conv-err-001")

    result = await runner.run_turn_with_failover(
        prompt="Execute task exhausting max budget",
        session=session,
        sink=sink,
    )

    # Initial attempt (1) + retry 1 (1) + retry 2 (1) = 3 launches total
    # When retry counter reaches max budget of 2, it breaks immediately: NO 4th launch
    assert len(launched_cmds) == 3, (
        f"RETRY-ERR-001: Expected exactly 3 launches (initial + 2 retries) when max budget is 2, got {len(launched_cmds)}"
    )
    assert result.is_error is True
    assert result.is_quota_exhausted is True
    assert len(sink.errors) >= 1


def test_retry_budget_bounding_and_abort_edge_cases() -> None:
    """Verify calculate_max_retries edge cases and dynamic discovery."""
    # Direct formula checks: min(2, max(0, total_accounts - 1))
    assert calculate_max_retries(0) == 0
    assert calculate_max_retries(1) == 0
    assert calculate_max_retries(2) == 1
    assert calculate_max_retries(3) == 2
    assert calculate_max_retries(4) == 2
    assert calculate_max_retries(100) == 2
    assert calculate_max_retries(-1) == 0
    assert calculate_max_retries("invalid") == 0
    assert calculate_max_retries(["a"]) == 0
    assert calculate_max_retries(["a", "b"]) == 1
    assert calculate_max_retries(["a", "b", "c", "d"]) == 2

    # Class and instance methods
    assert TurnRunner.calculate_max_retries(2) == 1
    assert TurnRunner.calculate_max_retries(total_accounts=2) == 1
    runner_2 = TurnRunner(total_accounts=2)
    assert runner_2.calculate_max_retries() == 1
    assert runner_2.calculate_max_retries(3) == 2

    # Fallback when total_accounts is None and agy_switcher is absent
    with patch.dict("sys.modules", {"agy_switcher.api": None}):
        assert calculate_max_retries(None) == 2


@pytest.mark.asyncio
async def test_single_account_exit_and_mid_retry_error() -> None:
    """Combined test for [RETRY-ERR-002] and [RETRY-ERR-003].

    [RETRY-ERR-002] Single-account vault — zero standby accounts, immediate halt.
    [RETRY-ERR-003] Non-quota error during retry attempt — immediate halt.
    """
    try:
        from agy_switcher.models import RotationResult
    except ImportError:
        import sys
        sys.path.insert(0, "/srv/agy-workspaces/booster/agy-switcher/scripts")
        from agy_switcher.models import RotationResult

    import unittest
    tc = unittest.TestCase()
    tc.maxDiff = None

    # ── [RETRY-ERR-002] ──
    with tc.subTest("RETRY-ERR-002: single-account vault halts immediately without retry"):
        stream_quota = [
            b'{"event": "init", "conversation_id": "conv-err-002"}\n',
            b'{"error": {"message": "RESOURCE_EXHAUSTED: Rate limit reached"}}\n',
        ]

        launched_002: list[int] = []

        async def launcher_002(*args: Any, **kwargs: Any) -> AsyncMock:
            launched_002.append(1)
            proc = AsyncMock()
            proc.pid = 2000
            lines = list(stream_quota)
            proc.returncode = 1
            proc.wait = AsyncMock(return_value=1)

            async def readline() -> bytes:
                if lines:
                    return lines.pop(0)
                return b""

            proc.stdout.readline = AsyncMock(side_effect=readline)
            proc.stderr.read = AsyncMock(return_value=b"")
            transport_mock = AsyncMock()
            transport_mock.is_closing = lambda: False
            transport_mock.close = lambda: None
            proc._transport = transport_mock
            return proc

        mock_failover_002 = AsyncMock(
            return_value=RotationResult(
                success=True,
                previous_account="only-acc",
                new_account="only-acc",
                model="gemini",
                message="No rotation possible",
            )
        )

        runner_002 = TurnRunner(
            process_launcher=launcher_002,
            failover_handler=mock_failover_002,
            total_accounts=1,  # single account → max_retries = 0
        )
        assert runner_002.calculate_max_retries() == 0

        sink_002 = InMemoryProgressSink()
        session_002 = TurnSession(chat_id=10, thread_id=20, conversation_id="conv-err-002")

        result_002 = await runner_002.run_turn_with_failover(
            prompt="Single account quota test",
            session=session_002,
            sink=sink_002,
        )

        # Must have launched exactly once: no retry attempts
        assert len(launched_002) == 1, (
            f"RETRY-ERR-002: Expected exactly 1 launch (no retries), got {len(launched_002)}"
        )
        # Must be an error result
        assert result_002.is_error is True, "RETRY-ERR-002: Expected is_error=True"
        # Sink must have received an error notification
        assert len(sink_002.errors) >= 1, "RETRY-ERR-002: Expected at least one error notification"
        # Error message must inform about no alternative accounts
        combined_errors = " ".join(sink_002.errors)
        assert any(
            phrase in combined_errors.lower()
            for phrase in ("no alternative", "tidak ada akun", "single account", "no standby", "cadangan")
        ), (
            f"RETRY-ERR-002: Error message must inform user of no alternative accounts. Got: {combined_errors!r}"
        )

    # ── [RETRY-ERR-003] ──
    with tc.subTest("RETRY-ERR-003: non-quota error during retry halts immediately without consuming retry 2"):
        stream_quota_initial = [
            b'{"event": "init", "conversation_id": "conv-err-003"}\n',
            b'{"error": {"message": "RESOURCE_EXHAUSTED: Rate limit reached"}}\n',
        ]
        stream_app_panic = [
            b'{"event": "init", "conversation_id": "conv-err-003"}\n',
            b'{"event": "result", "result": {"error": "Panic: invalid memory address", "status": "ERROR"}}\n',
        ]

        launched_003: list[int] = []

        async def launcher_003(*args: Any, **kwargs: Any) -> AsyncMock:
            attempt_num = len(launched_003) + 1
            launched_003.append(attempt_num)
            proc = AsyncMock()
            proc.pid = 3000 + attempt_num
            if attempt_num == 1:
                lines = list(stream_quota_initial)
                proc.returncode = 1
                proc.wait = AsyncMock(return_value=1)
            else:
                lines = list(stream_app_panic)
                proc.returncode = 2
                proc.wait = AsyncMock(return_value=2)

            async def readline() -> bytes:
                if lines:
                    return lines.pop(0)
                return b""

            proc.stdout.readline = AsyncMock(side_effect=readline)
            proc.stderr.read = AsyncMock(return_value=b"")
            transport_mock = AsyncMock()
            transport_mock.is_closing = lambda: False
            transport_mock.close = lambda: None
            proc._transport = transport_mock
            return proc

        mock_failover_003 = AsyncMock(
            return_value=RotationResult(
                success=True,
                previous_account="acc1",
                new_account="acc2",
                model="gemini",
                message="Rotated",
            )
        )

        runner_003 = TurnRunner(
            process_launcher=launcher_003,
            failover_handler=mock_failover_003,
            total_accounts=3,  # 3 accounts → max_retries = 2
        )
        assert runner_003.calculate_max_retries() == 2

        sink_003 = InMemoryProgressSink()
        session_003 = TurnSession(chat_id=10, thread_id=20, conversation_id="conv-err-003")

        result_003 = await runner_003.run_turn_with_failover(
            prompt="Non-quota retry halt test",
            session=session_003,
            sink=sink_003,
        )

        # Must have launched exactly twice: initial (quota fail) + retry 1 (app panic) → stop
        assert len(launched_003) == 2, (
            f"RETRY-ERR-003: Expected exactly 2 launches (initial + 1 retry), got {len(launched_003)}"
        )
        # Must be an error result
        assert result_003.is_error is True, "RETRY-ERR-003: Expected is_error=True"
        # Must NOT be a quota error (it's an app panic)
        assert result_003.is_quota_exhausted is False, (
            "RETRY-ERR-003: Non-quota error should not be classified as quota exhausted"
        )
        # Error message must contain the application panic details
        assert "Panic: invalid memory address" in result_003.final_text, (
            f"RETRY-ERR-003: Expected panic message in final_text, got: {result_003.final_text!r}"
        )
        # Sink must have received an error notification
        assert len(sink_003.errors) >= 1, "RETRY-ERR-003: Expected at least one error notification"


@pytest.mark.asyncio
async def test_stale_brain_recovery_and_sink_exceptions() -> None:
    """[RETRY-EDGE-001] & [RETRY-EDGE-002] Stale brain recovery and ProgressSink fault tolerance.

    [RETRY-EDGE-001]: GIVEN a retry invocation where the underlying Antigravity brain directory
    for `--conversation <id>` was purged, AND the `agy` binary returns an error indicating
    conversation ID not found, WHEN `TurnRunner` catches the invalid conversation error during
    failover, THEN it clears `sess.conversation_id = None` and launches a fresh conversation
    turn rather than crashing the session.

    [RETRY-EDGE-002]: GIVEN a Telegram network timeout occurs when `sink.on_status(...)` is called,
    WHEN `TurnRunner` catches the exception raised by the sink, THEN it logs a warning without
    interrupting the credential swap or subprocess re-invocation, proceeding with the retry
    execution normally.
    """
    try:
        from agy_switcher.models import RotationResult
    except ImportError:
        import sys
        sys.path.insert(0, "/srv/agy-workspaces/booster/agy-switcher/scripts")
        from agy_switcher.models import RotationResult

    import unittest
    tc = unittest.TestCase()
    tc.maxDiff = None

    # ── [RETRY-EDGE-001] Failover Retry with Purged Brain Directory ──
    with tc.subTest("RETRY-EDGE-001: stale brain purged during failover retry launches fresh turn without --conversation"):
        conv_purged = "conv-purged-edge-001"
        conv_fresh = "conv-fresh-edge-001"

        stream_1_quota = [
            f'{{"event": "init", "conversation_id": "{conv_purged}"}}\n'.encode(),
            b'{"error": {"message": "RESOURCE_EXHAUSTED: Rate limit reached"}}\n',
        ]
        stream_2_purged = [
            f'{{"event": "error", "error": "Conversation \'{conv_purged}\' not found. Brain directory was purged."}}\n'.encode(),
        ]
        stream_3_fresh = [
            f'{{"event": "init", "conversation_id": "{conv_fresh}"}}\n'.encode(),
            f'{{"event": "result", "result": {{"conversation_id": "{conv_fresh}", "response": "Recovered fresh session successfully", "status": "SUCCESS"}}}}\n'.encode(),
        ]

        launched_001: list[list[str]] = []

        async def launcher_001(*args: Any, **kwargs: Any) -> AsyncMock:
            cmd_args = list(args)
            launched_001.append(cmd_args)
            attempt = len(launched_001)
            proc = AsyncMock()
            proc.pid = 4000 + attempt
            if attempt == 1:
                lines = list(stream_1_quota)
                retcode = 1
            elif attempt == 2:
                lines = list(stream_2_purged)
                retcode = 1
            else:
                lines = list(stream_3_fresh)
                retcode = 0

            proc.returncode = retcode
            proc.wait = AsyncMock(return_value=retcode)

            async def readline() -> bytes:
                if lines:
                    return lines.pop(0)
                return b""

            proc.stdout.readline = AsyncMock(side_effect=readline)
            proc.stderr.read = AsyncMock(return_value=b"")
            transport_mock = AsyncMock()
            transport_mock.is_closing = lambda: False
            transport_mock.close = lambda: None
            proc._transport = transport_mock
            return proc

        mock_failover_001 = AsyncMock(
            return_value=RotationResult(
                success=True,
                previous_account="acc1",
                new_account="acc2",
                model="gemini",
                message="Rotated",
            )
        )

        runner_001 = TurnRunner(
            process_launcher=launcher_001,
            failover_handler=mock_failover_001,
            total_accounts=3,
        )

        sink_001 = InMemoryProgressSink()
        session_001 = TurnSession(chat_id=10, thread_id=20, conversation_id=conv_purged)

        result_001 = await runner_001.run_turn_with_failover(
            prompt="Stale brain recovery test",
            session=session_001,
            sink=sink_001,
        )

        # Must launch 3 times: initial (quota) -> retry 1 (conv not found) -> fresh turn (success)
        assert len(launched_001) == 3, (
            f"RETRY-EDGE-001: Expected 3 launches (initial + retry_purged + fresh_turn), got {len(launched_001)}"
        )
        # Attempt 1 and 2 had --conversation conv_purged
        assert "--conversation" in launched_001[0] and conv_purged in launched_001[0]
        assert "--conversation" in launched_001[1] and conv_purged in launched_001[1]
        # Fresh turn (Attempt 3) MUST NOT contain --conversation flag
        assert "--conversation" not in launched_001[2], (
            f"RETRY-EDGE-001: Fresh turn must not pass stale --conversation. Got: {launched_001[2]}"
        )
        assert result_001.is_error is False, "RETRY-EDGE-001: Expected is_error=False on recovery"
        assert result_001.final_text == "Recovered fresh session successfully"
        assert session_001.conversation_id == conv_fresh
        assert result_001.conversation_id == conv_fresh
        assert sink_001.completed_text == "Recovered fresh session successfully"
        assert len(sink_001.errors) == 0

    # ── [RETRY-EDGE-001-init] Initial Turn with Stale/Purged Conversation ──
    with tc.subTest("RETRY-EDGE-001-init: stale brain on initial turn clears conversation_id and succeeds fresh"):
        conv_stale_init = "conv-stale-initial-001"
        conv_fresh_init = "conv-fresh-initial-002"

        stream_init_stale = [
            f'{{"event": "error", "error": "Invalid conversation ID: \'{conv_stale_init}\' does not exist"}}\n'.encode(),
        ]
        stream_init_fresh = [
            f'{{"event": "init", "conversation_id": "{conv_fresh_init}"}}\n'.encode(),
            f'{{"event": "result", "result": {{"conversation_id": "{conv_fresh_init}", "response": "Fresh initial recovery success", "status": "SUCCESS"}}}}\n'.encode(),
        ]

        launched_init: list[list[str]] = []

        async def launcher_init(*args: Any, **kwargs: Any) -> AsyncMock:
            cmd_args = list(args)
            launched_init.append(cmd_args)
            attempt = len(launched_init)
            proc = AsyncMock()
            proc.pid = 5000 + attempt
            lines = list(stream_init_stale) if attempt == 1 else list(stream_init_fresh)
            retcode = 1 if attempt == 1 else 0
            proc.returncode = retcode
            proc.wait = AsyncMock(return_value=retcode)

            async def readline() -> bytes:
                if lines:
                    return lines.pop(0)
                return b""

            proc.stdout.readline = AsyncMock(side_effect=readline)
            proc.stderr.read = AsyncMock(return_value=b"")
            transport_mock = AsyncMock()
            transport_mock.is_closing = lambda: False
            transport_mock.close = lambda: None
            proc._transport = transport_mock
            return proc

        runner_init = TurnRunner(
            process_launcher=launcher_init,
            total_accounts=2,
        )

        sink_init = InMemoryProgressSink()
        session_init = TurnSession(chat_id=10, thread_id=20, conversation_id=conv_stale_init)

        result_init = await runner_init.run_turn_with_failover(
            prompt="Initial stale brain recovery test",
            session=session_init,
            sink=sink_init,
        )

        assert len(launched_init) == 2, (
            f"RETRY-EDGE-001-init: Expected 2 launches (stale + fresh), got {len(launched_init)}"
        )
        assert "--conversation" in launched_init[0] and conv_stale_init in launched_init[0]
        assert "--conversation" not in launched_init[1], (
            f"RETRY-EDGE-001-init: Fresh turn must not pass stale --conversation. Got: {launched_init[1]}"
        )
        assert result_init.is_error is False
        assert result_init.final_text == "Fresh initial recovery success"
        assert session_init.conversation_id == conv_fresh_init
        assert result_init.conversation_id == conv_fresh_init

    # ── [RETRY-EDGE-002] Telegram Network Timeout on ProgressSink.on_status ──
    with tc.subTest("RETRY-EDGE-002: Telegram network timeout on sink.on_status does not interrupt retry"):
        class FaultyProgressSink(InMemoryProgressSink):
            def __init__(self) -> None:
                super().__init__()
                self.status_calls: list[str] = []

            async def on_status(self, text: str) -> None:
                self.status_calls.append(text)
                raise TimeoutError("Telegram network timeout: Request timed out after 5000ms")

        stream_quota_sink = [
            b'{"event": "init", "conversation_id": "conv-sink-002"}\n',
            b'{"error": {"message": "RESOURCE_EXHAUSTED: Rate limit exceeded"}}\n',
        ]
        stream_retry_sink = [
            b'{"event": "init", "conversation_id": "conv-sink-002"}\n',
            b'{"event": "result", "result": {"conversation_id": "conv-sink-002", "response": "Retry succeeded despite sink failure!", "status": "SUCCESS"}}\n',
        ]

        launched_sink: list[list[str]] = []

        async def launcher_sink(*args: Any, **kwargs: Any) -> AsyncMock:
            cmd_args = list(args)
            launched_sink.append(cmd_args)
            attempt = len(launched_sink)
            proc = AsyncMock()
            proc.pid = 6000 + attempt
            lines = list(stream_quota_sink) if attempt == 1 else list(stream_retry_sink)
            retcode = 1 if attempt == 1 else 0
            proc.returncode = retcode
            proc.wait = AsyncMock(return_value=retcode)

            async def readline() -> bytes:
                if lines:
                    return lines.pop(0)
                return b""

            proc.stdout.readline = AsyncMock(side_effect=readline)
            proc.stderr.read = AsyncMock(return_value=b"")
            transport_mock = AsyncMock()
            transport_mock.is_closing = lambda: False
            transport_mock.close = lambda: None
            proc._transport = transport_mock
            return proc

        mock_failover_sink = AsyncMock(
            return_value=RotationResult(
                success=True,
                previous_account="acc1",
                new_account="acc2",
                model="gemini",
                message="Rotated to acc2",
            )
        )

        runner_sink = TurnRunner(
            process_launcher=launcher_sink,
            failover_handler=mock_failover_sink,
            total_accounts=3,
        )

        faulty_sink = FaultyProgressSink()
        session_sink = TurnSession(chat_id=10, thread_id=20, conversation_id="conv-sink-002")

        result_sink = await runner_sink.run_turn_with_failover(
            prompt="Faulty sink test",
            session=session_sink,
            sink=faulty_sink,
        )

        # Must execute initial + retry = 2 launches
        assert len(launched_sink) == 2, (
            f"RETRY-EDGE-002: Expected 2 launches, got {len(launched_sink)}"
        )
        # Credential swap must have occurred
        assert mock_failover_sink.await_count == 1, (
            f"RETRY-EDGE-002: Credential swap must not be interrupted. Got {mock_failover_sink.await_count}"
        )
        # Turn must have succeeded normally
        assert result_sink.is_error is False, "RETRY-EDGE-002: Expected is_error=False"
        assert result_sink.final_text == "Retry succeeded despite sink failure!"
        assert faulty_sink.completed_text == "Retry succeeded despite sink failure!"
        # Faulty sink status was called and raised, but did not abort the turn
        assert len(faulty_sink.status_calls) >= 1, "RETRY-EDGE-002: on_status must have been called"

    # ── [RETRY-EDGE-001-dict] Dict Session Stale Brain Recovery ──
    with tc.subTest("RETRY-EDGE-001-dict: dict session clears conversation_id and syncs fresh conversation"):
        conv_purged_dict = "conv-purged-dict-003"
        conv_fresh_dict = "conv-fresh-dict-004"

        stream_dict_quota = [
            f'{{"event": "init", "conversation_id": "{conv_purged_dict}"}}\n'.encode(),
            b'{"error": {"message": "Resource has been exhausted"}}\n',
        ]
        stream_dict_purged = [
            f'{{"event": "error", "error": "Brain directory purged: {conv_purged_dict}"}}\n'.encode(),
        ]
        stream_dict_fresh = [
            f'{{"event": "init", "conversation_id": "{conv_fresh_dict}"}}\n'.encode(),
            f'{{"event": "result", "result": {{"conversation_id": "{conv_fresh_dict}", "response": "Dict session recovered!", "status": "SUCCESS"}}}}\n'.encode(),
        ]

        launched_dict: list[list[str]] = []

        async def launcher_dict(*args: Any, **kwargs: Any) -> AsyncMock:
            cmd_args = list(args)
            launched_dict.append(cmd_args)
            attempt = len(launched_dict)
            proc = AsyncMock()
            proc.pid = 7000 + attempt
            if attempt == 1:
                lines = list(stream_dict_quota)
                retcode = 1
            elif attempt == 2:
                lines = list(stream_dict_purged)
                retcode = 1
            else:
                lines = list(stream_dict_fresh)
                retcode = 0

            proc.returncode = retcode
            proc.wait = AsyncMock(return_value=retcode)

            async def readline() -> bytes:
                if lines:
                    return lines.pop(0)
                return b""

            proc.stdout.readline = AsyncMock(side_effect=readline)
            proc.stderr.read = AsyncMock(return_value=b"")
            transport_mock = AsyncMock()
            transport_mock.is_closing = lambda: False
            transport_mock.close = lambda: None
            proc._transport = transport_mock
            return proc

        mock_failover_dict = AsyncMock(
            return_value=RotationResult(
                success=True,
                previous_account="acc1",
                new_account="acc2",
                model="gemini",
                message="Rotated",
            )
        )

        runner_dict = TurnRunner(
            process_launcher=launcher_dict,
            failover_handler=mock_failover_dict,
            total_accounts=3,
        )

        sink_dict = InMemoryProgressSink()
        dict_session: dict[str, Any] = {
            "chat_id": 99,
            "thread_id": 100,
            "conversation_id": conv_purged_dict,
            "last_synced_step_index": 5,
        }

        result_dict = await runner_dict.run_turn_with_failover(
            prompt="Dict session stale test",
            session=dict_session,
            sink=sink_dict,
        )

        assert len(launched_dict) == 3
        assert "--conversation" in launched_dict[0] and conv_purged_dict in launched_dict[0]
        assert "--conversation" in launched_dict[1] and conv_purged_dict in launched_dict[1]
        assert "--conversation" not in launched_dict[2]
        assert result_dict.is_error is False
        assert result_dict.final_text == "Dict session recovered!"
        assert dict_session["conversation_id"] == conv_fresh_dict
        assert result_dict.conversation_id == conv_fresh_dict

    # ── [RETRY-EDGE-002-stream] Streaming on_status Exception Tolerance ──
    with tc.subTest("RETRY-EDGE-002-stream: sink.on_status timeout during streaming does not crash run_turn"):
        class ExplodingStreamSink(InMemoryProgressSink):
            async def on_status(self, text: str) -> None:
                raise RuntimeError("Telegram network disconnected unexpectedly")

        stream_tool_and_done = [
            b'{"event": "init", "conversation_id": "conv-stream-005"}\n',
            b'{"event": "step_update", "step_update": {"step_index": 1, "step_type": "tool", "tool_name": "search", "state": "ACTIVE"}}\n',
            b'{"event": "step_update", "step_update": {"step_index": 2, "step_type": "agent_response", "text_delta": "All good", "state": "DONE"}}\n',
            b'{"event": "result", "result": {"conversation_id": "conv-stream-005", "response": "Turn succeeded through stream exceptions", "status": "SUCCESS"}}\n',
        ]

        async def launcher_stream(*args: Any, **kwargs: Any) -> AsyncMock:
            proc = AsyncMock()
            proc.pid = 8000
            lines = list(stream_tool_and_done)
            proc.returncode = 0
            proc.wait = AsyncMock(return_value=0)

            async def readline() -> bytes:
                if lines:
                    return lines.pop(0)
                return b""

            proc.stdout.readline = AsyncMock(side_effect=readline)
            proc.stderr.read = AsyncMock(return_value=b"")
            transport_mock = AsyncMock()
            transport_mock.is_closing = lambda: False
            transport_mock.close = lambda: None
            proc._transport = transport_mock
            return proc

        runner_stream = TurnRunner(process_launcher=launcher_stream)
        stream_sink = ExplodingStreamSink()
        session_stream = TurnSession(chat_id=1, thread_id=2, conversation_id="conv-stream-005")

        result_stream = await runner_stream.run_turn(
            prompt="Streaming status resilience test",
            session=session_stream,
            sink=stream_sink,
        )

        assert result_stream.is_error is False
        assert "Turn succeeded through stream exceptions" in result_stream.final_text

    # ── [RETRY-EDGE-PATTERNS] Pattern Classification Invariant Checks ──
    with tc.subTest("RETRY-EDGE-PATTERNS: classifier correctly identifies conversation and brain errors"):
        from src.turn_runner import is_invalid_conversation_error

        # Positive matches
        assert is_invalid_conversation_error("Conversation not found")
        assert is_invalid_conversation_error("Conversation ID not found")
        assert is_invalid_conversation_error("Conversation '123-abc' not found")
        assert is_invalid_conversation_error("invalid conversation id: purged")
        assert is_invalid_conversation_error("brain directory not found")
        assert is_invalid_conversation_error("Brain directory purged: conv-xyz")
        assert is_invalid_conversation_error("cannot find conversation")
        assert is_invalid_conversation_error("no such conversation")
        assert is_invalid_conversation_error("stale conversation detected")
        assert is_invalid_conversation_error({"error": {"message": "Conversation does not exist"}})
        assert is_invalid_conversation_error(stderr=b"Error: unknown conversation id conv-999")

        # Negative non-matches (unrelated errors or quota errors)
        assert not is_invalid_conversation_error("RESOURCE_EXHAUSTED: Rate limit reached")
        assert not is_invalid_conversation_error("Panic: invalid memory address")
        assert not is_invalid_conversation_error("SyntaxError: invalid syntax")
        assert not is_invalid_conversation_error("")
        assert not is_invalid_conversation_error(None)


@pytest.mark.asyncio
async def test_cancellation_cleanup_and_exhaustion_trigger() -> None:
    """[RETRY-EDGE-003] & [PANIC-ESC-001] Cancellation cleanup and Fleet Exhaustion trigger.

    [RETRY-EDGE-003]: GIVEN a user sends /stop or cancels the turn while TurnRunner is waiting
    between failover retries, WHEN an asyncio.CancelledError is raised in the turn task,
    THEN TurnRunner immediately terminates any active or spawning subprocess and cleans up
    process group descriptors without leaving dangling zombie processes.

    [PANIC-ESC-001]: GIVEN all accounts in the vault have exhausted their model quotas or remain
    in active cooldown, WHEN TurnRunner invokes switcher_api.auto_rotate_on_exhaustion(model="gemini"),
    THEN the call returns RotationResult(success=False, new_account=None, message="All accounts exhausted for model 'gemini'"),
    AND TurnRunner declares a state of Fleet Exhaustion and triggers the Panic Event escalation protocol.
    """
    try:
        from agy_switcher.models import RotationResult
    except ImportError:
        import sys
        sys.path.insert(0, "/srv/agy-workspaces/booster/agy-switcher/scripts")
        from agy_switcher.models import RotationResult

    import signal
    import unittest
    tc = unittest.TestCase()
    tc.maxDiff = None

    # ── [RETRY-EDGE-003] Subprocess cancellation during retry pause ──
    with tc.subTest("RETRY-EDGE-003: cancellation during retry pause terminates active subprocess and cleans up descriptors"):
        kill_calls_edge_003: list[tuple[int, Any]] = []

        stream_quota = [
            b'{"event": "init", "conversation_id": "conv-cancel-003"}\n',
            b'{"error": {"message": "RESOURCE_EXHAUSTED: Daily quota exceeded"}}\n',
        ]

        attempt_counter = 0

        async def launcher_cancel(*args: Any, **kwargs: Any) -> AsyncMock:
            nonlocal attempt_counter
            attempt_counter += 1
            proc = AsyncMock()
            proc.pid = 7700 + attempt_counter
            proc.returncode = 1
            proc.wait = AsyncMock(return_value=1)

            lines = list(stream_quota)
            async def readline() -> bytes:
                if lines:
                    return lines.pop(0)
                return b""

            proc.stdout.readline = AsyncMock(side_effect=readline)
            proc.stderr.read = AsyncMock(return_value=b"")
            transport_mock = AsyncMock()
            transport_mock.is_closing = lambda: False
            transport_mock.close = AsyncMock()
            proc._transport = transport_mock
            return proc

        mock_failover = AsyncMock(
            return_value=RotationResult(
                success=True,
                previous_account="acc1",
                new_account="acc2",
                model="gemini",
                message="Rotated to acc2",
            )
        )

        runner = TurnRunner(
            process_launcher=launcher_cancel,
            failover_handler=mock_failover,
            total_accounts=3,
            retry_delay=5.0,
        )

        def mock_kill_pg(pid: int, sig: Any) -> None:
            kill_calls_edge_003.append((pid, sig))

        runner._kill_process_group = mock_kill_pg

        # Mock an active/spawning subprocess that would dangle if not reaped
        dangling_proc = AsyncMock()
        dangling_proc.pid = 8888
        dangling_proc.returncode = None
        dangling_proc.wait = AsyncMock(return_value=0)
        dangling_transport = AsyncMock()
        dangling_transport.is_closing = lambda: False
        dangling_transport.close = AsyncMock()
        dangling_proc._transport = dangling_transport

        class PauseSignalSink(InMemoryProgressSink):
            def __init__(self) -> None:
                super().__init__()
                self.paused_event = asyncio.Event()

            async def on_status(self, text: str) -> None:
                await super().on_status(text)
                if "beralih ke akun cadangan" in text:
                    # Attach active process descriptor right as retry pause starts
                    runner._active_proc = dangling_proc
                    self.paused_event.set()

        sink = PauseSignalSink()
        session = TurnSession(chat_id=1, thread_id=2, conversation_id="conv-cancel-003")

        turn_task = asyncio.create_task(
            runner.run_turn_with_failover(
                prompt="Test cancellation during pause",
                session=session,
                sink=sink,
            )
        )

        # Wait until runner enters the retry pause
        await asyncio.wait_for(sink.paused_event.wait(), timeout=2.0)

        # User sends /stop -> cancels the turn task
        turn_task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await turn_task

        # Assert process group SIGTERM termination was called for the active/spawning process
        assert (8888, signal.SIGTERM) in kill_calls_edge_003, (
            f"RETRY-EDGE-003: Process group SIGTERM not called on cancellation. Calls: {kill_calls_edge_003}"
        )
        # Assert process descriptors closed without dangling zombies
        assert dangling_transport.close.called, "RETRY-EDGE-003: Transport was not closed on cancellation"
        assert dangling_proc.wait.called, "RETRY-EDGE-003: Subprocess was not awaited to prevent zombies"
        assert runner.active_proc is None, "RETRY-EDGE-003: runner._active_proc was not cleared"

    # ── [RETRY-EDGE-003-exec] Subprocess cancellation during active execution ──
    with tc.subTest("RETRY-EDGE-003-exec: cancellation during active execution terminates process group and cleans up"):
        kill_calls_exec: list[tuple[int, Any]] = []

        exec_proc = AsyncMock()
        exec_proc.pid = 9999
        exec_proc.returncode = None
        exec_proc.wait = AsyncMock(return_value=0)
        exec_transport = AsyncMock()
        exec_transport.is_closing = lambda: False
        exec_transport.close = AsyncMock()
        exec_proc._transport = exec_transport

        async def hanging_readline() -> bytes:
            await asyncio.sleep(10.0)
            return b""

        exec_proc.stdout.readline = AsyncMock(side_effect=hanging_readline)
        exec_proc.stderr.read = AsyncMock(return_value=b"")

        async def launcher_exec(*args: Any, **kwargs: Any) -> AsyncMock:
            return exec_proc

        runner_exec = TurnRunner(process_launcher=launcher_exec)
        runner_exec._kill_process_group = lambda pid, sig: kill_calls_exec.append((pid, sig))

        sink_exec = InMemoryProgressSink()
        session_exec = TurnSession(chat_id=1, thread_id=2)

        exec_task = asyncio.create_task(
            runner_exec.run_turn_with_failover(
                prompt="Test active exec cancellation",
                session=session_exec,
                sink=sink_exec,
            )
        )

        await asyncio.sleep(0.05)
        exec_task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await exec_task

        assert (9999, signal.SIGTERM) in kill_calls_exec
        assert exec_transport.close.called
        assert exec_proc.wait.called
        assert runner_exec.active_proc is None

    # ── [PANIC-ESC-001] Fleet Exhaustion triggers when auto_rotate returns success=False ──
    with tc.subTest("PANIC-ESC-001: Fleet Exhaustion triggers and executes Panic Event escalation protocol"):
        stream_exhaustion = [
            b'{"event": "init", "conversation_id": "conv-panic-001"}\n',
            b'{"error": {"message": "RESOURCE_EXHAUSTED: Rate limit reached for model gemini-1.5-pro"}}\n',
        ]

        async def launcher_panic(*args: Any, **kwargs: Any) -> AsyncMock:
            proc = AsyncMock()
            proc.pid = 5501
            proc.returncode = 1
            proc.wait = AsyncMock(return_value=1)

            lines = list(stream_exhaustion)
            async def readline() -> bytes:
                if lines:
                    return lines.pop(0)
                return b""

            proc.stdout.readline = AsyncMock(side_effect=readline)
            proc.stderr.read = AsyncMock(return_value=b"")
            transport_mock = AsyncMock()
            transport_mock.is_closing = lambda: False
            transport_mock.close = AsyncMock()
            proc._transport = transport_mock
            return proc

        mock_exhausted_rotation = RotationResult(
            success=False,
            new_account=None,
            previous_account="acc1",
            model="gemini",
            message="All accounts exhausted for model 'gemini'",
        )

        mock_failover_panic = AsyncMock(return_value=mock_exhausted_rotation)
        mock_panic_handler = AsyncMock(return_value="⚠️ Fleet Quota Exhausted. Earliest reset in 20m.")

        runner_panic = TurnRunner(
            process_launcher=launcher_panic,
            failover_handler=mock_failover_panic,
            panic_handler=mock_panic_handler,
            total_accounts=3,
        )

        sink_panic = InMemoryProgressSink()
        session_panic = TurnSession(chat_id=10, thread_id=20, conversation_id="conv-panic-001", model="gemini")

        result_panic = await runner_panic.run_turn_with_failover(
            prompt="Hello after exhaustion",
            session=session_panic,
            sink=sink_panic,
            model="gemini",
        )

        # 1. auto_rotate_on_exhaustion / failover invoked
        assert mock_failover_panic.await_count == 1, (
            f"PANIC-ESC-001: Expected 1 failover invocation, got {mock_failover_panic.await_count}"
        )

        # 2. TurnRunner declares a state of Fleet Exhaustion
        assert runner_panic.fleet_exhausted is True, "PANIC-ESC-001: runner.fleet_exhausted must be True"
        assert runner_panic.is_fleet_exhausted is True, "PANIC-ESC-001: runner.is_fleet_exhausted must be True"
        assert result_panic.is_fleet_exhausted is True, "PANIC-ESC-001: result.is_fleet_exhausted must be True"
        assert result_panic.is_error is True, "PANIC-ESC-001: result.is_error must be True"
        assert result_panic.is_quota_exhausted is True, "PANIC-ESC-001: result.is_quota_exhausted must be True"

        # 3. Triggers the Panic Event escalation protocol
        assert mock_panic_handler.await_count == 1, (
            f"PANIC-ESC-001: Expected 1 panic escalation call, got {mock_panic_handler.await_count}"
        )
        _, panic_kwargs = mock_panic_handler.call_args
        assert panic_kwargs.get("model") == "gemini", "PANIC-ESC-001: Model must be passed to panic handler"
        assert panic_kwargs.get("rotation_result") == mock_exhausted_rotation, (
            "PANIC-ESC-001: RotationResult must be passed to panic handler"
        )

        # 4. Halts retry loop immediately without launching a second subprocess
        assert len(sink_panic.errors) >= 1, "PANIC-ESC-001: ProgressSink must receive error notification"

    # ── [PANIC-ESC-001-direct] Direct switcher_api soft-import integration ──
    with tc.subTest("PANIC-ESC-001-direct: trigger_failover soft-import calls switcher_api and declares fleet exhaustion"):
        from unittest.mock import MagicMock, patch

        mock_api = MagicMock()
        mock_api.auto_rotate_on_exhaustion.return_value = RotationResult(
            success=False,
            new_account=None,
            previous_account="acc-alpha",
            model="gemini",
            message="All accounts exhausted for model 'gemini'",
        )
        mock_pkg = MagicMock()
        mock_pkg.api = mock_api

        runner_direct = TurnRunner(process_launcher=AsyncMock(), failover_handler=None)

        with patch.dict("sys.modules", {"agy_switcher": mock_pkg, "agy_switcher.api": mock_api}):
            rotation_res = await runner_direct.trigger_failover(model="gemini")

            mock_api.auto_rotate_on_exhaustion.assert_called_once_with(model="gemini", reload_server=False)
            assert rotation_res.success is False
            assert runner_direct.fleet_exhausted is True
            assert runner_direct.is_fleet_exhausted is True


@pytest.mark.asyncio
async def test_panic_event_dispatch_and_user_message(tmp_path: Path) -> None:
    """[PANIC-ESC-002] & [PANIC-ESC-003] Panic Event Dispatch and agy-memory Failure Reflection.

    - [PANIC-ESC-002]: Record Panic Event in agy-memory store with Category.FAILURE and 0.9 confidence.
    - [PANIC-ESC-003]: User message formats earliest reset ETA and countdown.
    - [PANIC-ESC-004]: Debouncing within window updates existing failure record without duplicating rows.
    - [PANIC-ERR-001]: Graceful degradation when agy-memory is not installed.
    - [PANIC-ERR-002]: SQLite operational error / locked db handled safely.
    - [PANIC-ERR-003]: Corrupt quota cache falls back to default wait notice.
    - [PANIC-EDGE-001]: Multiple model families in fleet summary.
    - [PANIC-EDGE-002]: Missing or indefinite reset timestamps do not display 'None'.
    """
    import sys
    import unittest
    from unittest.mock import MagicMock, patch

    try:
        from agy_memory.core.models import Category, MemoryRecord
        from agy_memory.storage.store import MemoryStore
    except ImportError:
        sys.path.insert(0, "/srv/agy-workspaces/booster/agy-memory/src")
        from agy_memory.core.models import Category, MemoryRecord
        from agy_memory.storage.store import MemoryStore

    try:
        from agy_switcher.models import FleetQuotaSummary, RotationResult  # noqa: F401
    except ImportError:
        sys.path.insert(0, "/srv/agy-workspaces/booster/agy-switcher/scripts")
        from agy_switcher.models import FleetQuotaSummary

    tc = unittest.TestCase()

    # ── [PANIC-ESC-002] agy-memory SQLite store insertion ──
    with tc.subTest("PANIC-ESC-002: Panic Event recorded in agy-memory with structured Failure Report"):
        test_db = tmp_path / "store.db"
        runner = TurnRunner(
            process_launcher=AsyncMock(),
            failover_handler=None,
            panic_handler=None,
            memory_db_path=test_db,
        )

        mock_summary = FleetQuotaSummary(
            total_accounts=2,
            active_account="acc1",
            accounts={
                "acc1": {"reset_time": "14:30 UTC", "remaining_minutes": 20},
                "acc2": {"reset_time": "17:00 UTC", "remaining_minutes": 170},
            },
            model="gemini",
            timestamp=1730902200.0,
        )

        with patch("src.turn_runner.get_fleet_summary", return_value=mock_summary):
            msg = await runner.dispatch_panic_event(
                model="gemini",
                memory_db_path=test_db,
            )

        assert runner.fleet_exhausted is True
        assert runner.is_fleet_exhausted is True

        # Verify record in SQLite store
        store = MemoryStore(db_path=test_db)
        try:
            records = store.search("Fleet Quota Exhaustion", limit=5)
            assert len(records) >= 1, "PANIC-ESC-002: Expected failure record inserted in agy-memory"
            rec = records[0].record
            assert rec.category == "failure" or rec.category == Category.FAILURE
            assert rec.confidence == 0.9
            assert set(rec.tags) == {"fleet_exhaustion", "quota", "panic_event"}
            assert rec.content.startswith("[Fleet Quota Exhaustion] All registered vault accounts are exhausted or in cooldown.")
        finally:
            store.close()

    # ── [PANIC-ESC-003] Consolidated user message displays earliest reset ETA and countdown ──
    with tc.subTest("PANIC-ESC-003: Formatted user message informs user with earliest reset ETA"):
        mock_summary = FleetQuotaSummary(
            total_accounts=2,
            active_account="acc1",
            accounts={
                "acc1": {"reset_time": "14:30 UTC", "remaining_minutes": 20},
                "acc2": {"reset_time": "17:00 UTC", "remaining_minutes": 170},
            },
            model="gemini",
            timestamp=1730902200.0,
        )

        runner = TurnRunner(process_launcher=AsyncMock())
        msg = runner.format_fleet_exhaustion_message(summary=mock_summary, model="gemini")
        expected_msg = "⚠️ Seluruh kuota akun sedang dalam masa tunggu. Kuota diperkirakan pulih pada pk 14:30 (20 menit lagi)."
        assert msg == expected_msg, f"PANIC-ESC-003: Expected {expected_msg!r}, got {msg!r}"

    # ── [PANIC-ESC-004] Panic Event debouncing within cooldown window ──
    with tc.subTest("PANIC-ESC-004: Debouncing updates existing record instead of creating duplicate"):
        test_db_debounce = tmp_path / "debounce_store.db"
        runner_db = TurnRunner(process_launcher=AsyncMock(), memory_db_path=test_db_debounce)

        mock_summary = FleetQuotaSummary(
            total_accounts=1,
            active_account="acc1",
            accounts={"acc1": {"reset_time": "14:30 UTC", "remaining_minutes": 20}},
            model="gemini",
            timestamp=1730902200.0,
        )

        with patch("src.turn_runner.get_fleet_summary", return_value=mock_summary):
            await runner_db.dispatch_panic_event(model="gemini", memory_db_path=test_db_debounce)
            await runner_db.dispatch_panic_event(model="gemini", memory_db_path=test_db_debounce)

        store = MemoryStore(db_path=test_db_debounce)
        try:
            records = store.search("Fleet Quota Exhaustion", limit=5)
            assert len(records) == 1, "PANIC-ESC-004: Must debounce duplicate failure events"
            assert "(seen 2x)" in records[0].record.content
        finally:
            store.close()

    # ── [PANIC-ERR-001] Graceful degradation when agy-memory is not installed ──
    with tc.subTest("PANIC-ERR-001: Graceful degradation when agy-memory is not installed"):
        runner_no_mem = TurnRunner(process_launcher=AsyncMock())
        mock_summary = FleetQuotaSummary(
            total_accounts=1,
            active_account="acc1",
            accounts={"acc1": {"reset_time": "14:30 UTC", "remaining_minutes": 20}},
            model="gemini",
            timestamp=1730902200.0,
        )

        with patch("src.turn_runner._get_agy_memory", return_value=(None, None, None)):
            with patch("src.turn_runner.get_fleet_summary", return_value=mock_summary):
                msg = await runner_no_mem.dispatch_panic_event(model="gemini")
                assert msg == "⚠️ Seluruh kuota akun sedang dalam masa tunggu. Kuota diperkirakan pulih pada pk 14:30 (20 menit lagi)."

    # ── [PANIC-ERR-002] SQLite operational error / locked db handled safely ──
    with tc.subTest("PANIC-ERR-002: SQLite locked db caught gracefully"):
        import sqlite3
        runner_locked = TurnRunner(process_launcher=AsyncMock())
        mock_store_cls = MagicMock(side_effect=sqlite3.OperationalError("database is locked"))

        with patch("src.turn_runner._get_agy_memory", return_value=(Category, MemoryRecord, mock_store_cls)):
            mock_summary = FleetQuotaSummary(
                total_accounts=1,
                active_account="acc1",
                accounts={"acc1": {"reset_time": "14:30 UTC", "remaining_minutes": 20}},
                model="gemini",
                timestamp=1730902200.0,
            )
            with patch("src.turn_runner.get_fleet_summary", return_value=mock_summary):
                msg = await runner_locked.dispatch_panic_event(model="gemini")
                assert msg == "⚠️ Seluruh kuota akun sedang dalam masa tunggu. Kuota diperkirakan pulih pada pk 14:30 (20 menit lagi)."

    # ── [PANIC-ERR-003] Corrupted or empty quota cache falls back to default message ──
    with tc.subTest("PANIC-ERR-003: Corrupt quota cache falls back to default message"):
        runner_corrupt = TurnRunner(process_launcher=AsyncMock())
        empty_summary = FleetQuotaSummary(
            total_accounts=0,
            active_account=None,
            accounts={},
            model="gemini",
            timestamp=1730902200.0,
        )
        msg = runner_corrupt.format_fleet_exhaustion_message(summary=empty_summary, model="gemini")
        expected_fallback = "⚠️ Seluruh kuota akun sedang habis. Silakan coba kembali dalam beberapa saat atau periksa status dengan /quota."
        assert msg == expected_fallback, f"Expected {expected_fallback!r}, got {msg!r}"

    # ── [PANIC-EDGE-001] Multiple model families exhausted concurrently ──
    with tc.subTest("PANIC-EDGE-001: Independent reset countdown for gemini and claude"):
        multi_summary = FleetQuotaSummary(
            total_accounts=1,
            active_account="acc1",
            accounts={
                "acc1": {
                    "gemini": {"reset_time": "14:30 UTC", "remaining_minutes": 20},
                    "claude": {"reset_time": "16:00 UTC", "remaining_minutes": 110},
                }
            },
            model="all",
            timestamp=1730902200.0,
        )
        runner_edge = TurnRunner(process_launcher=AsyncMock())
        msg_gemini = runner_edge.format_fleet_exhaustion_message(summary=multi_summary, model="gemini")
        assert "14:30" in msg_gemini and "20 menit lagi" in msg_gemini

        msg_claude = runner_edge.format_fleet_exhaustion_message(summary=multi_summary, model="claude")
        assert "16:00" in msg_claude and "1 jam 50 menit lagi" in msg_claude

    # ── [PANIC-EDGE-002] Missing or indefinite reset timestamps ──
    with tc.subTest("PANIC-EDGE-002: Indefinite reset timestamps fall back cleanly without None"):
        indefinite_summary = FleetQuotaSummary(
            total_accounts=1,
            active_account="acc1",
            accounts={"acc1": {"quota": 0.0, "reset_time": None}},
            model="gemini",
            timestamp=1730902200.0,
        )
        runner_indefinite = TurnRunner(process_launcher=AsyncMock())
        msg_indef = runner_indefinite.format_fleet_exhaustion_message(summary=indefinite_summary, model="gemini")
        assert "None" not in msg_indef
        assert msg_indef == "⚠️ Seluruh kuota akun sedang habis. Silakan coba kembali dalam beberapa saat atau periksa status dengan /quota."


@pytest.mark.asyncio
async def test_panic_debouncing_and_memory_absent(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """[PANIC-ESC-004] & [PANIC-ERR-001] Panic debouncing and agy-memory absence graceful degradation.

    - [PANIC-ESC-004]: Panic Event debounced within cooldown window, updating existing failure record timestamp without duplicating rows.
    - [PANIC-ERR-001]: Graceful degradation when agy-memory is not installed, logging exhaustion event to local logs without crashing.
    """
    import datetime
    import logging
    import sys
    import unittest
    from unittest.mock import patch

    try:
        from agy_memory.core.models import Category, MemoryRecord  # noqa: F401
        from agy_memory.storage.store import MemoryStore  # noqa: F401
    except ImportError:
        sys.path.insert(0, "/srv/agy-workspaces/booster/agy-memory/src")
        from agy_memory.core.models import MemoryRecord
        from agy_memory.storage.store import MemoryStore  # noqa: F401

    try:
        from agy_switcher.models import FleetQuotaSummary, RotationResult  # noqa: F401
    except ImportError:
        sys.path.insert(0, "/srv/agy-workspaces/booster/agy-switcher/scripts")
        from agy_switcher.models import FleetQuotaSummary, RotationResult

    tc = unittest.TestCase()

    # ── [PANIC-ESC-004] Panic Event debouncing within cooldown window ──
    with tc.subTest("PANIC-ESC-004: Debounces duplicate failure records within cooldown window and updates timestamp"):
        test_db = tmp_path / "panic_debounce.db"
        runner = TurnRunner(
            process_launcher=AsyncMock(),
            memory_db_path=test_db,
            total_accounts=2,
        )

        mock_summary = FleetQuotaSummary(
            total_accounts=2,
            active_account="acc1",
            accounts={
                "acc1": {"reset_time": "14:30 UTC", "remaining_minutes": 20},
                "acc2": {"reset_time": "17:00 UTC", "remaining_minutes": 170},
            },
            model="gemini",
            timestamp=1730902200.0,
        )

        # 1. GIVEN a Panic Event was recorded 30 seconds ago for Fleet Exhaustion
        past_dt = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=30)
        past_iso = past_dt.isoformat()
        initial_record = MemoryRecord(
            id="panic-rec-30s-ago",
            category="failure",
            confidence=0.9,
            tags=["fleet_exhaustion", "quota", "panic_event"],
            content="[Fleet Quota Exhaustion] All registered vault accounts are exhausted or in cooldown.",
            source_conversation_id="conv-first-message",
            created_at=past_iso,
            updated_at=past_iso,
        )
        store = MemoryStore(db_path=test_db)
        try:
            inserted_id = store.insert(initial_record)
            assert inserted_id == "panic-rec-30s-ago"
            recs = store.get_all_records()
            assert len(recs) == 1
            assert recs[0].updated_at == past_iso
        finally:
            store.close()

        # 2. AND another incoming Telegram message immediately encounters Fleet Exhaustion
        # WHEN the Panic Event dispatcher is invoked
        session_second = TurnSession(
            chat_id=101,
            thread_id=202,
            conversation_id="conv-second-message",
            model="gemini",
        )
        with patch("src.turn_runner.get_fleet_summary", return_value=mock_summary):
            msg = await runner.dispatch_panic_event(
                model="gemini",
                session=session_second,
                memory_db_path=test_db,
            )

        # 3. THEN it checks recent failure timestamps in agy-memory and debounces the insertion,
        # updating the existing failure record's timestamp rather than polluting the database with duplicate rows.
        store = MemoryStore(db_path=test_db)
        try:
            all_records = store.get_all_records()
            assert len(all_records) == 1, f"Expected 1 record after debounce, got {len(all_records)}"
            updated_rec = all_records[0]
            assert updated_rec.id == "panic-rec-30s-ago"
            assert updated_rec.updated_at > past_iso, f"Expected updated_at > {past_iso}, got {updated_rec.updated_at}"
            assert "(seen 2x)" in updated_rec.content
            assert "pk 14:30" in msg and "20 menit lagi" in msg
        finally:
            store.close()

        # 4. Also verify via run_turn_with_failover for an incoming Telegram turn encountering exhaustion
        mock_exhausted_rotation = RotationResult(
            success=False,
            active_account=None,
            previous_account="acc2",
            model="gemini",
            message="All accounts exhausted for model 'gemini'",
        )
        stream_exhaustion = [
            b'{"event": "init", "conversation_id": "conv-stream-004"}\n',
            b'{"error": {"message": "RESOURCE_EXHAUSTED: Rate limit reached for model gemini-1.5-pro"}}\n',
        ]
        async def launcher_exhausted(*args: Any, **kwargs: Any) -> AsyncMock:
            proc = AsyncMock()
            proc.pid = 9101
            proc.returncode = 1
            proc.wait = AsyncMock(return_value=1)
            lines = list(stream_exhaustion)
            async def readline() -> bytes:
                if lines:
                    return lines.pop(0)
                return b""
            proc.stdout.readline = AsyncMock(side_effect=readline)
            proc.stderr.read = AsyncMock(return_value=b"")
            transport = AsyncMock()
            transport.is_closing = lambda: False
            transport.close = lambda: None
            proc._transport = transport
            return proc

        runner_flow = TurnRunner(
            process_launcher=launcher_exhausted,
            failover_handler=AsyncMock(return_value=mock_exhausted_rotation),
            memory_db_path=test_db,
            total_accounts=2,
        )
        sink_flow = InMemoryProgressSink()
        session_third = TurnSession(chat_id=101, thread_id=202, conversation_id="conv-third", model="gemini")

        with patch("src.turn_runner.get_fleet_summary", return_value=mock_summary):
            turn_res = await runner_flow.run_turn_with_failover(
                prompt="Another turn immediately encountering exhaustion",
                session=session_third,
                sink=sink_flow,
                model="gemini",
            )

        assert turn_res.is_fleet_exhausted is True
        assert runner_flow.is_fleet_exhausted is True
        assert "pk 14:30" in turn_res.final_text
        assert len(sink_flow.errors) >= 1

        store = MemoryStore(db_path=test_db)
        try:
            records_flow = store.get_all_records()
            assert len(records_flow) == 1, f"Expected still 1 record, got {len(records_flow)}"
            assert "(seen 3x)" in records_flow[0].content
        finally:
            store.close()

    # ── [PANIC-ERR-001] Graceful degradation when agy-memory is not installed ──
    with tc.subTest("PANIC-ERR-001: Graceful degradation logs warning and delivers ETA message when agy-memory absent"):
        runner_no_mem = TurnRunner(process_launcher=AsyncMock(), total_accounts=2)
        mock_summary = FleetQuotaSummary(
            total_accounts=2,
            active_account="acc1",
            accounts={
                "acc1": {"reset_time": "14:30 UTC", "remaining_minutes": 20},
                "acc2": {"reset_time": "17:00 UTC", "remaining_minutes": 170},
            },
            model="gemini",
            timestamp=1730902200.0,
        )

        with caplog.at_level(logging.WARNING):
            with patch("src.turn_runner._get_agy_memory", return_value=(None, None, None)):
                with patch("src.turn_runner.get_fleet_summary", return_value=mock_summary):
                    msg = await runner_no_mem.dispatch_panic_event(model="gemini")

        assert msg == "⚠️ Seluruh kuota akun sedang dalam masa tunggu. Kuota diperkirakan pulih pada pk 14:30 (20 menit lagi)."
        warning_records = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert any("Fleet Exhaustion declared" in r.message for r in warning_records), (
            "Expected warning log for Fleet Exhaustion declaration"
        )
        assert any("agy-memory is not installed" in r.message for r in warning_records), (
            "Expected warning log for missing agy-memory"
        )

        # Also verify via run_turn_with_failover when agy-memory is not installed
        mock_exhausted_rotation = RotationResult(
            success=False,
            active_account=None,
            previous_account="acc2",
            model="gemini",
            message="All accounts exhausted for model 'gemini'",
        )
        stream_exhaustion_absent = [
            b'{"event": "init", "conversation_id": "conv-absent-001"}\n',
            b'{"error": {"message": "RESOURCE_EXHAUSTED: Rate limit reached"}}\n',
        ]
        async def launcher_absent(*args: Any, **kwargs: Any) -> AsyncMock:
            proc = AsyncMock()
            proc.pid = 9202
            proc.returncode = 1
            proc.wait = AsyncMock(return_value=1)
            lines = list(stream_exhaustion_absent)
            async def readline() -> bytes:
                if lines:
                    return lines.pop(0)
                return b""
            proc.stdout.readline = AsyncMock(side_effect=readline)
            proc.stderr.read = AsyncMock(return_value=b"")
            transport = AsyncMock()
            transport.is_closing = lambda: False
            transport.close = lambda: None
            proc._transport = transport
            return proc

        runner_no_mem_turn = TurnRunner(
            process_launcher=launcher_absent,
            failover_handler=AsyncMock(return_value=mock_exhausted_rotation),
            total_accounts=2,
        )
        sink_no_mem = InMemoryProgressSink()
        session_no_mem = TurnSession(chat_id=301, thread_id=402, conversation_id="conv-no-mem", model="gemini")

        with patch("src.turn_runner._get_agy_memory", return_value=(None, None, None)):
            with patch("src.turn_runner.get_fleet_summary", return_value=mock_summary):
                turn_res = await runner_no_mem_turn.run_turn_with_failover(
                    prompt="Turn when agy-memory is absent",
                    session=session_no_mem,
                    sink=sink_no_mem,
                    model="gemini",
                )

        assert turn_res.is_fleet_exhausted is True
        assert "pk 14:30" in turn_res.final_text
        assert len(sink_no_mem.errors) >= 1
        assert "pk 14:30" in sink_no_mem.errors[0]


@pytest.mark.asyncio
async def test_store_lock_resilience_and_corrupt_cache(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """[PANIC-ERR-002] & [PANIC-ERR-003] Database Lock Resilience and Corrupt Cache Fallback.

    - [PANIC-ERR-002]: When store.db in agy-memory is locked by another process (sqlite3.OperationalError),
      the Panic Event dispatcher catches it with a timeout guard and logs a warning without crashing.
    - [PANIC-ERR-003]: When last_known_quota.json contains corrupt or empty data,
      format_fleet_exhaustion_notice falls back to exact safe default notice and logs a warning.
    """
    import logging
    import sqlite3
    import sys
    import unittest
    from unittest.mock import AsyncMock, MagicMock, patch

    try:
        from agy_memory.core.models import Category, MemoryRecord
        from agy_memory.storage.store import MemoryStore  # noqa: F401
    except ImportError:
        sys.path.insert(0, "/srv/agy-workspaces/booster/agy-memory/src")
        from agy_memory.core.models import Category, MemoryRecord

    try:
        from agy_switcher.models import FleetQuotaSummary, RotationResult  # noqa: F401
        import agy_switcher.api as switcher_api
        from agy_switcher.vault import AgySwitchEngine
    except ImportError:
        sys.path.insert(0, "/srv/agy-workspaces/booster/agy-switcher/scripts")
        from agy_switcher.models import FleetQuotaSummary, RotationResult
        import agy_switcher.api as switcher_api
        from agy_switcher.vault import AgySwitchEngine

    # Verify Target Seam availability in turn_runner module
    from src.turn_runner import (
        TurnRunner,
        TurnSession,
        InMemoryProgressSink,
        format_fleet_exhaustion_notice,
        format_fleet_exhaustion_message,
    )

    tc = unittest.TestCase()
    safe_default_msg = (
        "⚠️ Seluruh kuota akun sedang habis. Silakan coba kembali dalam beberapa saat atau periksa status dengan /quota."
    )

    # ─────────────────────────────────────────────────────────────────────────
    # SCENARIO [PANIC-ERR-002]: SQLite locked database resilience & timeout guard
    # ─────────────────────────────────────────────────────────────────────────
    with tc.subTest("PANIC-ERR-002: Catches sqlite3.OperationalError database is locked and logs warning"):
        caplog.clear()
        runner = TurnRunner(process_launcher=AsyncMock())
        mock_locked_store = MagicMock(side_effect=sqlite3.OperationalError("database is locked"))

        mock_summary = FleetQuotaSummary(
            total_accounts=2,
            active_account="acc1",
            accounts={
                "acc1": {"reset_time": "15:00 UTC", "remaining_minutes": 30},
            },
            model="gemini",
            timestamp=1730902200.0,
        )

        with caplog.at_level(logging.WARNING):
            with patch("src.turn_runner._get_agy_memory", return_value=(Category, MemoryRecord, mock_locked_store)):
                with patch("src.turn_runner.get_fleet_summary", return_value=mock_summary):
                    msg = await runner.dispatch_panic_event(model="gemini")

        assert "pk 15:00" in msg and "30 menit lagi" in msg
        assert any(
            "database is locked" in r.message or "database locked" in r.message
            for r in caplog.records
            if r.levelno == logging.WARNING
        ), "Expected warning log for database lock"

    with tc.subTest("PANIC-ERR-002: Timeout guard catches slow/hanging store insertion"):
        caplog.clear()
        runner_timeout = TurnRunner(
            process_launcher=AsyncMock(),
            memory_lock_timeout=0.05,
        )

        def slow_store_insert(*args: Any, **kwargs: Any) -> Any:
            import time
            time.sleep(0.2)
            return "delayed-id"

        mock_slow_store_cls = MagicMock()
        mock_slow_store_cls.return_value.insert = slow_store_insert

        mock_summary = FleetQuotaSummary(
            total_accounts=1,
            active_account="acc1",
            accounts={"acc1": {"reset_time": "15:00 UTC", "remaining_minutes": 30}},
            model="gemini",
            timestamp=1730902200.0,
        )

        with caplog.at_level(logging.WARNING):
            with patch("src.turn_runner._get_agy_memory", return_value=(Category, MemoryRecord, mock_slow_store_cls)):
                with patch("src.turn_runner.get_fleet_summary", return_value=mock_summary):
                    msg = await runner_timeout.dispatch_panic_event(model="gemini")

        assert "pk 15:00" in msg
        assert any(
            "timed out" in r.message.lower() or "timeout" in r.message.lower()
            for r in caplog.records
            if r.levelno == logging.WARNING
        ), "Expected warning log for timeout guard trigger"

    with tc.subTest("PANIC-ERR-002: TurnRunner flow completes without crashing when store is locked"):
        mock_locked_store_cls = MagicMock(side_effect=sqlite3.OperationalError("database is locked"))
        mock_exhausted_rotation = RotationResult(
            success=False,
            active_account=None,
            previous_account="acc1",
            model="gemini",
            message="Fleet quota exhausted",
        )
        stream_chunks = [
            b'{"event": "init", "conversation_id": "conv-locked-db"}\n',
            b'{"error": {"message": "RESOURCE_EXHAUSTED: Rate limit reached"}}\n',
        ]
        async def launcher_mock(*args: Any, **kwargs: Any) -> AsyncMock:
            proc = AsyncMock()
            proc.pid = 9301
            proc.returncode = 1
            proc.wait = AsyncMock(return_value=1)
            lines = list(stream_chunks)
            async def readline() -> bytes:
                if lines:
                    return lines.pop(0)
                return b""
            proc.stdout.readline = AsyncMock(side_effect=readline)
            proc.stderr.read = AsyncMock(return_value=b"")
            transport = AsyncMock()
            transport.is_closing = lambda: False
            transport.close = lambda: None
            proc._transport = transport
            return proc

        runner_flow = TurnRunner(
            process_launcher=launcher_mock,
            failover_handler=AsyncMock(return_value=mock_exhausted_rotation),
            total_accounts=2,
        )
        sink = InMemoryProgressSink()
        session = TurnSession(chat_id=777, thread_id=888, conversation_id="conv-locked", model="gemini")

        with patch("src.turn_runner._get_agy_memory", return_value=(Category, MemoryRecord, mock_locked_store_cls)):
            with patch("src.turn_runner.get_fleet_summary", return_value=mock_summary):
                result = await runner_flow.run_turn_with_failover(
                    prompt="Test store lock resilience during turn completion",
                    session=session,
                    sink=sink,
                    model="gemini",
                )

        assert result.is_fleet_exhausted is True
        assert result.is_error is True
        assert "pk 15:00" in result.final_text
        assert len(sink.errors) >= 1
        assert "pk 15:00" in sink.errors[0]

    # ─────────────────────────────────────────────────────────────────────────
    # SCENARIO [PANIC-ERR-003]: Corrupted or empty quota cache fallback
    # ─────────────────────────────────────────────────────────────────────────
    with tc.subTest("PANIC-ERR-003: format_fleet_exhaustion_notice function and method seam parity"):
        assert callable(format_fleet_exhaustion_notice)
        assert callable(format_fleet_exhaustion_message)
        runner_instance = TurnRunner(process_launcher=AsyncMock())
        assert hasattr(runner_instance, "format_fleet_exhaustion_notice")
        assert callable(runner_instance.format_fleet_exhaustion_notice)

    with tc.subTest("PANIC-ERR-003: Corrupt cache JSON in vault falls back to default message and logs warning"):
        caplog.clear()
        vault_dir = tmp_path / "vault_corrupt"
        cache_dir = vault_dir / "cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache_file = cache_dir / "last_known_quota.json"
        cache_file.write_text("CORRUPTED_NON_JSON_DATA{{{###", encoding="utf-8")

        accounts_dir = vault_dir / "accounts"
        acc1_dir = accounts_dir / "acc1"
        acc1_dir.mkdir(parents=True, exist_ok=True)
        (acc1_dir / "token.json").write_text('{"access_token": "tok1"}', encoding="utf-8")

        custom_engine = AgySwitchEngine(vault_dir=vault_dir)
        custom_engine.set_active_name("acc1")

        with caplog.at_level(logging.WARNING):
            corrupt_summary = switcher_api.get_fleet_quota_summary(model="gemini", engine=custom_engine)
            msg = format_fleet_exhaustion_notice(summary=corrupt_summary, model="gemini")

        assert msg == safe_default_msg, f"Expected {safe_default_msg!r}, got {msg!r}"
        assert any(
            "corrupt" in r.message.lower() or "numeric reset timestamp" in r.message.lower()
            for r in caplog.records
            if r.levelno == logging.WARNING
        ), "Expected warning log for corrupt cache parsing failure"

    with tc.subTest("PANIC-ERR-003: Empty cache file in vault falls back to default message and logs warning"):
        caplog.clear()
        vault_empty = tmp_path / "vault_empty"
        cache_empty_dir = vault_empty / "cache"
        cache_empty_dir.mkdir(parents=True, exist_ok=True)
        cache_empty_file = cache_empty_dir / "last_known_quota.json"
        cache_empty_file.write_text("", encoding="utf-8")

        accounts_empty_dir = vault_empty / "accounts"
        acc1_e_dir = accounts_empty_dir / "acc1"
        acc1_e_dir.mkdir(parents=True, exist_ok=True)
        (acc1_e_dir / "token.json").write_text('{"access_token": "tok1"}', encoding="utf-8")

        engine_empty = AgySwitchEngine(vault_dir=vault_empty)
        engine_empty.set_active_name("acc1")

        with caplog.at_level(logging.WARNING):
            empty_summary = switcher_api.get_fleet_quota_summary(model="gemini", engine=engine_empty)
            msg = format_fleet_exhaustion_notice(summary=empty_summary, model="gemini")

        assert msg == safe_default_msg, f"Expected {safe_default_msg!r}, got {msg!r}"
        assert any(
            "empty" in r.message.lower() or "numeric reset timestamp" in r.message.lower()
            for r in caplog.records
            if r.levelno == logging.WARNING
        ), "Expected warning log for empty cache file fallback"

    with tc.subTest("PANIC-ERR-003: TurnRunner flow outputs safe default notice when cache is corrupt"):
        mock_exhausted_rotation = RotationResult(
            success=False,
            active_account=None,
            previous_account="acc1",
            model="gemini",
            message="All accounts exhausted",
        )
        stream_chunks = [
            b'{"event": "init", "conversation_id": "conv-corrupt-cache"}\n',
            b'{"error": {"message": "RESOURCE_EXHAUSTED"}}\n',
        ]
        async def launcher_corrupt(*args: Any, **kwargs: Any) -> AsyncMock:
            proc = AsyncMock()
            proc.pid = 9401
            proc.returncode = 1
            proc.wait = AsyncMock(return_value=1)
            lines = list(stream_chunks)
            async def readline() -> bytes:
                if lines:
                    return lines.pop(0)
                return b""
            proc.stdout.readline = AsyncMock(side_effect=readline)
            proc.stderr.read = AsyncMock(return_value=b"")
            transport = AsyncMock()
            transport.is_closing = lambda: False
            transport.close = lambda: None
            proc._transport = transport
            return proc

        runner_corrupt = TurnRunner(
            process_launcher=launcher_corrupt,
            failover_handler=AsyncMock(return_value=mock_exhausted_rotation),
            total_accounts=2,
        )
        sink_corrupt = InMemoryProgressSink()
        session_corrupt = TurnSession(chat_id=999, thread_id=111, conversation_id="conv-corrupt", model="gemini")

        corrupt_summary = FleetQuotaSummary(
            total_accounts=1,
            active_account="acc1",
            accounts={"acc1": {}},
            model="gemini",
            timestamp=1730902200.0,
        )

        with patch("src.turn_runner.get_fleet_summary", return_value=corrupt_summary):
            res = await runner_corrupt.run_turn_with_failover(
                prompt="Prompt encountering exhaustion with corrupt cache",
                session=session_corrupt,
                sink=sink_corrupt,
                model="gemini",
            )

        assert res.is_fleet_exhausted is True
        assert res.is_error is True
        assert res.final_text == safe_default_msg
        assert len(sink_corrupt.errors) >= 1
        assert sink_corrupt.errors[0] == safe_default_msg

    with tc.subTest("PANIC-ERR-002: SQLite database busy, table locked, and disk I/O error variants handled safely"):
        caplog.clear()
        runner_err_variants = TurnRunner(process_launcher=AsyncMock())
        sqlite_variants = [
            sqlite3.OperationalError("database table is locked: memory_records"),
            sqlite3.OperationalError("database is busy"),
            sqlite3.DatabaseError("disk I/O error"),
            sqlite3.DatabaseError("database disk image is malformed"),
        ]

        for err in sqlite_variants:
            caplog.clear()
            mock_err_store = MagicMock(side_effect=err)
            with caplog.at_level(logging.WARNING):
                with patch("src.turn_runner._get_agy_memory", return_value=(Category, MemoryRecord, mock_err_store)):
                    with patch("src.turn_runner.get_fleet_summary", return_value=mock_summary):
                        msg = await runner_err_variants.dispatch_panic_event(model="gemini")
            assert "pk 15:00" in msg
            assert any(
                "database locked" in r.message.lower() or "error" in r.message.lower()
                for r in caplog.records
                if r.levelno == logging.WARNING
            ), f"Expected warning log for {err}"

    with tc.subTest("PANIC-ERR-003: Quota cache edge cases (whitespace, non-dict JSON, malformed timestamps)"):
        cache_edge_cases = [
            # Whitespace cache
            ("   \n\t  ", "whitespace cache"),
            # Non-dict JSON payloads
            ('["corrupted", "list"]', "list json"),
            ('"plain string json"', "string json"),
            ("12345", "integer json"),
        ]

        for payload, label in cache_edge_cases:
            caplog.clear()
            vault_sub = tmp_path / f"vault_{label.replace(' ', '_')}"
            cache_sub = vault_sub / "cache"
            cache_sub.mkdir(parents=True, exist_ok=True)
            (cache_sub / "last_known_quota.json").write_text(payload, encoding="utf-8")

            acc_dir = vault_sub / "accounts" / "acc1"
            acc_dir.mkdir(parents=True, exist_ok=True)
            (acc_dir / "token.json").write_text('{"access_token": "tok"}', encoding="utf-8")

            engine_sub = AgySwitchEngine(vault_dir=vault_sub)
            engine_sub.set_active_name("acc1")

            with caplog.at_level(logging.WARNING):
                sum_obj = switcher_api.get_fleet_quota_summary(model="gemini", engine=engine_sub)
                msg = format_fleet_exhaustion_notice(summary=sum_obj, model="gemini")

            assert msg == safe_default_msg, f"Failed for {label}: expected default message, got {msg!r}"

    with tc.subTest("PANIC-ERR-003: Malformed timestamps and accounts structures in format_fleet_exhaustion_notice"):
        malformed_summaries = [
            # Invalid hour / minute
            FleetQuotaSummary(1, "acc1", {"acc1": {"reset_time": "99:99"}}, "gemini", 1730902200.0),
            FleetQuotaSummary(1, "acc1", {"acc1": {"reset_time": "25:00"}}, "gemini", 1730902200.0),
            # Non-finite or extreme timestamps
            FleetQuotaSummary(1, "acc1", {"acc1": {"reset_time": float("nan")}}, "gemini", 1730902200.0),
            FleetQuotaSummary(1, "acc1", {"acc1": {"reset_time": float("inf")}}, "gemini", 1730902200.0),
            FleetQuotaSummary(1, "acc1", {"acc1": {"reset_time": 1e25}}, "gemini", 1730902200.0),
            FleetQuotaSummary(1, "acc1", {"acc1": {"reset_time": -500}}, "gemini", 1730902200.0),
            # Empty / whitespace / None values
            FleetQuotaSummary(1, "acc1", {"acc1": {"reset_time": "   "}}, "gemini", 1730902200.0),
            FleetQuotaSummary(1, "acc1", {"acc1": {"reset_time": None}}, "gemini", 1730902200.0),
            # Malformed accounts shapes
            FleetQuotaSummary(1, "acc1", {"acc1": None}, "gemini", 1730902200.0),
            FleetQuotaSummary(1, "acc1", {"acc1": "not-a-dict"}, "gemini", 1730902200.0),
            # Non-dict / corrupted summaries passed directly
            "corrupted_summary_string",
            ["corrupted", "list"],
            42,
            None,
            {"accounts": "not-a-dict"},
            {"accounts": []},
        ]

        for malformed in malformed_summaries:
            caplog.clear()
            with caplog.at_level(logging.WARNING):
                if malformed is None:
                    with patch("src.turn_runner.get_fleet_summary", return_value=None):
                        msg = format_fleet_exhaustion_notice(summary=malformed, model="gemini")
                else:
                    msg = format_fleet_exhaustion_notice(summary=malformed, model="gemini")
            assert msg == safe_default_msg, f"Failed for {malformed!r}: expected safe default message, got {msg!r}"


async def test_post_reset_recovery_and_concurrent_debounce(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Verify post-reset natural turn recovery and serialized concurrent panic event debouncing.

    Acceptance criteria:
    - [PANIC-EDGE-003]: Subsequent turn recovery after earliest reset ETA elapses.
    - [PANIC-EDGE-004]: Concurrent fleet exhaustion turns debounce panic event without race conditions or duplicate records.
    """
    import asyncio
    import datetime
    import logging
    import sys
    import unittest
    from unittest.mock import AsyncMock, patch

    try:
        from agy_memory.storage.store import MemoryStore
    except ImportError:
        sys.path.insert(0, "/srv/agy-workspaces/booster/agy-memory/src")
        from agy_memory.storage.store import MemoryStore

    try:
        from agy_switcher.models import FleetQuotaSummary, RotationResult  # noqa: F401
    except ImportError:
        sys.path.insert(0, "/srv/agy-workspaces/booster/agy-switcher/scripts")
        from agy_switcher.models import FleetQuotaSummary, RotationResult

    tc = unittest.TestCase()

    # ── [PANIC-EDGE-003] Subsequent turn recovery after earliest reset ETA elapses ──
    with tc.subTest("PANIC-EDGE-003: Natural turn recovery succeeds after reset ETA elapses"):
        exhausted_summary = FleetQuotaSummary(
            total_accounts=1,
            active_account="acc1",
            accounts={"acc1": {"reset_time": "14:30 UTC", "remaining_minutes": 20}},
            model="gemini",
            timestamp=1730902200.0,
        )
        mock_exhausted_rotation = RotationResult(
            success=False,
            active_account=None,
            previous_account="acc1",
            model="gemini",
            message="All accounts exhausted for model 'gemini'",
        )

        mock_failover_handler = AsyncMock(return_value=mock_exhausted_rotation)
        mock_panic_handler = AsyncMock()

        # Turn 1 launcher: outputs RESOURCE_EXHAUSTED
        stream_exhaustion = [
            b'{"event": "init", "conversation_id": "conv-exhausted"}\n',
            b'{"error": {"message": "RESOURCE_EXHAUSTED"}}\n',
        ]
        async def launcher_turn1(*args: Any, **kwargs: Any) -> AsyncMock:
            proc = AsyncMock()
            proc.pid = 9101
            proc.returncode = 1
            proc.wait = AsyncMock(return_value=1)
            lines = list(stream_exhaustion)
            async def readline() -> bytes:
                if lines:
                    return lines.pop(0)
                return b""
            proc.stdout.readline = AsyncMock(side_effect=readline)
            err_done = False
            async def read_err(*a: Any, **k: Any) -> bytes:
                nonlocal err_done
                if err_done:
                    return b""
                err_done = True
                return b"RESOURCE_EXHAUSTED"
            proc.stderr.read = AsyncMock(side_effect=read_err)
            transport = AsyncMock()
            transport.is_closing = lambda: False
            transport.close = lambda: None
            proc._transport = transport
            return proc

        runner = TurnRunner(
            process_launcher=launcher_turn1,
            failover_handler=mock_failover_handler,
            panic_handler=mock_panic_handler,
            total_accounts=1,
        )
        session_turn1 = TurnSession(chat_id=1, thread_id=1, conversation_id="conv-t1", model="gemini")
        sink_turn1 = InMemoryProgressSink()

        with patch("src.turn_runner.get_fleet_summary", return_value=exhausted_summary):
            res1 = await runner.run_turn_with_failover(
                prompt="First turn encountering exhaustion",
                session=session_turn1,
                sink=sink_turn1,
                model="gemini",
            )

        assert res1.is_fleet_exhausted is True
        assert runner.fleet_exhausted is True
        assert mock_failover_handler.await_count == 1
        assert mock_panic_handler.await_count == 1

        # 2. AND a new turn arrives at 14:35 after quota has naturally replenished
        mock_failover_handler.reset_mock()
        mock_panic_handler.reset_mock()

        stream_success = [
            b'{"event": "init", "conversation_id": "conv-recovered"}\n',
            b'{"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "Recovered response from naturally replenished quota"}}\n',
        ]
        async def launcher_turn2(*args: Any, **kwargs: Any) -> AsyncMock:
            proc = AsyncMock()
            proc.pid = 9102
            proc.returncode = 0
            proc.wait = AsyncMock(return_value=0)
            lines = list(stream_success)
            async def readline() -> bytes:
                if lines:
                    return lines.pop(0)
                return b""
            proc.stdout.readline = AsyncMock(side_effect=readline)
            proc.stderr.read = AsyncMock(return_value=b"")
            transport = AsyncMock()
            transport.is_closing = lambda: False
            transport.close = lambda: None
            proc._transport = transport
            return proc

        runner.process_launcher = launcher_turn2
        session_turn2 = TurnSession(chat_id=1, thread_id=1, conversation_id="conv-t2", model="gemini")
        sink_turn2 = InMemoryProgressSink()

        # WHEN TurnRunner executes the turn at 14:35
        res2 = await runner.run_turn_with_failover(
            prompt="New turn at 14:35 after replenishment",
            session=session_turn2,
            sink=sink_turn2,
            model="gemini",
        )

        # THEN the initial invocation succeeds without errors
        assert res2.is_error is False, f"Expected is_error=False, got {res2.is_error} with text {res2.final_text}"
        assert res2.is_fleet_exhausted is False, "Expected is_fleet_exhausted=False on replenished turn"
        assert runner.fleet_exhausted is False, "Expected runner.fleet_exhausted to reset to False on successful turn"
        assert "Recovered response from naturally replenished quota" in res2.final_text
        # AND no failover or panic events are triggered
        assert mock_failover_handler.await_count == 0, "No failover should be triggered on recovered turn"
        assert mock_panic_handler.await_count == 0, "No panic handler should be triggered on recovered turn"
        assert "⚠️" not in res2.final_text

    # ── [PANIC-EDGE-004] Concurrent turns debouncing panic event without race conditions ──
    with tc.subTest("PANIC-EDGE-004: Concurrent fleet exhaustion turns debounce panic event without race conditions"):
        caplog.clear()
        test_db = tmp_path / "concurrent_panic_debounce.db"
        mock_summary = FleetQuotaSummary(
            total_accounts=2,
            active_account="acc1",
            accounts={
                "acc1": {"reset_time": "14:30 UTC", "remaining_minutes": 20},
                "acc2": {"reset_time": "14:40 UTC", "remaining_minutes": 30},
            },
            model="gemini",
            timestamp=1730902200.0,
        )

        runner_concurrent = TurnRunner(
            process_launcher=AsyncMock(),
            memory_db_path=test_db,
            total_accounts=2,
        )

        ref_time = datetime.datetime.now(datetime.timezone.utc)

        # Two concurrent turns experience Fleet Exhaustion within 10ms of each other
        async def concurrent_turn_task(task_id: int, delay_ms: float) -> str:
            if delay_ms > 0:
                await asyncio.sleep(delay_ms / 1000.0)
            session = TurnSession(
                chat_id=100 + task_id,
                thread_id=200 + task_id,
                conversation_id=f"conv-concurrent-{task_id}",
                model="gemini",
            )
            return await runner_concurrent.dispatch_panic_event(
                model="gemini",
                session=session,
                memory_db_path=test_db,
                reference_time=ref_time + datetime.timedelta(milliseconds=delay_ms),
            )

        with caplog.at_level(logging.WARNING):
            with patch("src.turn_runner.get_fleet_summary", return_value=mock_summary):
                msg1, msg2 = await asyncio.gather(
                    concurrent_turn_task(1, 0.0),
                    concurrent_turn_task(2, 5.0),  # Dispatched within 10ms (5ms)
                )

        assert "pk 14:30" in msg1 and "20 menit lagi" in msg1
        assert "pk 14:30" in msg2 and "20 menit lagi" in msg2

        # THEN the debounce logic serializes the check against store.db
        # AND exactly one Panic Event record is persisted without primary key collisions or duplicate logs
        store = MemoryStore(db_path=test_db)
        try:
            records = store.get_all_records()
            assert len(records) == 1, f"PANIC-EDGE-004: Expected exactly 1 persisted Panic Event record, got {len(records)}"
            assert "(seen 2x)" in records[0].content, f"Expected '(seen 2x)' in record content, got {records[0].content!r}"
            assert records[0].tags == ["fleet_exhaustion", "quota", "panic_event"]
        finally:
            store.close()

        # Verify duplicate warning logs were suppressed/debounced
        warning_logs = [r for r in caplog.records if r.levelno == logging.WARNING and "Fleet Exhaustion declared" in r.message]
        assert len(warning_logs) == 1, f"Expected exactly 1 Fleet Exhaustion warning log, got {len(warning_logs)}"

    with tc.subTest("PANIC-EDGE-004: 5 concurrent turns within 10ms serialize check against store.db"):
        caplog.clear()
        test_db_multi = tmp_path / "multi_concurrent_panic.db"
        runner_multi = TurnRunner(
            process_launcher=AsyncMock(),
            memory_db_path=test_db_multi,
            total_accounts=2,
        )

        ref_multi = datetime.datetime.now(datetime.timezone.utc)

        async def multi_task(i: int) -> str:
            # Stagger randomly within 10ms (0ms to 9ms)
            delay = (i * 2.0)
            if delay > 0:
                await asyncio.sleep(delay / 1000.0)
            sess = TurnSession(chat_id=200 + i, thread_id=300 + i, conversation_id=f"conv-multi-{i}", model="gemini")
            return await runner_multi.dispatch_panic_event(
                model="gemini",
                session=sess,
                memory_db_path=test_db_multi,
                reference_time=ref_multi + datetime.timedelta(milliseconds=delay),
            )

        with caplog.at_level(logging.WARNING):
            with patch("src.turn_runner.get_fleet_summary", return_value=mock_summary):
                results = await asyncio.gather(*(multi_task(i) for i in range(5)))

        assert len(results) == 5
        for res_text in results:
            assert "pk 14:30" in res_text

        store_multi = MemoryStore(db_path=test_db_multi)
        try:
            records = store_multi.get_all_records()
            assert len(records) == 1, f"Expected exactly 1 record, got {len(records)}"
            assert "(seen 5x)" in records[0].content, f"Expected (seen 5x), got {records[0].content!r}"
        finally:
            store_multi.close()

        warning_logs_multi = [r for r in caplog.records if r.levelno == logging.WARNING and "Fleet Exhaustion declared" in r.message]
        assert len(warning_logs_multi) == 1, f"Expected exactly 1 warning log across 5 concurrent tasks, got {len(warning_logs_multi)}"

    with tc.subTest("PANIC-EDGE-004: Concurrent run_turn_with_failover tasks debouncing panic event"):
        test_db_flows = tmp_path / "concurrent_flow_panic.db"
        mock_exhausted_rotation = RotationResult(
            success=False,
            active_account=None,
            previous_account="acc1",
            model="gemini",
            message="All accounts exhausted",
        )

        async def concurrent_launcher(*args: Any, **kwargs: Any) -> AsyncMock:
            proc = AsyncMock()
            proc.pid = 9200
            proc.returncode = 1
            proc.wait = AsyncMock(return_value=1)
            lines = [
                b'{"event": "init", "conversation_id": "conv-concurrent-flow"}\n',
                b'{"error": {"message": "RESOURCE_EXHAUSTED"}}\n',
            ]
            async def readline() -> bytes:
                if lines:
                    return lines.pop(0)
                return b""
            proc.stdout.readline = AsyncMock(side_effect=readline)
            err_done = False
            async def read_err(*a: Any, **k: Any) -> bytes:
                nonlocal err_done
                if err_done:
                    return b""
                err_done = True
                return b"RESOURCE_EXHAUSTED"
            proc.stderr.read = AsyncMock(side_effect=read_err)
            transport = AsyncMock()
            transport.is_closing = lambda: False
            transport.close = lambda: None
            proc._transport = transport
            return proc

        runner_flow1 = TurnRunner(
            process_launcher=concurrent_launcher,
            failover_handler=AsyncMock(return_value=mock_exhausted_rotation),
            memory_db_path=test_db_flows,
            total_accounts=1,
        )
        runner_flow2 = TurnRunner(
            process_launcher=concurrent_launcher,
            failover_handler=AsyncMock(return_value=mock_exhausted_rotation),
            memory_db_path=test_db_flows,
            total_accounts=1,
        )

        async def run_flow(r: TurnRunner, task_id: int, delay_ms: float) -> TurnResult:
            if delay_ms > 0:
                await asyncio.sleep(delay_ms / 1000.0)
            sess = TurnSession(chat_id=500 + task_id, thread_id=600 + task_id, conversation_id=f"conv-flow-{task_id}", model="gemini")
            sink = InMemoryProgressSink()
            return await r.run_turn_with_failover(
                prompt=f"Concurrent prompt {task_id}",
                session=sess,
                sink=sink,
                model="gemini",
            )

        with patch("src.turn_runner.get_fleet_summary", return_value=mock_summary):
            f_res1, f_res2 = await asyncio.gather(
                run_flow(runner_flow1, 1, 0.0),
                run_flow(runner_flow2, 2, 4.0),
            )

        assert f_res1.is_fleet_exhausted is True
        assert f_res2.is_fleet_exhausted is True
        assert "pk 14:30" in f_res1.final_text
        assert "pk 14:30" in f_res2.final_text

        store_flows = MemoryStore(db_path=test_db_flows)
        try:
            recs = store_flows.get_all_records()
            assert len(recs) == 1, f"Expected 1 record in shared DB across concurrent runners, got {len(recs)}"
            assert "(seen 2x)" in recs[0].content
        finally:
            store_flows.close()


@pytest.mark.asyncio
async def test_turn_bind_01_turn_runner_resolves_bound_topic_from_db_without_defaulting(
    tmp_path, monkeypatch, mock_process_factory
):
    from src import config, db, projects
    from src.turn_runner import TurnRunner, InMemoryProgressSink, TurnSession

    db_file = tmp_path / "test_gateway.db"
    monkeypatch.setattr(config, "DB_PATH", db_file)
    await db.init_db(db_file)

    ws_root = tmp_path / "workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)
    home_dir = ws_root / "default"
    home_dir.mkdir(parents=True, exist_ok=True)
    marketing_dir = ws_root / "marketing"
    marketing_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_dir)
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    projects.clear_project_cache()

    await db.save_topic(
        chat_id=-1001,
        thread_id=42,
        topic_name="Marketing",
        workspace_path=str(marketing_dir),
    )

    spawned_calls = []
    stream = [
        b'{"event": "result", "result": {"response": "Direct TurnRunner done", "status": "SUCCESS"}}\n',
    ]
    base_launcher = mock_process_factory(stream)

    async def capturing_launcher(*cmd, **kwargs):
        spawned_calls.append({"cmd": list(cmd), "kwargs": kwargs})
        return await base_launcher(*cmd, **kwargs)

    runner = TurnRunner(db_path=db_file, process_launcher=capturing_launcher)
    sess = TurnSession(chat_id=-1001, thread_id=42, workspace_path=None)
    sink = InMemoryProgressSink()

    res = await runner.run_turn(prompt="Direct test", session=sess, sink=sink)
    assert res.is_error is False

    assert len(spawned_calls) == 1
    call = spawned_calls[0]
    cmd = call["cmd"]
    kwargs = call["kwargs"]

    expected_marketing_path = str(marketing_dir.resolve())
    expected_home_path = str(home_dir.resolve())

    assert kwargs.get("cwd") == expected_marketing_path
    assert kwargs.get("cwd") != expected_home_path

    assert "--add-dir" in cmd
    assert cmd[cmd.index("--add-dir") + 1] == expected_marketing_path

    expected_project_id = projects.get_or_create_project_id(expected_marketing_path)
    assert cmd[cmd.index("--project") + 1] == expected_project_id
    assert kwargs["env"]["ANTIGRAVITY_PROJECT_ID"] == expected_project_id


@pytest.mark.asyncio
async def test_turn_bind_02_turn_runner_allowed_workspace_roots_without_fallback(
    tmp_path, monkeypatch, mock_process_factory
):
    from src import config, db
    from src.turn_runner import TurnRunner, InMemoryProgressSink, TurnSession

    db_file = tmp_path / "test_gateway.db"
    monkeypatch.setattr(config, "DB_PATH", db_file)
    await db.init_db(db_file)

    ws_root = tmp_path / "workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)
    home_dir = ws_root / "default"
    home_dir.mkdir(parents=True, exist_ok=True)

    allowed_root = tmp_path / "var_www"
    client_dir = allowed_root / "client-a"
    client_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_dir)
    monkeypatch.setattr(config, "ALLOWED_WORKSPACE_ROOTS", (allowed_root,))
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)

    await db.save_topic(
        chat_id=-1001,
        thread_id=43,
        topic_name="Client A",
        workspace_path=str(client_dir),
    )

    spawned_calls = []
    stream = [
        b'{"event": "result", "result": {"response": "Direct TurnRunner client done", "status": "SUCCESS"}}\n',
    ]
    base_launcher = mock_process_factory(stream)

    async def capturing_launcher(*cmd, **kwargs):
        spawned_calls.append({"cmd": list(cmd), "kwargs": kwargs})
        return await base_launcher(*cmd, **kwargs)

    runner = TurnRunner(db_path=db_file, process_launcher=capturing_launcher)
    sess = TurnSession(chat_id=-1001, thread_id=43, workspace_path=None)
    sink = InMemoryProgressSink()

    res = await runner.run_turn(prompt="Direct client test", session=sess, sink=sink)
    assert res.is_error is False

    assert len(spawned_calls) == 1
    call = spawned_calls[0]
    kwargs = call["kwargs"]

    expected_client_path = str(client_dir.resolve())
    expected_home_path = str(home_dir.resolve())

    assert kwargs.get("cwd") == expected_client_path
    assert kwargs.get("cwd") != expected_home_path


@pytest.mark.asyncio
async def test_edge_turn_bind_01_turn_runner_home_anchor_fallback(
    tmp_path, monkeypatch, mock_process_factory
):
    """[EDGE-TURN-BIND-01]: TurnRunner executes inside config.PROJECT_DIR when workspace_path is None or PROJECT_DIR."""
    from src import config, db, projects
    from src.turn_runner import TurnRunner, InMemoryProgressSink, TurnSession

    db_file = tmp_path / "test_gateway.db"
    monkeypatch.setattr(config, "DB_PATH", db_file)
    await db.init_db(db_file)

    ws_root = tmp_path / "workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)
    home_dir = ws_root / "default"
    home_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_dir)
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    projects.clear_project_cache()

    # Topic in DB has workspace_path=None
    await db.save_topic(
        chat_id=-1001,
        thread_id=50,
        topic_name="Unbound Topic",
        workspace_path=None,
    )

    spawned_calls = []
    stream = [
        b'{"event": "result", "result": {"response": "Home anchor done", "status": "SUCCESS"}}\n',
    ]
    base_launcher = mock_process_factory(stream)

    async def capturing_launcher(*cmd, **kwargs):
        spawned_calls.append({"cmd": list(cmd), "kwargs": kwargs})
        return await base_launcher(*cmd, **kwargs)

    runner = TurnRunner(db_path=db_file, process_launcher=capturing_launcher)
    sess = TurnSession(chat_id=-1001, thread_id=50, workspace_path=None)
    sink = InMemoryProgressSink()

    res = await runner.run_turn(prompt="Unbound turn test", session=sess, sink=sink)
    assert res.is_error is False

    assert len(spawned_calls) == 1
    expected_home_path = str(home_dir.resolve())
    assert spawned_calls[0]["kwargs"].get("cwd") == expected_home_path


@pytest.mark.asyncio
async def test_err_turn_bind_01_turn_runner_deleted_directory_fails_closed(
    tmp_path, monkeypatch, mock_process_factory
):
    """[ERR-TURN-BIND-01]: TurnRunner fails closed when bound directory does not exist, without falling back or recreating."""
    from src import config, db, projects
    from src.turn_runner import TurnRunner, InMemoryProgressSink, TurnSession

    db_file = tmp_path / "test_gateway.db"
    monkeypatch.setattr(config, "DB_PATH", db_file)
    await db.init_db(db_file)

    ws_root = tmp_path / "workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)
    home_dir = ws_root / "default"
    home_dir.mkdir(parents=True, exist_ok=True)
    marketing_dir = ws_root / "marketing"
    # Ensure marketing_dir does NOT exist
    if marketing_dir.exists():
        marketing_dir.rmdir()

    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_dir)
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    projects.clear_project_cache()

    await db.save_topic(
        chat_id=-1001,
        thread_id=42,
        topic_name="Marketing",
        workspace_path=str(marketing_dir),
    )

    spawned_calls = []

    async def capturing_launcher(*cmd, **kwargs):
        spawned_calls.append({"cmd": list(cmd), "kwargs": kwargs})
        proc = AsyncMock()
        proc.pid = 99992
        proc.returncode = 0
        proc.wait = AsyncMock(return_value=0)
        proc.stdout.readline = AsyncMock(return_value=b"")
        proc.stderr.read = AsyncMock(return_value=b"")
        proc._transport = AsyncMock()
        proc._transport.is_closing = lambda: False
        return proc

    runner = TurnRunner(db_path=db_file, process_launcher=capturing_launcher)
    sess = TurnSession(chat_id=-1001, thread_id=42, workspace_path=str(marketing_dir))
    sink = InMemoryProgressSink()

    res = await runner.run_turn(prompt="Marketing turn", session=sess, sink=sink)

    # 1. TurnResult must be error
    assert res.is_error is True

    # 2. No process spawned
    assert len(spawned_calls) == 0

    # 3. Directory not recreated
    assert not marketing_dir.exists()

    # 4. sink.on_error called with actionable message
    assert len(sink.errors) >= 1
    err_text = sink.errors[0]
    assert "marketing" in err_text
    assert "/bind" in err_text
    assert "--create" in err_text
    assert "/bind default" in err_text


@pytest.mark.asyncio
async def test_err_turn_bind_01_turn_runner_file_replaced_directory_fails_closed(
    tmp_path, monkeypatch, mock_process_factory
):
    """[ERR-TURN-BIND-01]: TurnRunner fails closed when bound directory was replaced by a file."""
    from src import config, db, projects
    from src.turn_runner import TurnRunner, InMemoryProgressSink, TurnSession

    db_file = tmp_path / "test_gateway.db"
    monkeypatch.setattr(config, "DB_PATH", db_file)
    await db.init_db(db_file)

    ws_root = tmp_path / "workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)
    home_dir = ws_root / "default"
    home_dir.mkdir(parents=True, exist_ok=True)
    marketing_file = ws_root / "marketing"
    marketing_file.write_text("regular file")

    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_dir)
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    projects.clear_project_cache()

    await db.save_topic(
        chat_id=-1001,
        thread_id=42,
        topic_name="Marketing",
        workspace_path=str(marketing_file),
    )

    spawned_calls = []

    async def capturing_launcher(*cmd, **kwargs):
        spawned_calls.append({"cmd": list(cmd), "kwargs": kwargs})
        proc = AsyncMock()
        proc.pid = 99993
        proc.returncode = 0
        proc.wait = AsyncMock(return_value=0)
        proc.stdout.readline = AsyncMock(return_value=b"")
        proc.stderr.read = AsyncMock(return_value=b"")
        proc._transport = AsyncMock()
        proc._transport.is_closing = lambda: False
        return proc

    runner = TurnRunner(db_path=db_file, process_launcher=capturing_launcher)
    sess = TurnSession(chat_id=-1001, thread_id=42, workspace_path=str(marketing_file))
    sink = InMemoryProgressSink()

    res = await runner.run_turn(prompt="Marketing turn", session=sess, sink=sink)

    assert res.is_error is True
    assert len(spawned_calls) == 0
    assert marketing_file.is_file()
    assert len(sink.errors) >= 1
    err_text = sink.errors[0]
    assert "marketing" in err_text
    assert "/bind" in err_text
    assert "--create" in err_text
    assert "/bind default" in err_text


@pytest.mark.asyncio
async def test_err_turn_bind_02_symlink_escape_fails_closed_in_turn_runner(
    tmp_path, monkeypatch, caplog
):
    """[ERR-TURN-BIND-02]: TurnRunner rejects symlink escaping containment fail-closed, logs security alert, returns failed result, and invokes sink.on_error."""
    import logging
    from src import config, db, projects
    from src.turn_runner import TurnRunner, InMemoryProgressSink, TurnSession

    db_file = tmp_path / "test_gateway.db"
    monkeypatch.setattr(config, "DB_PATH", db_file)
    await db.init_db(db_file)

    ws_root = tmp_path / "workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)
    home_dir = ws_root / "default"
    home_dir.mkdir(parents=True, exist_ok=True)

    # Outside target (e.g. /etc or tmp outside containment)
    outside_dir = tmp_path / "outside_containment"
    outside_dir.mkdir(parents=True, exist_ok=True)
    escaped_symlink = ws_root / "escaped_link"
    escaped_symlink.symlink_to(outside_dir)

    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_dir)
    monkeypatch.setattr(config, "ALLOWED_WORKSPACE_ROOTS", ())
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    projects.clear_project_cache()

    await db.save_topic(
        chat_id=-1001,
        thread_id=42,
        topic_name="Escaped",
        workspace_path=str(escaped_symlink),
    )

    spawned_calls = []

    async def capturing_launcher(*cmd, **kwargs):
        spawned_calls.append({"cmd": list(cmd), "kwargs": kwargs})
        proc = AsyncMock()
        proc.pid = 99994
        proc.returncode = 0
        proc.wait = AsyncMock(return_value=0)
        proc.stdout.readline = AsyncMock(return_value=b"")
        proc.stderr.read = AsyncMock(return_value=b"")
        proc._transport = AsyncMock()
        proc._transport.is_closing = lambda: False
        return proc

    runner = TurnRunner(db_path=db_file, process_launcher=capturing_launcher)
    sess = TurnSession(chat_id=-1001, thread_id=42, workspace_path=str(escaped_symlink))
    sink = InMemoryProgressSink()

    with caplog.at_level(logging.ERROR):
        res = await runner.run_turn(prompt="Escape turn", session=sess, sink=sink)

    assert res.is_error is True
    assert len(spawned_calls) == 0
    assert len(sink.errors) >= 1
    assert "escap" in sink.errors[0].lower() or "containment" in sink.errors[0].lower()
    assert any("security alert" in r.message.lower() for r in caplog.records)


@pytest.mark.asyncio
async def test_err_turn_bind_02_root_removed_from_allowed_roots_fails_closed(
    tmp_path, monkeypatch, caplog
):
    """[ERR-TURN-BIND-02]: TurnRunner rejects topic whose root was removed from ALLOWED_WORKSPACE_ROOTS fail-closed."""
    import logging
    from src import config, db, projects
    from src.turn_runner import TurnRunner, InMemoryProgressSink, TurnSession

    db_file = tmp_path / "test_gateway.db"
    monkeypatch.setattr(config, "DB_PATH", db_file)
    await db.init_db(db_file)

    ws_root = tmp_path / "workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)
    home_dir = ws_root / "default"
    home_dir.mkdir(parents=True, exist_ok=True)

    client_root = tmp_path / "var_www"
    client_dir = client_root / "client-a"
    client_dir.mkdir(parents=True, exist_ok=True)

    # Initially ALLOWED_WORKSPACE_ROOTS included client_root, but now removed
    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_dir)
    monkeypatch.setattr(config, "ALLOWED_WORKSPACE_ROOTS", ())
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    projects.clear_project_cache()

    await db.save_topic(
        chat_id=-1001,
        thread_id=43,
        topic_name="Removed Root",
        workspace_path=str(client_dir),
    )

    spawned_calls = []

    async def capturing_launcher(*cmd, **kwargs):
        spawned_calls.append({"cmd": list(cmd), "kwargs": kwargs})
        proc = AsyncMock()
        proc.pid = 99995
        proc.returncode = 0
        proc.wait = AsyncMock(return_value=0)
        proc.stdout.readline = AsyncMock(return_value=b"")
        proc.stderr.read = AsyncMock(return_value=b"")
        proc._transport = AsyncMock()
        proc._transport.is_closing = lambda: False
        return proc

    runner = TurnRunner(db_path=db_file, process_launcher=capturing_launcher)
    sess = TurnSession(chat_id=-1001, thread_id=43, workspace_path=str(client_dir))
    sink = InMemoryProgressSink()

    with caplog.at_level(logging.ERROR):
        res = await runner.run_turn(prompt="Removed root turn", session=sess, sink=sink)

    assert res.is_error is True
    assert len(spawned_calls) == 0
    assert len(sink.errors) >= 1
    assert any("security alert" in r.message.lower() for r in caplog.records)


@pytest.mark.asyncio
async def test_err_turn_bind_02_permission_error_fails_closed_in_turn_runner(
    tmp_path, monkeypatch, caplog
):
    """[ERR-TURN-BIND-02]: TurnRunner rejects directory lacking read/execute permissions fail-closed."""
    import logging
    from src import config, db, projects
    from src.turn_runner import TurnRunner, InMemoryProgressSink, TurnSession

    db_file = tmp_path / "test_gateway.db"
    monkeypatch.setattr(config, "DB_PATH", db_file)
    await db.init_db(db_file)

    ws_root = tmp_path / "workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)
    home_dir = ws_root / "default"
    home_dir.mkdir(parents=True, exist_ok=True)

    unreadable_dir = ws_root / "restricted"
    unreadable_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_dir)
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    projects.clear_project_cache()

    await db.save_topic(
        chat_id=-1001,
        thread_id=44,
        topic_name="Restricted",
        workspace_path=str(unreadable_dir),
    )

    # Simulate PermissionError on the directory
    orig_access = os.access

    def fake_access(path, mode, *args, **kwargs):
        if str(unreadable_dir) in str(path) and (mode & (os.R_OK | os.X_OK)):
            return False
        return orig_access(path, mode, *args, **kwargs)

    monkeypatch.setattr(os, "access", fake_access)

    spawned_calls = []

    async def capturing_launcher(*cmd, **kwargs):
        spawned_calls.append({"cmd": list(cmd), "kwargs": kwargs})
        proc = AsyncMock()
        proc.pid = 99996
        proc.returncode = 0
        proc.wait = AsyncMock(return_value=0)
        proc.stdout.readline = AsyncMock(return_value=b"")
        proc.stderr.read = AsyncMock(return_value=b"")
        proc._transport = AsyncMock()
        proc._transport.is_closing = lambda: False
        return proc

    runner = TurnRunner(db_path=db_file, process_launcher=capturing_launcher)
    sess = TurnSession(chat_id=-1001, thread_id=44, workspace_path=str(unreadable_dir))
    sink = InMemoryProgressSink()

    with caplog.at_level(logging.ERROR):
        res = await runner.run_turn(prompt="Restricted turn", session=sess, sink=sink)

    assert res.is_error is True
    assert len(spawned_calls) == 0
    assert len(sink.errors) >= 1
    assert "permission" in sink.errors[0].lower()
    assert any("security alert" in r.message.lower() or "permission" in r.message.lower() for r in caplog.records)


def test_exch_01_explicit_exchange_dir_authorizes_deliverable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Scenario [EXCH-01]: Explicit config.EXCHANGE_DIR authorizes deliverable artifacts written to the Exchange Directory."""
    from src import config

    hub = tmp_path / "hub"
    exchange = hub / "exchange"
    exchange.mkdir(parents=True)
    ws = hub / "researcher"
    ws.mkdir(parents=True)

    briefing = exchange / "briefing-2026.md"
    briefing.write_text("# Briefing 2026\n", encoding="utf-8")

    monkeypatch.setattr(config, "EXCHANGE_DIR", exchange)
    resolved = resolve_and_validate_artifact_path(str(briefing), ws)
    assert resolved == briefing.resolve()
    assert is_deliverable_artifact(resolved) is True


def test_exch_02_bounded_sibling_exchange_auto_discovery_for_verified_hub(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scenario [EXCH-02]: Bounded sibling auto-discovery authorizes sibling exchange deliverables for verified Assistant Hubs."""
    from src import config

    monkeypatch.setattr(config, "EXCHANGE_DIR", None)

    # Case A: verified via .agents/rules/03-handoff.md
    hub_a = tmp_path / "hub_a"
    writer_a = hub_a / "writer"
    (writer_a / ".agents" / "rules").mkdir(parents=True)
    (writer_a / ".agents" / "rules" / "03-handoff.md").write_text("# Handoff\n", encoding="utf-8")
    exchange_a = hub_a / "exchange"
    exchange_a.mkdir(parents=True)
    draft_a = exchange_a / "newsletter-draft.pdf"
    draft_a.write_bytes(b"%PDF-1.4\n")

    resolved_a = resolve_and_validate_artifact_path(str(draft_a), writer_a)
    assert resolved_a == draft_a.resolve()
    assert is_deliverable_artifact(resolved_a) is True

    # Case B: verified via ../shared/USER.md
    hub_b = tmp_path / "hub_b"
    writer_b = hub_b / "writer"
    writer_b.mkdir(parents=True)
    (hub_b / "shared").mkdir(parents=True)
    (hub_b / "shared" / "USER.md").write_text("# User\n", encoding="utf-8")
    exchange_b = hub_b / "exchange"
    exchange_b.mkdir(parents=True)
    draft_b = exchange_b / "newsletter-draft.pdf"
    draft_b.write_bytes(b"%PDF-1.4\n")

    resolved_b = resolve_and_validate_artifact_path(str(draft_b), writer_b)
    assert resolved_b == draft_b.resolve()


def test_edge_exch_01_non_hub_workspace_does_not_auto_discover_sibling_exchange(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Scenario [EDGE-EXCH-01]: Non-hub workspace with unrelated sibling exchange/ directory does NOT auto-discover exchange artifacts."""
    import logging
    from src import config

    monkeypatch.setattr(config, "EXCHANGE_DIR", None)

    repos = tmp_path / "repos"
    ws = repos / "app-a"
    ws.mkdir(parents=True)
    unrelated_exchange = repos / "exchange"
    unrelated_exchange.mkdir(parents=True)
    report = unrelated_exchange / "report.md"
    report.write_text("# Unrelated report\n", encoding="utf-8")

    with caplog.at_level(logging.WARNING):
        resolved = resolve_and_validate_artifact_path(str(report), ws)

    assert resolved is None
    assert any("Security warning" in r.message for r in caplog.records)


@pytest.mark.asyncio
async def test_edge_exch_02_turn_runner_deduplicates_exchange_deliverables_and_rejects_mixed_unauthorized(
    mock_process_factory: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Scenario [EDGE-EXCH-02]: TurnRunner deduplicates concurrent exchange deliverables while rejecting mixed unauthorized paths."""
    import logging
    from src import config

    monkeypatch.setattr(config, "EXCHANGE_DIR", None)

    hub = tmp_path / "hub"
    writer = hub / "writer"
    writer.mkdir(parents=True)
    (hub / "shared").mkdir(parents=True)
    shared_user = hub / "shared" / "USER.md"
    shared_user.write_text("# User secret\n", encoding="utf-8")
    (hub / "finance").mkdir(parents=True)
    finance_report = hub / "finance" / "report.md"
    finance_report.write_text("# Finance report\n", encoding="utf-8")
    (hub / "exchange").mkdir(parents=True)
    briefing = hub / "exchange" / "briefing.md"
    briefing.write_text("# Executive Briefing\n", encoding="utf-8")

    stream = [
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "write_file",
                "tool_info": {"name": "write_file", "parameters": {"Path": str(briefing)}},
                "state": "DONE",
            },
        }).encode() + b"\n",
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "edit_file",
                "tool_info": {"name": "edit_file", "parameters": {"TargetFile": "../exchange/briefing.md"}},
                "state": "DONE",
            },
        }).encode() + b"\n",
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "write_file",
                "tool_info": {"name": "write_file", "parameters": {"Path": str(shared_user)}},
                "state": "DONE",
            },
        }).encode() + b"\n",
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "write_file",
                "tool_info": {"name": "write_file", "parameters": {"Path": str(finance_report)}},
                "state": "DONE",
            },
        }).encode() + b"\n",
        b'{"event": "result", "result": {"response": "Final response delivered", "status": "SUCCESS"}}\n',
    ]

    sink = InMemoryProgressSink()
    runner = TurnRunner(process_launcher=mock_process_factory(stream))
    session = TurnSession(chat_id=10, thread_id=20, workspace_path=str(writer))

    with caplog.at_level(logging.WARNING):
        result = await runner.run_turn(prompt="Write briefing", session=session, sink=sink)

    assert result.is_error is False
    assert result.final_text == "Final response delivered"
    assert sink.completed_text == "Final response delivered"
    assert len(sink.artifacts) == 1
    assert sink.artifacts[0][0] == briefing.resolve()
    security_warnings = [r.message for r in caplog.records if "Security warning" in r.message]
    assert len(security_warnings) >= 2


def test_err_exch_01_shared_sibling_and_exchange_symlink_escapes_rejected_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Scenario [ERR-EXCH-01]: Files inside shared/, sibling assistant directories, and symlink escapes from exchange/ are rejected fail-closed."""
    import logging
    from src import config

    monkeypatch.setattr(config, "EXCHANGE_DIR", None)

    hub = tmp_path / "hub"
    writer = hub / "writer"
    writer.mkdir(parents=True)
    (hub / "shared" / "knowledge").mkdir(parents=True)
    user_md = hub / "shared" / "USER.md"
    user_md.write_text("# User\n", encoding="utf-8")
    business_md = hub / "shared" / "BUSINESS.md"
    business_md.write_text("# Business\n", encoding="utf-8")
    pricing_md = hub / "shared" / "knowledge" / "pricing.md"
    pricing_md.write_text("# Pricing\n", encoding="utf-8")
    (hub / "finance").mkdir(parents=True)
    finance_notes = hub / "finance" / "notes.md"
    finance_notes.write_text("# Finance notes\n", encoding="utf-8")
    exchange = hub / "exchange"
    exchange.mkdir(parents=True)

    leak_shared = exchange / "leak_shared.md"
    leak_etc = exchange / "leak_etc.md"
    try:
        leak_shared.symlink_to(user_md)
        leak_etc.symlink_to(Path("/etc/passwd"))
    except OSError:
        pytest.skip("Symlink creation not supported in this environment")

    candidates = [
        "../shared/USER.md",
        str(business_md),
        str(pricing_md),
        str(finance_notes),
        str(leak_shared),
        str(leak_etc),
    ]
    for cand in candidates:
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            assert resolve_and_validate_artifact_path(cand, writer) is None, f"Expected None for {cand}"
        assert any("Security warning" in r.message for r in caplog.records), f"Missing security warning for {cand}"


def test_err_exch_02_misconfigured_shared_or_symlinked_exchange_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Scenario [ERR-EXCH-02]: Misconfigured EXCHANGE_DIR pointing to shared/ or system roots, and symlinked exchange/ fail closed."""
    import logging
    from src import config

    hub = tmp_path / "hub"
    writer = hub / "writer"
    writer.mkdir(parents=True)
    (hub / "shared").mkdir(parents=True)
    user_md = hub / "shared" / "USER.md"
    user_md.write_text("# User\n", encoding="utf-8")

    # 1. Explicit config.EXCHANGE_DIR misconfigured to hub/shared
    monkeypatch.setattr(config, "EXCHANGE_DIR", hub / "shared")
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        assert resolve_and_validate_artifact_path(str(user_md), writer) is None
    assert any("Security warning" in r.message for r in caplog.records)

    # 2. Explicit config.EXCHANGE_DIR misconfigured to /etc
    monkeypatch.setattr(config, "EXCHANGE_DIR", Path("/etc"))
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        assert resolve_and_validate_artifact_path("/etc/passwd", writer) is None
    assert any("Security warning" in r.message for r in caplog.records)

    # 3. Sibling exchange symlink pointing to shared/ or /etc
    monkeypatch.setattr(config, "EXCHANGE_DIR", None)
    exchange_symlink = hub / "exchange"
    try:
        exchange_symlink.symlink_to(hub / "shared")
    except OSError:
        pytest.skip("Symlink creation not supported in this environment")

    caplog.clear()
    with caplog.at_level(logging.WARNING):
        assert resolve_and_validate_artifact_path(str(exchange_symlink / "USER.md"), writer) is None
    assert any("Security warning" in r.message for r in caplog.records)

    exchange_symlink.unlink()
    exchange_symlink.symlink_to(Path("/etc"))
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        assert resolve_and_validate_artifact_path(str(exchange_symlink / "passwd"), writer) is None
    assert any("Security warning" in r.message for r in caplog.records)


@pytest.mark.asyncio
async def test_err_exch_03_missing_empty_broken_symlink_or_unreadable_exchange_artifact_degrades_safely(
    mock_process_factory: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Scenario [ERR-EXCH-03]: Missing, 0-byte, broken-symlink, or unreadable Exchange Directory artifact degrades safely."""
    import logging
    from src import config

    monkeypatch.setattr(config, "EXCHANGE_DIR", None)

    hub = tmp_path / "hub"
    writer = hub / "writer"
    writer.mkdir(parents=True)
    (hub / "shared").mkdir(parents=True)
    (hub / "shared" / "USER.md").write_text("# User\n", encoding="utf-8")
    exchange = hub / "exchange"
    exchange.mkdir(parents=True)

    missing_pdf = exchange / "missing_report.pdf"
    empty_pdf = exchange / "empty_report.pdf"
    empty_pdf.write_bytes(b"")
    dangling_pdf = exchange / "dangling.pdf"
    try:
        dangling_pdf.symlink_to(exchange / "nonexistent_target.pdf")
    except OSError:
        pytest.skip("Symlink creation not supported in this environment")

    locked_pdf = exchange / "locked_report.pdf"
    locked_pdf.write_bytes(b"%PDF-1.4\ncontent")

    stream = [
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "write_file",
                "tool_info": {"name": "write_file", "parameters": {"Path": str(missing_pdf)}},
                "state": "DONE",
            },
        }).encode() + b"\n",
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "write_file",
                "tool_info": {"name": "write_file", "parameters": {"Path": str(empty_pdf)}},
                "state": "DONE",
            },
        }).encode() + b"\n",
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "write_file",
                "tool_info": {"name": "write_file", "parameters": {"Path": str(dangling_pdf)}},
                "state": "DONE",
            },
        }).encode() + b"\n",
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "write_file",
                "tool_info": {"name": "write_file", "parameters": {"Path": str(locked_pdf)}},
                "state": "DONE",
            },
        }).encode() + b"\n",
        b'{"event": "result", "result": {"response": "Turn text delivered safely", "status": "SUCCESS"}}\n',
    ]

    mock_sink = AsyncMock(spec=ProgressSink)
    mock_sink.on_artifact.side_effect = PermissionError("Permission denied reading artifact")
    runner = TurnRunner(process_launcher=mock_process_factory(stream))
    session = TurnSession(chat_id=10, thread_id=20, workspace_path=str(writer))

    with caplog.at_level(logging.WARNING):
        result = await runner.run_turn(prompt="Deliver exchange PDFs", session=session, sink=mock_sink)

    assert result.is_error is False
    assert result.final_text == "Turn text delivered safely"
    mock_sink.on_complete.assert_awaited_once()
    assert mock_sink.on_complete.call_args.args[0] == "Turn text delivered safely"
    warnings = [r.message for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("not found on disk" in m for m in warnings)
    assert any("0-byte" in m for m in warnings)
    assert any("Broken symbolic link" in m or "not found on disk" in m or "Security warning" in m for m in warnings)
    assert any("Filesystem error delivering artifact" in m for m in warnings)

    # Also verify PermissionError on Path.stat() degrades safely without crashing or suppressing text
    stat_stream = [
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "write_file",
                "tool_info": {"name": "write_file", "parameters": {"Path": str(locked_pdf)}},
                "state": "DONE",
            },
        }).encode() + b"\n",
        b'{"event": "result", "result": {"response": "Stat error text delivered", "status": "SUCCESS"}}\n',
    ]
    stat_sink = InMemoryProgressSink()
    stat_runner = TurnRunner(process_launcher=mock_process_factory(stat_stream))
    stat_session = TurnSession(chat_id=10, thread_id=21, workspace_path=str(writer))

    orig_stat = Path.stat

    def _stat_perm_error(self_path: Path, *args: Any, **kwargs: Any) -> Any:
        if self_path == locked_pdf.resolve():
            raise PermissionError("Permission denied on stat")
        return orig_stat(self_path, *args, **kwargs)

    caplog.clear()
    with patch.object(Path, "stat", _stat_perm_error):
        with caplog.at_level(logging.WARNING):
            stat_result = await stat_runner.run_turn(
                prompt="Stat locked PDF", session=stat_session, sink=stat_sink
            )

    assert stat_result.is_error is False
    assert stat_result.final_text == "Stat error text delivered"
    assert stat_sink.completed_text == "Stat error text delivered"
    assert stat_sink.artifacts == []
    assert any("Filesystem error inspecting artifact" in r.message for r in caplog.records)


@pytest.mark.asyncio
async def test_edge_exch_03_sibling_exchange_json_deliverable_and_relative_unauthorized_rejection(
    mock_process_factory: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Adversarial check: sibling auto-discovered exchange/ permits .json deliverables while rejecting relative ../shared/ and ../finance/ paths, nested shared/knowledge EXCHANGE_DIR, and exchange subdir symlink escapes."""
    import logging
    from src import config

    monkeypatch.setattr(config, "EXCHANGE_DIR", None)

    hub = tmp_path / "hub"
    writer = hub / "writer"
    (writer / ".agents" / "rules").mkdir(parents=True)
    (writer / ".agents" / "rules" / "03-handoff.md").write_text("# Handoff\n", encoding="utf-8")
    (hub / "shared" / "knowledge").mkdir(parents=True)
    (hub / "shared" / "USER.md").write_text("# User\n", encoding="utf-8")
    pricing_md = hub / "shared" / "knowledge" / "pricing.md"
    pricing_md.write_text("# Pricing\n", encoding="utf-8")
    (hub / "finance").mkdir(parents=True)
    (hub / "finance" / "report.md").write_text("# Finance\n", encoding="utf-8")
    exchange = hub / "exchange"
    exchange.mkdir(parents=True)

    summary_json = exchange / "summary.json"
    summary_json.write_text('{"status": "ok"}\n', encoding="utf-8")

    # Verify nested shared/knowledge EXCHANGE_DIR fails closed for both path resolution and is_deliverable_artifact
    monkeypatch.setattr(config, "EXCHANGE_DIR", hub / "shared" / "knowledge")
    assert resolve_and_validate_artifact_path(str(pricing_md), writer) is None
    assert is_deliverable_artifact(hub / "shared" / "knowledge" / "leak.json") is False
    monkeypatch.setattr(config, "EXCHANGE_DIR", None)

    # Verify symlinked subdirectory inside exchange/ pointing to shared/ fails closed
    subdir_escape = exchange / "sub_escape"
    try:
        subdir_escape.symlink_to(hub / "shared")
    except OSError:
        subdir_escape = None
    if subdir_escape is not None:
        assert resolve_and_validate_artifact_path(str(subdir_escape / "USER.md"), writer) is None

    # Verify empty file:// URI fails closed
    assert resolve_and_validate_artifact_path("file://", writer) is None

    # Verify sibling auto-discovered exchange/ permits .json deliverable in TurnRunner while rejecting relative escapes
    assert is_deliverable_artifact(summary_json, working_dir=writer) is True
    assert is_deliverable_artifact(summary_json) is True

    stream = [
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "write_file",
                "tool_info": {"name": "write_file", "parameters": {"Path": "../exchange/summary.json"}},
                "state": "DONE",
            },
        }).encode() + b"\n",
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "write_file",
                "tool_info": {"name": "write_file", "parameters": {"Path": "../shared/USER.md"}},
                "state": "DONE",
            },
        }).encode() + b"\n",
        json.dumps({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "tool_name": "write_file",
                "tool_info": {"name": "write_file", "parameters": {"Path": "../finance/report.md"}},
                "state": "DONE",
            },
        }).encode() + b"\n",
        b'{"event": "result", "result": {"response": "JSON briefing ready", "status": "SUCCESS"}}\n',
    ]

    sink = InMemoryProgressSink()
    runner = TurnRunner(process_launcher=mock_process_factory(stream))
    session = TurnSession(chat_id=10, thread_id=22, workspace_path=str(writer))

    with caplog.at_level(logging.WARNING):
        result = await runner.run_turn(prompt="Deliver JSON briefing", session=session, sink=sink)

    assert result.is_error is False
    assert result.final_text == "JSON briefing ready"
    assert len(sink.artifacts) == 1
    assert sink.artifacts[0][0] == summary_json.resolve()
    assert len([r for r in caplog.records if "Security warning" in r.message]) >= 2











