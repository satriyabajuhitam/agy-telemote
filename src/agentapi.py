import os
import re
import json
import time
import shutil
import signal
import asyncio
from pathlib import Path
from typing import Optional, AsyncGenerator

from . import config
from .formatting import clean_agent_response, extract_transient_status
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

async def execute_and_stream_response(
    prompt: str,
    conversation_id: Optional[str] = None,
    model: str = "flash",
    cwd: Optional[str] = None,
    timeout: float = 600.0,
    max_total_timeout: float = 1800.0
) -> AsyncGenerator[dict, None]:
    """
    Executes a standalone agy CLI process with stream-json output,
    yielding live actions, artifact updates, and final output in real time.
    """
    cwd_str = str(cwd).strip() if cwd is not None else ""
    if cwd_str.startswith("file://"):
        cwd_str = cwd_str[7:]

    is_valid_dir = bool(
        cwd_str
        and cwd_str.lower() not in ("outside-of-project", "none", "null")
        and os.path.isdir(cwd_str)
    )
    target_dir = Path(cwd_str).resolve() if is_valid_dir else Path(config.PROJECT_DIR).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    working_dir = str(target_dir)

    mapped_model = map_model(model)
    project_id = get_or_create_project_id(working_dir)

    cmd = [
        str(config.AGY_BIN),
        "-p", prompt,
        "--model", mapped_model,
        "--print-timeout", "0",
        "--output-format", "stream-json",
        "--dangerously-skip-permissions",
        "--add-dir", working_dir,
        "--project", project_id,
    ]
    if conversation_id:
        cmd.extend(["--conversation", conversation_id])

    env = get_antigravity_env(workspace_path=working_dir)
    config.logger.info("Executing agy standalone streaming in %s: %s", working_dir, " ".join(cmd[:6]))

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=working_dir,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        limit=10 * 1024 * 1024,
        preexec_fn=_preexec_setup
    )

    # Concurrently drain stderr in the background to prevent OS pipe buffer deadlocks (>64KB)
    stderr_chunks: list[bytes] = []
    async def _drain_stderr():
        try:
            while True:
                chunk = await proc.stderr.read(4096)
                if not chunk:
                    break
                stderr_chunks.append(chunk)
        except Exception:
            pass

    stderr_drain_task = asyncio.create_task(_drain_stderr())

    collected_artifacts = set()
    feedback_artifacts = set()
    last_action_name = ""
    last_status_text = ""
    current_conv_id = conversation_id
    final_response = ""
    current_step_text = ""
    start_time = time.monotonic()
    last_activity_time = start_time

    async def _cleanup_proc(is_timeout: bool = False):
        try:
            if proc.returncode is None:
                if is_timeout:
                    try:
                        os.killpg(proc.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=1.5)
                    except (asyncio.TimeoutError, ProcessLookupError, Exception):
                        try:
                            os.killpg(proc.pid, signal.SIGKILL)
                            await proc.wait()
                        except (ProcessLookupError, Exception):
                            pass
                else:
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=1.5)
                    except (asyncio.TimeoutError, Exception):
                        try:
                            os.killpg(proc.pid, signal.SIGTERM)
                            await asyncio.wait_for(proc.wait(), timeout=1.5)
                        except (asyncio.TimeoutError, ProcessLookupError, Exception):
                            try:
                                os.killpg(proc.pid, signal.SIGKILL)
                                await proc.wait()
                            except (ProcessLookupError, Exception):
                                pass
        except Exception:
            pass

        if not stderr_drain_task.done():
            stderr_drain_task.cancel()
        try:
            await stderr_drain_task
        except (asyncio.CancelledError, Exception):
            pass

        transport = getattr(proc, "_transport", None)
        if transport and not transport.is_closing():
            try:
                transport.close()
            except Exception:
                pass

    try:
        while True:
            now = time.monotonic()
            time_since_activity = now - last_activity_time
            total_elapsed = now - start_time

            if time_since_activity >= timeout:
                await _cleanup_proc(is_timeout=True)
                idle_mins = int(timeout // 60)
                notice = f"_[⚠️ Output terhenti karena tidak ada aktivitas selama {idle_mins} menit]_"
                clean_final = clean_agent_response(final_response)
                yield {
                    "type": "final",
                    "content": f"{clean_final}\n\n{notice}" if clean_final else notice,
                    "artifacts": list(collected_artifacts),
                    "needs_feedback": bool(feedback_artifacts),
                    "feedback_artifacts": list(feedback_artifacts),
                    "conversation_id": current_conv_id,
                    "is_error": True
                }
                return

            if total_elapsed >= max_total_timeout:
                await _cleanup_proc(is_timeout=True)
                total_mins = int(max_total_timeout // 60)
                notice = f"_[⚠️ Output terpotong karena batas waktu total {total_mins} menit terlampaui]_"
                clean_final = clean_agent_response(final_response)
                yield {
                    "type": "final",
                    "content": f"{clean_final}\n\n{notice}" if clean_final else notice,
                    "artifacts": list(collected_artifacts),
                    "needs_feedback": bool(feedback_artifacts),
                    "feedback_artifacts": list(feedback_artifacts),
                    "conversation_id": current_conv_id,
                    "is_error": True
                }
                return

            wait_timeout = min(timeout - time_since_activity, max_total_timeout - total_elapsed)
            try:
                line = await asyncio.wait_for(proc.stdout.readline(), timeout=max(0.1, wait_timeout))
            except asyncio.TimeoutError:
                continue

            if not line:
                break

            # Line received -> reset activity timer
            last_activity_time = time.monotonic()

            line_str = line.decode("utf-8", errors="replace").strip()
            if not line_str:
                continue

            try:
                data = json.loads(line_str)
                if not isinstance(data, dict):
                    continue
            except Exception:
                continue

            event_type = data.get("event")

            if event_type == "init":
                cid = data.get("conversation_id")
                if cid:
                    current_conv_id = cid
                    yield {
                        "type": "init",
                        "conversation_id": cid
                    }

            elif event_type == "step_update":
                su = data.get("step_update") if isinstance(data.get("step_update"), dict) else {}
                step_type = su.get("step_type")
                state = su.get("state")
                tool_name = su.get("tool_name", "") or ""
                tool_info = su.get("tool_info") if isinstance(su.get("tool_info"), dict) else {}

                # Artifact tracking
                if tool_name == "write_to_file" or tool_info.get("name") == "write_to_file":
                    params = tool_info.get("parameters") if isinstance(tool_info.get("parameters"), dict) else {}
                    target_file = params.get("TargetFile")
                    if target_file:
                        collected_artifacts.add(target_file)
                        am = params.get("ArtifactMetadata") if isinstance(params.get("ArtifactMetadata"), dict) else {}
                        if am.get("RequestFeedback") or am.get("request_feedback"):
                            feedback_artifacts.add(target_file)

                # Real-time tool action notification
                if step_type == "tool" and state == "ACTIVE":
                    display_name = TOOL_NAME_MAP.get(tool_name, tool_name or "Bekerja")
                    if display_name != last_action_name:
                        last_action_name = display_name
                        last_status_text = ""
                        yield {
                            "type": "action",
                            "action_name": display_name
                        }

                elif step_type in ("thinking", "thought") or su.get("thinking"):
                    raw_thinking = su.get("thinking") or su.get("text_delta", "")
                    transient_status = extract_transient_status(f"<thinking>{raw_thinking}</thinking>")
                    if transient_status and transient_status != last_status_text:
                        last_status_text = transient_status
                        yield {
                            "type": "status",
                            "status_text": transient_status
                        }

                elif step_type == "agent_response":
                    delta = su.get("text_delta", "")
                    if delta:
                        current_step_text += delta
                        final_response += delta

                        transient_status = extract_transient_status(current_step_text)
                        if transient_status and transient_status != last_status_text:
                            last_status_text = transient_status
                            yield {
                                "type": "status",
                                "status_text": transient_status
                            }

                    if state == "DONE":
                        transient_status = extract_transient_status(current_step_text)
                        if transient_status and transient_status != last_status_text:
                            last_status_text = transient_status
                            yield {
                                "type": "status",
                                "status_text": transient_status
                            }

                        cleaned_milestone = clean_agent_response(current_step_text)
                        if cleaned_milestone:
                            last_status_text = ""
                            yield {
                                "type": "milestone",
                                "step_index": su.get("step_index"),
                                "content": cleaned_milestone,
                                "conversation_id": current_conv_id
                            }
                        current_step_text = ""

            elif event_type == "result":
                res = data.get("result") if isinstance(data.get("result"), dict) else {}
                cid = res.get("conversation_id") or current_conv_id
                if cid:
                    current_conv_id = cid
                resp_text = res.get("response", "")
                status = res.get("status", "SUCCESS")
                err_msg = res.get("error", "")

                if status == "ERROR" or (not resp_text and err_msg):
                    error_details = err_msg or "Terjadi kesalahan internal pada agent."
                    if final_response:
                        final_response = clean_agent_response(final_response)
                        final_response += f"\n\n⚠️ **Error Agent:** `{error_details}`"
                    else:
                        final_response = f"⚠️ Eksekusi agent gagal: `{error_details}`"
                elif resp_text:
                    final_response = clean_agent_response(resp_text)
                else:
                    final_response = clean_agent_response(final_response)

                yield {
                    "type": "final",
                    "content": final_response,
                    "artifacts": list(collected_artifacts),
                    "needs_feedback": bool(feedback_artifacts),
                    "feedback_artifacts": list(feedback_artifacts),
                    "conversation_id": current_conv_id,
                    "is_error": (status == "ERROR")
                }
                return

        try:
            await asyncio.wait_for(proc.wait(), timeout=2.0)
        except Exception:
            pass
        try:
            await asyncio.wait_for(stderr_drain_task, timeout=1.0)
        except Exception:
            pass
        stderr_out = b"".join(stderr_chunks).decode("utf-8", errors="replace").strip()

        if proc.returncode != 0:
            err_details = stderr_out or f"Exited with code {proc.returncode}"
            clean_resp = clean_agent_response(final_response)
            if clean_resp:
                final_response = f"{clean_resp}\n\n⚠️ _[Eksekusi terhenti dengan kode {proc.returncode}: {err_details[:400]}]_"
            else:
                final_response = f"⚠️ Eksekusi agent terhenti dengan kode {proc.returncode}.\n`{err_details[:500]}`"

            yield {
                "type": "final",
                "content": final_response,
                "artifacts": list(collected_artifacts),
                "needs_feedback": False,
                "feedback_artifacts": [],
                "conversation_id": current_conv_id,
                "is_error": True
            }
            return
        else:
            yield {
                "type": "final",
                "content": clean_agent_response(final_response),
                "artifacts": list(collected_artifacts),
                "needs_feedback": bool(feedback_artifacts),
                "feedback_artifacts": list(feedback_artifacts),
                "conversation_id": current_conv_id,
                "is_error": False
            }
            return

    finally:
        await _cleanup_proc()

_ORIGINAL_EXECUTE_AND_STREAM_RESPONSE = execute_and_stream_response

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

async def get_cascade_trajectory_steps(conversation_id: str) -> list[dict]:
    """
    Fetches trajectory steps from the conversation transcript.jsonl on disk.
    Completely decoupled from the Remote Control Language Server.
    """
    if not conversation_id:
        return []

    steps = []
    try:
        path = get_transcript_path(conversation_id)
        if path.is_file():
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        step_data = json.loads(line)
                        if isinstance(step_data, dict):
                            steps.append(step_data)
                    except Exception:
                        continue
    except Exception as e:
        config.logger.debug("Failed to read transcript for %s: %s", conversation_id, e)

    return steps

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
