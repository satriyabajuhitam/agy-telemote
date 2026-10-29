from pathlib import Path
import pytest

from src import agentapi, config


def test_map_model():
    assert agentapi.map_model("flash") == "gemini-3.8-flash"
    assert agentapi.map_model("flash_lite") == "gemini-3.8-flash"
    assert agentapi.map_model("pro") == "gemini-3.8-flash"
    assert agentapi.map_model(None) == "gemini-3.8-flash"
    # Strips conflicting effort suffixes from gemini-3.8-flash
    assert agentapi.map_model("gemini-3.8-flash-medium") == "gemini-3.8-flash"
    assert agentapi.map_model("gemini-3.8-flash-low") == "gemini-3.8-flash"
    assert agentapi.map_model("gemini-3.8-flash-high") == "gemini-3.8-flash"
    # Friendly model aliases
    assert agentapi.map_model("claude") == "claude-sonnet-4-6"
    assert agentapi.map_model("sonnet") == "claude-sonnet-4-6"
    assert agentapi.map_model("opus") == "claude-opus-4-6-thinking"
    assert agentapi.map_model("gpt") == "gpt-oss-120b-medium"
    assert agentapi.map_model("gpt-oss") == "gpt-oss-120b-medium"
    # Custom model pass-through
    assert agentapi.map_model("claude-3-5-sonnet") == "claude-3-5-sonnet"
    assert agentapi.map_model("claude-sonnet-4-6") == "claude-sonnet-4-6"
    assert agentapi.map_model("gpt-oss-120b-medium") == "gpt-oss-120b-medium"


def test_model_supports_effort():
    assert agentapi.model_supports_effort("gemini-3.8-flash") is True
    assert agentapi.model_supports_effort("gemini-3.8-flash-medium") is True
    assert agentapi.model_supports_effort(None) is True
    assert agentapi.model_supports_effort("claude-sonnet-4-6") is False
    assert agentapi.model_supports_effort("claude-opus-4-6-thinking") is False
    assert agentapi.model_supports_effort("claude-3-5-sonnet") is False
    assert agentapi.model_supports_effort("gpt-oss-120b-medium") is False
    assert agentapi.model_supports_effort("gpt-oss-120b") is False


def test_clean_user_prompt():
    raw1 = "<USER_REQUEST>\nFix this bug please\n</USER_REQUEST>"
    assert agentapi.clean_user_prompt(raw1) == "Fix this bug please"

    raw2 = "<original_task>Build a web server</original_task>"
    assert agentapi.clean_user_prompt(raw2) == "Build a web server"

    raw3 = "Simple prompt without tags"
    assert agentapi.clean_user_prompt(raw3) == "Simple prompt without tags"

    raw4 = "<USER_REQUEST>Do task</USER_REQUEST><ADDITIONAL_METADATA>meta</ADDITIONAL_METADATA><USER_SETTINGS_CHANGE>settings</USER_SETTINGS_CHANGE>"
    assert agentapi.clean_user_prompt(raw4) == "Do task"


def test_get_transcript_path_security(isolated_brain):
    # Valid conversation ID
    valid_path = agentapi.get_transcript_path("test-conv-123")
    assert (
        valid_path
        == isolated_brain
        / "test-conv-123"
        / ".system_generated"
        / "logs"
        / "transcript.jsonl"
    )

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
    assert "ANTIGRAVITY_CSRF_TOKEN" not in env

    # Explicit None, empty, whitespace, and legacy "outside-of-project" all map to PROJECT_DIR
    assert agentapi.get_antigravity_env(None)["ANTIGRAVITY_PROJECT_ID"] == expected_id
    assert agentapi.get_antigravity_env("")["ANTIGRAVITY_PROJECT_ID"] == expected_id
    assert agentapi.get_antigravity_env("   ")["ANTIGRAVITY_PROJECT_ID"] == expected_id
    assert (
        agentapi.get_antigravity_env("outside-of-project")["ANTIGRAVITY_PROJECT_ID"]
        == expected_id
    )
    assert agentapi.get_antigravity_env("None")["ANTIGRAVITY_PROJECT_ID"] == expected_id

    # 2. Custom workspace (Path and str)
    other_ws = tmp_path / "other_ws"
    other_ws.mkdir()
    other_expected_id = get_or_create_project_id(other_ws)
    assert (
        agentapi.get_antigravity_env(other_ws)["ANTIGRAVITY_PROJECT_ID"]
        == other_expected_id
    )
    assert (
        agentapi.get_antigravity_env(str(other_ws))["ANTIGRAVITY_PROJECT_ID"]
        == other_expected_id
    )
    assert (
        agentapi.get_antigravity_env(f"file://{other_ws}")["ANTIGRAVITY_PROJECT_ID"]
        == other_expected_id
    )


def test_extract_step_content():
    step_model = {
        "step_index": 2,
        "type": "PLANNER_RESPONSE",
        "status": "DONE",
        "content": "Done with task",
        "tool_calls": [],
    }
    extracted = agentapi.extract_step_content(step_model)
    assert extracted["type"] == "PLANNER_RESPONSE"
    assert extracted["content"] == "Done with task"
    assert extracted["step_index"] == 2


def test_extract_step_content_cleans_waiting_tags():
    step_with_waiting = {
        "step_index": 65,
        "type": "PLANNER_RESPONSE",
        "status": "DONE",
        "content": "<WAITING_FOR_MESSAGES>\nThinking Process:\n1. Command running.\n</WAITING_FOR_MESSAGES>",
    }
    extracted = agentapi.extract_step_content(step_with_waiting)
    assert extracted["content"] == ""

    step_with_mixed = {
        "step_index": 66,
        "type": "PLANNER_RESPONSE",
        "status": "DONE",
        "content": "Analysis complete.\n<WAITING_FOR_MESSAGES>\nWait for user.\n</WAITING_FOR_MESSAGES>",
    }
    extracted_mixed = agentapi.extract_step_content(step_with_mixed)
    assert extracted_mixed["content"] == "Analysis complete."


@pytest.mark.asyncio
async def test_delete_conversation(isolated_brain):
    # Setup conversation dir
    conv_dir = isolated_brain / "test-delete-123"
    conv_dir.mkdir(parents=True, exist_ok=True)
    (conv_dir / "test.txt").write_text("sample")
    assert conv_dir.exists()

    # Successful delete
    res = await agentapi.delete_conversation("test-delete-123")
    assert res is True
    assert not conv_dir.exists()

    # Traversal attempt blocked
    res_traversal = await agentapi.delete_conversation("../../../etc")
    assert res_traversal is False

    # Empty conversation id handled
    assert await agentapi.delete_conversation("") is False
