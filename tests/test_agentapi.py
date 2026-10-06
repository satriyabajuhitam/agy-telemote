import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock
import pytest

from src import agentapi, config

def test_map_model():
    assert agentapi.map_model("flash") == "gemini-3.8-flash-medium"
    assert agentapi.map_model("flash_lite") == "gemini-3.8-flash-low"
    assert agentapi.map_model("pro") == "gemini-3.1-pro-low"
    assert agentapi.map_model(None) == agentapi.MODEL_CLI_MAP.get(config.DEFAULT_MODEL)
    # Custom model pass-through
    assert agentapi.map_model("claude-3-5-sonnet") == "claude-3-5-sonnet"

def test_clean_user_prompt():
    raw1 = "<USER_REQUEST>\nFix this bug please\n</USER_REQUEST>"
    assert agentapi.clean_user_prompt(raw1) == "Fix this bug please"

    raw2 = "<original_task>Build a web server</original_task>"
    assert agentapi.clean_user_prompt(raw2) == "Build a web server"

    raw3 = "Simple prompt without tags"
    assert agentapi.clean_user_prompt(raw3) == "Simple prompt without tags"

def test_get_transcript_path_security(isolated_brain):
    # Valid conversation ID
    valid_path = agentapi.get_transcript_path("test-conv-123")
    assert valid_path == isolated_brain / "test-conv-123" / ".system_generated" / "logs" / "transcript.jsonl"

    # Directory traversal attempts must be blocked
    blocked1 = agentapi.get_transcript_path("../../../etc/passwd")
    assert blocked1 == Path("/dev/null")

    blocked2 = agentapi.get_transcript_path("..")
    assert blocked2 == Path("/dev/null")

def test_get_antigravity_env(tmp_path, monkeypatch):
    test_proj = tmp_path / "test_proj"
    test_proj.mkdir()
    monkeypatch.setattr(config, "PROJECT_DIR", test_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", test_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", test_proj / ".gateway" / "uploads")

    from src.projects import get_or_create_project_id
    expected_id = get_or_create_project_id(test_proj)

    # 1. Default (None) workspace_path matches PROJECT_DIR
    env = agentapi.get_antigravity_env()
    assert "HOME" in env
    assert "USER" in env
    assert "PATH" in env
    assert env["ANTIGRAVITY_PROJECT_ID"] == expected_id
    assert env["ANTIGRAVITY_PROJECT_ID"] != "outside-of-project"

    # Explicit None, empty, whitespace, and legacy "outside-of-project" all map to PROJECT_DIR
    assert agentapi.get_antigravity_env(None)["ANTIGRAVITY_PROJECT_ID"] == expected_id
    assert agentapi.get_antigravity_env("")["ANTIGRAVITY_PROJECT_ID"] == expected_id
    assert agentapi.get_antigravity_env("   ")["ANTIGRAVITY_PROJECT_ID"] == expected_id
    assert agentapi.get_antigravity_env("outside-of-project")["ANTIGRAVITY_PROJECT_ID"] == expected_id
    assert agentapi.get_antigravity_env("None")["ANTIGRAVITY_PROJECT_ID"] == expected_id

    # 2. Custom workspace (Path and str)
    other_ws = tmp_path / "other_ws"
    other_ws.mkdir()
    other_expected_id = get_or_create_project_id(other_ws)
    assert agentapi.get_antigravity_env(other_ws)["ANTIGRAVITY_PROJECT_ID"] == other_expected_id
    assert agentapi.get_antigravity_env(str(other_ws))["ANTIGRAVITY_PROJECT_ID"] == other_expected_id
    assert agentapi.get_antigravity_env(f"file://{other_ws}")["ANTIGRAVITY_PROJECT_ID"] == other_expected_id


@pytest.mark.asyncio
async def test_execute_and_stream_response_command_flags(tmp_path, monkeypatch):
    test_proj = tmp_path / "my_project"
    test_proj.mkdir()
    monkeypatch.setattr(config, "PROJECT_DIR", test_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", test_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", test_proj / ".gateway" / "uploads")

    from src.projects import get_or_create_project_id
    expected_proj_id = get_or_create_project_id(test_proj)

    captured_args = {}

    class DummyProcess:
        def __init__(self):
            self.pid = 1234
            self.returncode = 0
            self.stdout = AsyncMock()
            self.stdout.readline = AsyncMock(return_value=b'{"event":"result","result":{"status":"SUCCESS","response":"ok"}}\n')
            self.stderr = AsyncMock()
            self.stderr.read = AsyncMock(return_value=b'')

        async def wait(self):
            return 0

    async def mock_create_subprocess_exec(*cmd, **kwargs):
        captured_args["cmd"] = list(cmd)
        captured_args["cwd"] = kwargs.get("cwd")
        captured_args["env"] = kwargs.get("env")
        captured_args["limit"] = kwargs.get("limit")
        return DummyProcess()

    monkeypatch.setattr(agentapi.asyncio, "create_subprocess_exec", mock_create_subprocess_exec)

    # 1. Default invocation (no cwd) -> defaults to config.PROJECT_DIR
    events = [ev async for ev in agentapi.execute_and_stream_response("hello")]
    assert len(events) == 1
    assert events[0]["content"] == "ok"

    cmd = captured_args["cmd"]
    assert "--add-dir" in cmd
    add_dir_idx = cmd.index("--add-dir")
    assert cmd[add_dir_idx + 1] == str(test_proj.resolve())

    assert "--project" in cmd
    proj_idx = cmd.index("--project")
    assert cmd[proj_idx + 1] == expected_proj_id

    assert "--print-timeout" in cmd
    assert cmd[cmd.index("--print-timeout") + 1] == "0"
    assert captured_args["limit"] == 10 * 1024 * 1024

    assert captured_args["cwd"] == str(test_proj.resolve())
    assert captured_args["env"]["ANTIGRAVITY_PROJECT_ID"] == expected_proj_id

    # 2. Invocation with custom cwd (string and file:// URI)
    custom_cwd = tmp_path / "custom_work"
    custom_cwd.mkdir()
    expected_custom_id = get_or_create_project_id(custom_cwd)

    events2 = [ev async for ev in agentapi.execute_and_stream_response("test custom", cwd=str(custom_cwd))]
    assert len(events2) == 1
    cmd2 = captured_args["cmd"]
    assert cmd2[cmd2.index("--add-dir") + 1] == str(custom_cwd.resolve())
    assert cmd2[cmd2.index("--project") + 1] == expected_custom_id
    assert captured_args["cwd"] == str(custom_cwd.resolve())
    assert captured_args["env"]["ANTIGRAVITY_PROJECT_ID"] == expected_custom_id

    events2_uri = [ev async for ev in agentapi.execute_and_stream_response("test uri", cwd=f"file://{custom_cwd}")]
    assert len(events2_uri) == 1
    cmd2_uri = captured_args["cmd"]
    assert cmd2_uri[cmd2_uri.index("--add-dir") + 1] == str(custom_cwd.resolve())
    assert cmd2_uri[cmd2_uri.index("--project") + 1] == expected_custom_id

    # 3. Invocation with non-existent / invalid / legacy cwd -> falls back to config.PROJECT_DIR
    for invalid_cwd in [str(tmp_path / "does_not_exist_xyz"), "outside-of-project", "", "   ", "None"]:
        events3 = [ev async for ev in agentapi.execute_and_stream_response("test fallback", cwd=invalid_cwd)]
        assert len(events3) == 1
        cmd3 = captured_args["cmd"]
        assert cmd3[cmd3.index("--add-dir") + 1] == str(test_proj.resolve())
        assert cmd3[cmd3.index("--project") + 1] == expected_proj_id
        assert captured_args["cwd"] == str(test_proj.resolve())
        assert captured_args["env"]["ANTIGRAVITY_PROJECT_ID"] == expected_proj_id

def test_extract_step_content():
    step_model = {
        "step_index": 2,
        "type": "PLANNER_RESPONSE",
        "status": "DONE",
        "content": "Done with task",
        "tool_calls": []
    }
    extracted = agentapi.extract_step_content(step_model)
    assert extracted["type"] == "PLANNER_RESPONSE"
    assert extracted["content"] == "Done with task"
    assert extracted["step_index"] == 2


@pytest.mark.asyncio
async def test_execute_and_stream_response_resets_idle_timer(monkeypatch):
    """Verifies that arriving output lines reset last_activity_time and prevent idle timeout."""
    lines = [
        b'{"event":"step_update","step_update":{"step_type":"agent_response","state":"ACTIVE","text_delta":"A"}}\n',
        b'{"event":"step_update","step_update":{"step_type":"agent_response","state":"ACTIVE","text_delta":"B"}}\n',
        b'{"event":"result","result":{"status":"SUCCESS","response":"AB"}}\n'
    ]
    idx = 0

    class DelayedProcess:
        def __init__(self):
            self.pid = 9999
            self.returncode = 0
            self.stdout = AsyncMock()
            self.stderr = AsyncMock()
            self.stderr.read = AsyncMock(return_value=b"")

        async def _readline(self):
            nonlocal idx
            if idx < len(lines):
                await asyncio.sleep(0.04)
                res = lines[idx]
                idx += 1
                return res
            return b""

        async def wait(self):
            return 0

    dp = DelayedProcess()
    dp.stdout.readline = dp._readline
    monkeypatch.setattr(agentapi.asyncio, "create_subprocess_exec", AsyncMock(return_value=dp))

    # timeout=0.10s. 3 lines at 0.04s interval means total time is ~0.12s (> 0.10s).
    # Since each line arrived within 0.04s < 0.10s, idle timeout must NOT fire.
    events = [ev async for ev in agentapi.execute_and_stream_response("test", timeout=0.10, max_total_timeout=5.0)]
    assert len(events) == 1
    assert events[0]["type"] == "final"
    assert events[0]["is_error"] is False
    assert events[0]["content"] == "AB"


@pytest.mark.asyncio
async def test_execute_and_stream_response_triggers_idle_timeout(monkeypatch):
    """Verifies that silence exceeding timeout triggers idle timeout and cleans up process."""
    class HangingProcess:
        def __init__(self):
            self.pid = 9998
            self.returncode = None
            self.stdout = AsyncMock()
            self.stderr = AsyncMock()
            self.stderr.read = AsyncMock(return_value=b"")

        async def _readline(self):
            await asyncio.sleep(5.0)
            return b""

        async def wait(self):
            self.returncode = -15
            return -15

    hp = HangingProcess()
    hp.stdout.readline = hp._readline
    monkeypatch.setattr(agentapi.asyncio, "create_subprocess_exec", AsyncMock(return_value=hp))
    monkeypatch.setattr(agentapi.os, "killpg", lambda pid, sig: None)

    events = [ev async for ev in agentapi.execute_and_stream_response("test", timeout=0.08, max_total_timeout=5.0)]
    assert len(events) == 1
    assert events[0]["type"] == "final"
    assert events[0]["is_error"] is True
    assert "Output terhenti karena tidak ada aktivitas" in events[0]["content"]


@pytest.mark.asyncio
async def test_execute_and_stream_response_triggers_max_total_timeout(monkeypatch):
    """Verifies that exceeding max_total_timeout terminates stream even with continuous output."""
    class StreamForeverProcess:
        def __init__(self):
            self.pid = 9997
            self.returncode = None
            self.stdout = AsyncMock()
            self.stderr = AsyncMock()
            self.stderr.read = AsyncMock(return_value=b"")

        async def _readline(self):
            await asyncio.sleep(0.02)
            return b'{"event":"step_update","step_update":{"step_type":"agent_response","state":"ACTIVE","text_delta":"x"}}\n'

        async def wait(self):
            self.returncode = -15
            return -15

    sfp = StreamForeverProcess()
    sfp.stdout.readline = sfp._readline
    monkeypatch.setattr(agentapi.asyncio, "create_subprocess_exec", AsyncMock(return_value=sfp))
    monkeypatch.setattr(agentapi.os, "killpg", lambda pid, sig: None)

    events = [ev async for ev in agentapi.execute_and_stream_response("test", timeout=1.0, max_total_timeout=0.07)]
    assert len(events) == 1
    assert events[0]["type"] == "final"
    assert events[0]["is_error"] is True
    assert "Output terpotong karena batas waktu total" in events[0]["content"]


@pytest.mark.asyncio
async def test_execute_and_stream_response_yields_milestones(monkeypatch):
    """Verifies that agent_response with state DONE yields milestone and cleanly resets buffer."""
    lines = [
        # Milestone 1: accumulated delta and DONE
        b'{"event":"step_update","step_update":{"step_type":"agent_response","state":"ACTIVE","text_delta":"Step 1"}}\n',
        b'{"event":"step_update","step_update":{"step_type":"agent_response","state":"ACTIVE","text_delta":" complete."}}\n',
        b'{"event":"step_update","step_update":{"step_type":"agent_response","state":"DONE","step_index":1}}\n',
        # Tool step between agent responses
        b'{"event":"step_update","step_update":{"step_type":"tool","state":"ACTIVE","tool_name":"run_command"}}\n',
        # Tool transition with DONE agent_response (whitespace delta) - must not emit milestone or leak whitespace
        b'{"event":"step_update","step_update":{"step_type":"agent_response","state":"DONE","text_delta":"\\n\\n"}}\n',
        # Milestone 2
        b'{"event":"step_update","step_update":{"step_type":"agent_response","state":"ACTIVE","text_delta":"Step 2 complete."}}\n',
        b'{"event":"step_update","step_update":{"step_type":"agent_response","state":"DONE","step_index":2}}\n',
        # Final result
        b'{"event":"result","result":{"status":"SUCCESS","response":"Step 1 complete.\\nStep 2 complete."}}\n'
    ]
    idx = 0

    class MultiStepProcess:
        def __init__(self):
            self.pid = 9996
            self.returncode = 0
            self.stdout = AsyncMock()
            self.stderr = AsyncMock()
            self.stderr.read = AsyncMock(return_value=b"")

        async def _readline(self):
            nonlocal idx
            if idx < len(lines):
                res = lines[idx]
                idx += 1
                return res
            return b""

        async def wait(self):
            return 0

    msp = MultiStepProcess()
    msp.stdout.readline = msp._readline
    monkeypatch.setattr(agentapi.asyncio, "create_subprocess_exec", AsyncMock(return_value=msp))

    events = [ev async for ev in agentapi.execute_and_stream_response("test milestones")]

    milestone_events = [ev for ev in events if ev["type"] == "milestone"]
    action_events = [ev for ev in events if ev["type"] == "action"]
    final_events = [ev for ev in events if ev["type"] == "final"]

    assert len(milestone_events) == 2
    assert milestone_events[0]["step_index"] == 1
    assert milestone_events[0]["content"] == "Step 1 complete."
    assert milestone_events[1]["step_index"] == 2
    assert milestone_events[1]["content"] == "Step 2 complete."

    assert len(action_events) == 1
    assert action_events[0]["action_name"] == "Menjalankan perintah terminal"

    assert len(final_events) == 1
    assert final_events[0]["content"] == "Step 1 complete.\nStep 2 complete."


@pytest.mark.asyncio
async def test_execute_and_stream_response_large_line_buffer(monkeypatch):
    """Verifies that lines >64KB (e.g. 100KB) are parsed without raising ValueError."""
    # Create a >64KB payload (70KB)
    large_text = "A" * 70000
    large_line = json.dumps({
        "event": "step_update",
        "step_update": {
            "step_type": "agent_response",
            "state": "DONE",
            "text_delta": large_text,
            "step_index": 1
        }
    }).encode("utf-8") + b"\n"

    result_line = json.dumps({
        "event": "result",
        "result": {
            "status": "SUCCESS",
            "response": large_text
        }
    }).encode("utf-8") + b"\n"

    lines = [large_line, result_line]
    idx = 0

    class LargeOutputProcess:
        def __init__(self):
            self.pid = 9995
            self.returncode = 0
            self.stdout = AsyncMock()
            self.stderr = AsyncMock()
            self.stderr.read = AsyncMock(return_value=b"")

        async def _readline(self):
            nonlocal idx
            if idx < len(lines):
                res = lines[idx]
                idx += 1
                return res
            return b""

        async def wait(self):
            return 0

    lop = LargeOutputProcess()
    lop.stdout.readline = lop._readline
    monkeypatch.setattr(agentapi.asyncio, "create_subprocess_exec", AsyncMock(return_value=lop))

    events = [ev async for ev in agentapi.execute_and_stream_response("test large line")]
    assert len(events) == 2
    assert events[0]["type"] == "milestone"
    assert len(events[0]["content"]) == 70000
    assert events[1]["type"] == "final"
    assert len(events[1]["content"]) == 70000


@pytest.mark.asyncio
async def test_execute_and_stream_response_clean_timeout_message_formatting(monkeypatch):
    """Verifies that timeout when final_response is empty produces notice without leading newlines."""
    class EmptyHangingProcess:
        def __init__(self):
            self.pid = 9994
            self.returncode = None
            self.stdout = AsyncMock()
            self.stderr = AsyncMock()
            self.stderr.read = AsyncMock(return_value=b"")

        async def _readline(self):
            await asyncio.sleep(5.0)
            return b""

        async def wait(self):
            self.returncode = -15
            return -15

    ehp = EmptyHangingProcess()
    ehp.stdout.readline = ehp._readline
    monkeypatch.setattr(agentapi.asyncio, "create_subprocess_exec", AsyncMock(return_value=ehp))
    monkeypatch.setattr(agentapi.os, "killpg", lambda pid, sig: None)

    events = [ev async for ev in agentapi.execute_and_stream_response("test", timeout=0.05, max_total_timeout=5.0)]
    assert len(events) == 1
    content = events[0]["content"]
    assert not content.startswith("\n")
    assert content.startswith("_[⚠️ Output terhenti karena tidak ada aktivitas")


@pytest.mark.asyncio
async def test_execute_and_stream_response_zero_exit_without_result_yields_final(monkeypatch):
    """Verifies that a process exiting with code 0 without a result event still yields a final chunk."""
    class SilentExitProcess:
        def __init__(self):
            self.pid = 9993
            self.returncode = 0
            self.stdout = AsyncMock()
            self.stdout.readline = AsyncMock(return_value=b"")
            self.stderr = AsyncMock()
            self.stderr.read = AsyncMock(return_value=b"")

        async def wait(self):
            return 0

    sep = SilentExitProcess()
    monkeypatch.setattr(agentapi.asyncio, "create_subprocess_exec", AsyncMock(return_value=sep))

    events = [ev async for ev in agentapi.execute_and_stream_response("test silent exit")]
    assert len(events) == 1
    assert events[0]["type"] == "final"
    assert events[0]["is_error"] is False
    assert events[0]["content"] == ""


@pytest.mark.asyncio
async def test_execute_and_stream_response_skips_waiting_milestone(monkeypatch):
    """Verifies that internal <WAITING_FOR_MESSAGES> blocks are not yielded as milestones or leaked."""
    lines = [
        # Internal waiting state from reactive wakeup policy
        b'{"event":"step_update","step_update":{"step_type":"agent_response","state":"DONE","text_delta":"<WAITING_FOR_MESSAGES>\\nThinking Process:\\n1. Command running.\\n</WAITING_FOR_MESSAGES>"}}\n',
        # Real milestone
        b'{"event":"step_update","step_update":{"step_type":"agent_response","state":"DONE","text_delta":"Here is a real update."}}\n',
        # Final result with thinking block
        b'{"event":"result","result":{"status":"SUCCESS","response":"<thinking>Internal</thinking>All finished!"}}\n'
    ]
    idx = 0

    class WaitingStreamProc:
        def __init__(self):
            self.pid = 9992
            self.returncode = 0
            self.stdout = AsyncMock()
            self.stderr = AsyncMock()
            self.stderr.read = AsyncMock(return_value=b"")

        async def _readline(self):
            nonlocal idx
            if idx < len(lines):
                res = lines[idx]
                idx += 1
                return res
            return b""

        async def wait(self):
            return 0

    wsp = WaitingStreamProc()
    wsp.stdout.readline = wsp._readline
    monkeypatch.setattr(agentapi.asyncio, "create_subprocess_exec", AsyncMock(return_value=wsp))

    events = [ev async for ev in agentapi.execute_and_stream_response("test waiting filter")]
    status_events = [ev for ev in events if ev["type"] == "status"]
    milestones = [ev for ev in events if ev["type"] == "milestone"]
    finals = [ev for ev in events if ev["type"] == "final"]

    assert any("Menunggu proses" in ev.get("status_text", "") for ev in status_events)
    assert len(milestones) == 1
    assert milestones[0]["content"] == "Here is a real update."
    assert "WAITING_FOR_MESSAGES" not in milestones[0]["content"]

    assert len(finals) == 1
    assert finals[0]["content"] == "All finished!"
    assert "thinking" not in finals[0]["content"]


def test_extract_step_content_cleans_waiting_tags():
    step_with_waiting = {
        "step_index": 65,
        "type": "PLANNER_RESPONSE",
        "status": "DONE",
        "content": "<WAITING_FOR_MESSAGES>\nThinking Process:\n1. Command running.\n</WAITING_FOR_MESSAGES>"
    }
    extracted = agentapi.extract_step_content(step_with_waiting)
    assert extracted["content"] == ""

    step_with_mixed = {
        "step_index": 66,
        "type": "PLANNER_RESPONSE",
        "status": "DONE",
        "content": "Analysis complete.\n<WAITING_FOR_MESSAGES>\nWait for user.\n</WAITING_FOR_MESSAGES>"
    }
    extracted_mixed = agentapi.extract_step_content(step_with_mixed)
    assert extracted_mixed["content"] == "Analysis complete."


