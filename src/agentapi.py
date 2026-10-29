import os
import re
import shutil
import signal
from pathlib import Path
from typing import Optional

from . import config
from .formatting import clean_agent_response
from .projects import get_or_create_project_id

def _preexec_setup():
    """
    Subprocess preexec hook:
    1. Sets PR_SET_PDEATHSIG to SIGTERM so the Linux kernel automatically kills
       the agy process if the parent gateway process terminates or crashes.
    2. Creates a new process group (os.setpgrp) so any child processes spawned
       by agy can be killed cleanly via os.killpg.
    """
    try:
        import ctypes
        libc = ctypes.CDLL("libc.so.6")
        PR_SET_PDEATHSIG = 1
        libc.prctl(PR_SET_PDEATHSIG, signal.SIGTERM)
    except Exception:
        pass
    try:
        os.setpgrp()
    except Exception:
        pass


MODEL_CLI_MAP = {
    # Gemini
    "flash": "gemini-3.8-flash",
    "gemini": "gemini-3.8-flash",
    "gemini-flash": "gemini-3.8-flash",
    "gemini-3.8-flash": "gemini-3.8-flash",
    "flash_lite": "gemini-3.8-flash",
    "pro": "gemini-3.8-flash",
    # Claude
    "claude": "claude-sonnet-4-6",
    "sonnet": "claude-sonnet-4-6",
    "claude-sonnet": "claude-sonnet-4-6",
    "claude-sonnet-4-6": "claude-sonnet-4-6",
    "opus": "claude-opus-4-6-thinking",
    "claude-opus": "claude-opus-4-6-thinking",
    "claude-opus-4-6-thinking": "claude-opus-4-6-thinking",
    # GPT-OSS
    "gpt": "gpt-oss-120b-medium",
    "gpt-oss": "gpt-oss-120b-medium",
    "gpt-oss-120b": "gpt-oss-120b-medium",
    "gpt-oss-120b-medium": "gpt-oss-120b-medium",
}

TOOL_NAME_MAP = {
    "run_command": "Running terminal command",
    "write_to_file": "Writing file",
    "replace_file_content": "Editing file",
    "multi_replace_file_content": "Editing file",
    "view_file": "Reading file",
    "list_dir": "Listing directory",
    "grep_search": "Searching code",
    "find_by_name": "Finding file",
    "search_web": "Searching the web",
    "read_url_content": "Reading web page",
    "browse_web": "Opening browser",
    "ask_question": "Asking question",
}

def map_model(model: Optional[str]) -> str:
    """Maps user-facing model tiers to agy CLI model flags."""
    if not model:
        raw_model = MODEL_CLI_MAP.get(config.DEFAULT_MODEL, "gemini-3.8-flash")
    else:
        m_clean = str(model).strip().lower()
        raw_model = MODEL_CLI_MAP.get(m_clean, str(model).strip())

    # agy CLI rejects effort suffixes like -medium when combined with the top-level --effort flag.
    m_lower = raw_model.lower()
    if m_lower.startswith("gemini-3.8-flash-"):
        suffix = m_lower[len("gemini-3.8-flash-"):]
        if suffix in ("low", "medium", "high"):
            return "gemini-3.8-flash"
    return raw_model

def model_supports_effort(model: Optional[str]) -> bool:
    """Returns True if the given model supports the --effort CLI flag."""
    if not model:
        return True
    m = model.strip().lower()
    if "claude" in m or "gpt-oss" in m:
        return False
    return True

def get_antigravity_env(workspace_path: str | Path | None = None) -> dict:
    """
    Constructs an isolated execution environment for standalone agy CLI.
    Explicitly excludes remote control LS address and CSRF token to prevent
    trajectories from registering in the Remote Control daemon.
    """
    env = {
        "HOME": str(config.USER_HOME_DIR),
        "USER": os.environ.get("USER", config.USER_HOME_DIR.name),
        "PATH": f"{config.USER_HOME_DIR}/.local/bin:{config.USER_HOME_DIR}/.gemini/antigravity-cli/bin:{os.environ.get('PATH', '/usr/local/bin:/usr/bin:/bin')}",
        "ANTIGRAVITY_PROJECT_ID": get_or_create_project_id(workspace_path or config.PROJECT_DIR),
    }

    return env

def get_transcript_path(conversation_id: str) -> Path:
    if not conversation_id or ".." in conversation_id:
        return Path("/dev/null")
    target = (config.BRAIN_DIR / conversation_id / ".system_generated" / "logs" / "transcript.jsonl").resolve()
    if not target.is_relative_to(config.BRAIN_DIR.resolve()):
        return Path("/dev/null")
    return target


def clean_user_prompt(text: str) -> str:
    """Strips wrapper XML tags to retrieve the clean user prompt."""
    if not text:
        return ""
    m_req = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", text, re.DOTALL)
    if m_req:
        text = m_req.group(1)
    m_orig = re.search(r"<original_task>\s*(.*?)\s*</original_task>", text, re.DOTALL)
    if m_orig:
        text = m_orig.group(1)

    text = re.sub(r"<ADDITIONAL_METADATA>[\s\S]*?</ADDITIONAL_METADATA>", "", text)
    text = re.sub(r"<USER_SETTINGS_CHANGE>[\s\S]*?</USER_SETTINGS_CHANGE>", "", text)
    return text.strip()

def extract_step_content(step: dict) -> dict:
    """
    Extracts consistent information from a step dictionary.
    """
    if not isinstance(step, dict):
        return {
            "type": "OTHER",
            "step_index": 0,
            "status": "DONE",
            "content": "",
            "has_tool_calls": False,
            "is_waiting": False,
            "trajectory_id": None,
            "tool_summary": "",
            "error": ""
        }

    raw_type = step.get("type", "") or ""
    raw_status = step.get("status", "") or ""

    status = raw_status.replace("CORTEX_STEP_STATUS_", "") if raw_status.startswith("CORTEX_STEP_STATUS_") else raw_status
    if not status:
        status = "DONE"

    metadata = step.get("metadata") if isinstance(step.get("metadata"), dict) else {}
    source_info = metadata.get("sourceTrajectoryStepInfo") if isinstance(metadata.get("sourceTrajectoryStepInfo"), dict) else {}
    step_index = source_info.get("stepIndex")
    if step_index is None:
        step_index = step.get("step_index", 0)
    try:
        step_index = int(step_index)
    except (ValueError, TypeError):
        step_index = 0

    traj_id = source_info.get("trajectoryId") or step.get("trajectory_id")
    is_waiting = (status == "WAITING")

    tool_summary = metadata.get("toolSummary") or metadata.get("toolAction")
    if not tool_summary:
        tool_call = metadata.get("toolCall") if isinstance(metadata.get("toolCall"), dict) else {}
        tool_summary = tool_call.get("name")

    err_data = step.get("error") or {}
    err_msg = ""
    if isinstance(err_data, dict):
        err_msg = err_data.get("shortError") or err_data.get("fullError") or ""
    elif isinstance(err_data, str):
        err_msg = err_data

    if raw_type in ("CORTEX_STEP_TYPE_USER_INPUT", "USER_INPUT"):
        user_input = step.get("userInput") if isinstance(step.get("userInput"), dict) else {}
        raw_text = user_input.get("userResponse")
        if not raw_text:
            items = user_input.get("items")
            if items and isinstance(items, list):
                texts = [it.get("text", "") for it in items if isinstance(it, dict) and it.get("text")]
                if texts:
                    raw_text = "\n".join(texts)
        if not raw_text:
            raw_text = step.get("content", "")

        cleaned_text = clean_user_prompt(raw_text) if raw_text else ""
        return {
            "type": "USER_INPUT",
            "step_index": step_index,
            "status": status,
            "content": cleaned_text,
            "has_tool_calls": False,
            "is_waiting": is_waiting,
            "trajectory_id": traj_id,
            "tool_summary": tool_summary or "",
            "error": err_msg
        }

    if raw_type in ("CORTEX_STEP_TYPE_PLANNER_RESPONSE", "PLANNER_RESPONSE"):
        pr = step.get("plannerResponse") if isinstance(step.get("plannerResponse"), dict) else {}
        content = pr.get("response") or pr.get("modifiedResponse") or ""
        if not content:
            content = step.get("content", "")

        tool_calls = pr.get("toolCalls") or step.get("tool_calls") or []
        has_tool_calls = bool(tool_calls)

        return {
            "type": "PLANNER_RESPONSE",
            "step_index": step_index,
            "status": status,
            "content": clean_agent_response(content),
            "has_tool_calls": has_tool_calls,
            "is_waiting": is_waiting,
            "trajectory_id": traj_id,
            "tool_summary": tool_summary or "",
            "error": err_msg
        }

    return {
        "type": "OTHER",
        "step_index": step_index,
        "status": status,
        "content": "",
        "has_tool_calls": False,
        "is_waiting": is_waiting,
        "trajectory_id": traj_id,
        "tool_summary": tool_summary or "",
        "error": err_msg
    }

async def delete_conversation(conversation_id: str) -> bool:
    """Deletes conversation directory from disk safely."""
    if not conversation_id or ".." in conversation_id:
        return False
    conv_dir = (config.BRAIN_DIR / conversation_id).resolve()
    if not conv_dir.is_relative_to(config.BRAIN_DIR.resolve()):
        config.logger.warning("Blocked directory traversal in delete_conversation: %s", conversation_id)
        return False
    if conv_dir.exists():
        try:
            shutil.rmtree(conv_dir)
            config.logger.info("Deleted conversation directory: %s", conv_dir)
            return True
        except Exception as e:
            config.logger.error("Failed to delete conversation dir %s: %s", conv_dir, e)
            return False
    return True
