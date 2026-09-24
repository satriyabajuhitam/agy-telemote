from pathlib import Path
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


import pytest
from unittest.mock import AsyncMock

@pytest.mark.asyncio
async def test_execute_and_stream_response_command_flags(tmp_path, monkeypatch):
    test_proj = tmp_path / "my_project"
    test_proj.mkdir()
    monkeypatch.setattr(config, "PROJECT_DIR", test_proj)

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
