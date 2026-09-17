import os
import re
import json
import shutil
import signal
import asyncio
from pathlib import Path
from typing import Optional, Any, AsyncGenerator
import httpx

from . import config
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
        "USER": os.environ.get("USER", "agyuser"),
        "PATH": f"{config.USER_HOME_DIR}/.local/bin:{config.USER_HOME_DIR}/.gemini/antigravity-cli/bin:{os.environ.get('PATH', '/usr/local/bin:/usr/bin:/bin')}",
    }

    if workspace_path and str(workspace_path).strip() not in ("", "outside-of-project", "None"):
        env["ANTIGRAVITY_PROJECT_ID"] = get_or_create_project_id(workspace_path)
    else:
        env["ANTIGRAVITY_PROJECT_ID"] = config.NO_PROJECT_ID

    return env

async def new_conversation(
    prompt: str,
    model: str = "flash",
    cwd: Optional[str] = None
) -> str:
    """
    Creates a new conversation turn using standalone agy CLI execution.
    Returns the newly created conversation_id.
    """
    has_valid_dir = bool(cwd and os.path.isdir(cwd))
    working_dir = str(cwd) if has_valid_dir else str(config.USER_HOME_DIR)
    mapped_model = map_model(model)

    cmd = [
        str(config.AGY_BIN),
        "-p", prompt,
        "--model", mapped_model,
        "--print-timeout", "10m",
        "--output-format", "json",
        "--dangerously-skip-permissions",
    ]
    if has_valid_dir:
        cmd.extend(["--add-dir", working_dir])
        project_id = get_or_create_project_id(working_dir)
        cmd.extend(["--project", project_id])

    env = get_antigravity_env(workspace_path=working_dir if has_valid_dir else None)
    config.logger.info("Executing isolated agy new_conversation in %s with model: %s", working_dir, mapped_model)

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=working_dir,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        preexec_fn=_preexec_setup
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=120.0)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        try:
            if proc.returncode is None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    await asyncio.wait_for(proc.wait(), timeout=3.0)
                except (asyncio.TimeoutError, ProcessLookupError):
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
        except ProcessLookupError:
            pass
        raise
    finally:
        transport = getattr(proc, "_transport", None)
        if transport and not transport.is_closing():
            try:
                transport.close()
            except Exception:
                pass

    if proc.returncode != 0:
        err_msg = stderr.decode("utf-8", errors="replace").strip()
        out_msg = stdout.decode("utf-8", errors="replace").strip()
        full_err = err_msg or out_msg or f"Exited with code {proc.returncode}"
        config.logger.error("agy new_conversation failed (code %d): %s", proc.returncode, full_err)
        raise RuntimeError(f"agy new_conversation failed: {full_err}")

    out_str = stdout.decode("utf-8", errors="replace").strip()
    try:
        data = json.loads(out_str)
        if data.get("status") == "ERROR":
            err_desc = data.get("error") or "Unknown error"
            raise RuntimeError(f"agy error: {err_desc}")
        conv_id = data.get("conversation_id")
        if not conv_id:
            raise ValueError("No conversation_id field in result")
        config.logger.info("Created isolated conversation successfully: %s", conv_id)
        return conv_id
    except Exception as e:
        config.logger.error("Failed to parse agy output JSON: %s (Raw: %s)", e, out_str)
        raise RuntimeError(f"Invalid response from agy: {out_str}")

async def send_message(
    conversation_id: str,
    content: str,
    cwd: Optional[str] = None,
    model: Optional[str] = None
) -> bool:
    """
    Sends a message turn to an existing conversation using standalone agy CLI execution.
    """
    has_valid_dir = bool(cwd and os.path.isdir(cwd))
    working_dir = str(cwd) if has_valid_dir else str(config.USER_HOME_DIR)

    cmd = [
        str(config.AGY_BIN),
        "-p", content,
        "--conversation", conversation_id,
        "--print-timeout", "10m",
        "--output-format", "json",
        "--dangerously-skip-permissions",
    ]
    if model:
        cmd.extend(["--model", map_model(model)])
    if has_valid_dir:
        cmd.extend(["--add-dir", working_dir])
        project_id = get_or_create_project_id(working_dir)
        cmd.extend(["--project", project_id])

    env = get_antigravity_env(workspace_path=working_dir if has_valid_dir else None)
    config.logger.info("Executing isolated agy send_message for conversation %s (cwd=%s)", conversation_id, working_dir)

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=working_dir,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        preexec_fn=_preexec_setup
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=180.0)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        try:
            if proc.returncode is None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    await asyncio.wait_for(proc.wait(), timeout=3.0)
                except (asyncio.TimeoutError, ProcessLookupError):
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
        except ProcessLookupError:
            pass
        raise
    finally:
        transport = getattr(proc, "_transport", None)
        if transport and not transport.is_closing():
            try:
                transport.close()
            except Exception:
                pass

    if proc.returncode != 0:
        err_msg = stderr.decode("utf-8", errors="replace").strip()
        out_msg = stdout.decode("utf-8", errors="replace").strip()
        full_err = err_msg or out_msg or f"Exited with code {proc.returncode}"
        config.logger.error("agy send_message failed (code %d): %s", proc.returncode, full_err)
        raise RuntimeError(f"agy send_message failed: {full_err}")

    out_str = stdout.decode("utf-8", errors="replace").strip()
    if out_str:
        try:
            data = json.loads(out_str)
            if data.get("status") == "ERROR":
                err_desc = data.get("error") or "Unknown error"
                raise RuntimeError(f"agy send_message failed: {err_desc}")
        except json.JSONDecodeError:
            pass

    return True

async def execute_and_stream_response(
    prompt: str,
    conversation_id: Optional[str] = None,
    model: str = "flash",
    cwd: Optional[str] = None,
    timeout: float = 600.0
) -> AsyncGenerator[dict, None]:
    """
    Executes a standalone agy CLI process with stream-json output,
    yielding live actions, artifact updates, and final output in real time.
    """
    has_valid_dir = bool(cwd and os.path.isdir(cwd))
    working_dir = str(cwd) if has_valid_dir else str(config.USER_HOME_DIR)
    mapped_model = map_model(model)

    cmd = [
        str(config.AGY_BIN),
        "-p", prompt,
        "--model", mapped_model,
        "--print-timeout", "10m",
        "--output-format", "stream-json",
        "--dangerously-skip-permissions",
    ]
    if conversation_id:
        cmd.extend(["--conversation", conversation_id])
    if has_valid_dir:
        cmd.extend(["--add-dir", working_dir])
        project_id = get_or_create_project_id(working_dir)
        cmd.extend(["--project", project_id])

    env = get_antigravity_env(workspace_path=working_dir if has_valid_dir else None)
    config.logger.info("Executing agy standalone streaming in %s: %s", working_dir, " ".join(cmd[:6]))

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=working_dir,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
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
    current_conv_id = conversation_id
    final_response = ""
    start_time = asyncio.get_event_loop().time()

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
            time_left = timeout - (asyncio.get_event_loop().time() - start_time)
            if time_left <= 0:
                await _cleanup_proc(is_timeout=True)
                yield {
                    "type": "final",
                    "content": final_response + "\n\n_[⚠️ Output terpotong karena batas waktu tunggu 10 menit]_",
                    "artifacts": list(collected_artifacts),
                    "needs_feedback": bool(feedback_artifacts),
                    "feedback_artifacts": list(feedback_artifacts),
                    "conversation_id": current_conv_id,
                    "is_error": True
                }
                return

            try:
                line = await asyncio.wait_for(proc.stdout.readline(), timeout=max(0.1, time_left))
            except asyncio.TimeoutError:
                await _cleanup_proc(is_timeout=True)
                yield {
                    "type": "final",
                    "content": final_response + "\n\n_[⚠️ Output terpotong karena batas waktu tunggu 10 menit]_",
                    "artifacts": list(collected_artifacts),
                    "needs_feedback": bool(feedback_artifacts),
                    "feedback_artifacts": list(feedback_artifacts),
                    "conversation_id": current_conv_id,
                    "is_error": True
                }
                return

            if not line:
                break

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
                        yield {
                            "type": "action",
                            "action_name": display_name
                        }

                elif step_type == "agent_response" and state == "ACTIVE":
                    delta = su.get("text_delta", "")
                    if delta:
                        final_response += delta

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
                        final_response += f"\n\n⚠️ **Error Agent:** `{error_details}`"
                    else:
                        final_response = f"⚠️ Eksekusi agent gagal: `{error_details}`"
                elif resp_text:
                    final_response = resp_text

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
            if final_response:
                final_response += f"\n\n⚠️ _[Eksekusi terhenti dengan kode {proc.returncode}: {err_details[:400]}]_"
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
        elif final_response or collected_artifacts:
            yield {
                "type": "final",
                "content": final_response,
                "artifacts": list(collected_artifacts),
                "needs_feedback": bool(feedback_artifacts),
                "feedback_artifacts": list(feedback_artifacts),
                "conversation_id": current_conv_id,
                "is_error": False
            }
            return

    finally:
        await _cleanup_proc()

async def stream_agent_response(
    conversation_id: str,
    start_line_idx: int = 0,
    start_step_idx: int = 0,
    timeout: float = 600.0
) -> AsyncGenerator[dict, None]:
    """
    Fallback streaming helper reading from transcript.jsonl on disk.
    Maintained for backward compatibility.
    """
    path = get_transcript_path(conversation_id)
    start_time = asyncio.get_event_loop().time()
    current_line_idx = start_line_idx
    last_known_content = ""
    collected_artifacts = set()
    feedback_artifacts = set()

    while True:
        now = asyncio.get_event_loop().time()
        if now - start_time > timeout:
            yield {
                "type": "final",
                "content": last_known_content + "\n\n_[⚠️ Output terpotong karena batas waktu tunggu 10 menit]_",
                "artifacts": list(collected_artifacts),
                "needs_feedback": bool(feedback_artifacts),
                "feedback_artifacts": list(feedback_artifacts)
            }
            return

        if path.exists():
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as f:
                    all_lines = f.readlines()

                if len(all_lines) > current_line_idx:
                    for idx in range(current_line_idx, len(all_lines)):
                        line = all_lines[idx].strip()
                        if not line:
                            continue
                        try:
                            item = json.loads(line)
                        except Exception:
                            continue

                        if item.get("type") == "PLANNER_RESPONSE" and item.get("status") == "DONE":
                            tool_calls = item.get("tool_calls", [])
                            content = item.get("content", "")
                            if content:
                                last_known_content = content

                            if tool_calls:
                                for tool in tool_calls:
                                    tool_name = tool.get("name", "")
                                    args = tool.get("args", {})
                                    if isinstance(args, str):
                                        try:
                                            args = json.loads(args)
                                        except Exception:
                                            args = {}

                                    summary = args.get("toolSummary", tool_name or "Bekerja")
                                    if isinstance(summary, str):
                                        summary = summary.strip('"')
                                    yield {
                                        "type": "action",
                                        "action_name": summary
                                    }

                                    if tool_name == "write_to_file":
                                        target = args.get("TargetFile")
                                        if target:
                                            collected_artifacts.add(target)

                            if not tool_calls and content:
                                yield {
                                    "type": "final",
                                    "content": content,
                                    "artifacts": list(collected_artifacts),
                                    "needs_feedback": bool(feedback_artifacts),
                                    "feedback_artifacts": list(feedback_artifacts)
                                }
                                return

                    current_line_idx = len(all_lines)
            except Exception as e:
                config.logger.debug("Error reading transcript: %s", e)

        await asyncio.sleep(0.5)

def get_transcript_path(conversation_id: str) -> Path:
    if not conversation_id or ".." in conversation_id:
        return Path("/dev/null")
    target = (config.BRAIN_DIR / conversation_id / ".system_generated" / "logs" / "transcript.jsonl").resolve()
    if not target.is_relative_to(config.BRAIN_DIR.resolve()):
        return Path("/dev/null")
    return target

def get_transcript_line_count(conversation_id: str) -> int:
    path = get_transcript_path(conversation_id)
    if not path.is_file():
        return 0
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return sum(1 for _ in f)
    except Exception as e:
        config.logger.debug("Failed to read transcript line count: %s", e)
        return 0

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
            "content": content.strip() if content else "",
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

async def get_initial_user_prompt(conversation_id: str) -> Optional[str]:
    """Retrieves initial user prompt from transcript.jsonl."""
    if not conversation_id:
        return None
    steps = await get_cascade_trajectory_steps(conversation_id)
    for s in steps:
        info = extract_step_content(s)
        if info["type"] == "USER_INPUT" and info["content"]:
            return info["content"]
    return None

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

async def get_all_cascade_trajectories() -> dict:
    """
    Fetches all cascade trajectories from Language Server GetAllCascadeTrajectories.
    Used by test and verification scripts to confirm that standalone gateway
    conversations are NOT registered in Remote Control.
    """
    try:
        from .discovery import manager as cred_manager
        ls_addr, csrf_token = cred_manager.get_credentials()
        url = f"http://{ls_addr}/exa.language_server_pb.LanguageServerService/GetAllCascadeTrajectories"
        headers = {
            "Content-Type": "application/json",
            "x-codeium-csrf-token": csrf_token,
            "Connect-Protocol-Version": "1"
        }
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.post(url, headers=headers, json={})
            if resp.status_code == 200:
                return resp.json().get("trajectorySummaries", {})
    except Exception as e:
        config.logger.debug("get_all_cascade_trajectories: %s", e)
    return {}

async def get_waiting_step_info(conversation_id: str) -> Optional[dict]:
    """Safe stub for waiting steps in standalone mode."""
    return None

async def get_step_resolution(conversation_id: str, step_index: Optional[int] = None) -> Optional[dict]:
    """Safe stub for step resolution in standalone mode."""
    return None

async def respond_user_interaction(conversation_id: str, interaction_type: str, payload: dict) -> bool:
    """Safe stub for interaction response in standalone mode."""
    return True