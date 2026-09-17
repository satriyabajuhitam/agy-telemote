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

def test_get_antigravity_env():
    env = agentapi.get_antigravity_env()
    assert "HOME" in env
    assert "USER" in env
    assert "PATH" in env
    assert env["ANTIGRAVITY_PROJECT_ID"] == config.NO_PROJECT_ID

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
