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
    "flash_lite": "gemini-3.8-flash-low",
    "flash": "gemini-3.8-flash-medium",
    "pro": "gemini-3.1-pro-low",
}

TOOL_NAME_MAP = {
    "run_command": "Menjalankan perintah terminal",
    "write_to_file": "Menulis file",
    "replace_file_content": "Mengedit file",
    "multi_replace_file_content": "Mengedit file",
    "view_file": "Membaca file",
    "list_dir": "Melihat daftar file",
    "grep_search": "Mencari teks di kode",
    "find_by_name": "Mencari file",
    "search_web": "Mencari di internet",
    "read_url_content": "Membaca halaman web",
    "browse_web": "Membuka browser",
    "ask_question": "Menanyakan pertanyaan",
}

def map_model(model: Optional[str]) -> str:
    """Maps user-facing model tiers to agy CLI model flags."""
    if not model:
        return MODEL_CLI_MAP.get(config.DEFAULT_MODEL, "gemini-3.8-flash-medium")
    m_clean = str(model).strip().lower()
    if m_clean in MODEL_CLI_MAP:
        return MODEL_CLI_MAP[m_clean]
    # If already a valid model identifier (e.g. gemini-3.8-flash-low, claude-...), use as is
    return str(model).strip()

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
