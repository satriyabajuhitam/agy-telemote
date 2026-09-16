import os
import re
import json
import asyncio
from pathlib import Path
from typing import Optional, Callable, Any, AsyncGenerator
import httpx

from . import config
from .discovery import manager as cred_manager
from .projects import get_or_create_project_id

def get_antigravity_env(workspace_path: str | Path | None = None) -> dict:
    env = {
        "HOME": str(config.USER_HOME_DIR),
        "USER": os.environ.get("USER", "agyuser"),
        "PATH": f"{config.USER_HOME_DIR}/.local/bin:{config.USER_HOME_DIR}/.gemini/antigravity-cli/bin:{os.environ.get('PATH', '/usr/local/bin:/usr/bin:/bin')}",
    }

    ls_addr, csrf_token = cred_manager.get_credentials()
    env["ANTIGRAVITY_LS_ADDRESS"] = ls_addr
    env["ANTIGRAVITY_CSRF_TOKEN"] = csrf_token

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
    model_tier = model if model in config.ALLOWED_MODELS else config.DEFAULT_MODEL
    cmd = [
        str(config.AGENTAPI_BIN),
        "new-conversation",
        f"--model={model_tier}",
        prompt
    ]
    has_valid_dir = bool(cwd and os.path.isdir(cwd))
    working_dir = str(cwd) if has_valid_dir else str(config.USER_HOME_DIR)

    config.logger.info("Executing new-conversation in cwd: %s with model: %s", working_dir, model_tier)
    env = get_antigravity_env(workspace_path=working_dir if has_valid_dir else None)
    
    # Retry mechanism for transient errors
    for attempt in range(2):
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=working_dir,
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=60.0)
            if proc.returncode == 0:
                break
            elif attempt == 0:
                config.logger.warning("new-conversation attempt 1 failed, retrying...")
                await asyncio.sleep(1)
                # Re-fetch credentials just in case
                cred_manager.get_credentials(force_refresh=True)
                env = get_antigravity_env(workspace_path=working_dir if has_valid_dir else None)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            try:
                if proc.returncode is None:
                    proc.terminate()
                await asyncio.wait_for(proc.wait(), timeout=3.0)
            except ProcessLookupError:
                pass
            except asyncio.TimeoutError:
                try:
                    if proc.returncode is None:
                        proc.kill()
                    await proc.wait()
                except ProcessLookupError:
                    pass
            raise

    if proc.returncode != 0:
        err_msg = stderr.decode("utf-8", errors="replace").strip()
        out_msg = stdout.decode("utf-8", errors="replace").strip()
        full_err = err_msg or out_msg or f"Exited with code {proc.returncode}"
        config.logger.error("agentapi new-conversation failed (code %d): %s", proc.returncode, full_err)
        raise RuntimeError(f"agentapi new-conversation failed: {full_err}")

    out_str = stdout.decode("utf-8", errors="replace").strip()
    try:
        data = json.loads(out_str)
        conv_id = data["response"]["newConversation"]["conversationId"]
        config.logger.info("Created conversation successfully: %s", conv_id)
        return conv_id
    except Exception as e:
        config.logger.error("Failed to parse agentapi new-conversation JSON: %s (Raw: %s)", e, out_str)
        raise RuntimeError(f"Invalid response from agentapi new-conversation: {out_str}")

async def send_message(
    conversation_id: str,
    content: str,
    cwd: Optional[str] = None
) -> bool:
    """
    Sends a user message to an active conversation using Language Server ConnectRPC
    SendUserCascadeMessage. This records the step as USER_INPUT / USER_EXPLICIT so it
    renders as a native user chat bubble in Remote Control UI.
    Falls back gracefully to agentapi CLI send-message if needed.
    """
    ls_addr, csrf_token = cred_manager.get_credentials()
    url = f"http://{ls_addr}/exa.language_server_pb.LanguageServerService/SendUserCascadeMessage"
    headers = {
        "Content-Type": "application/json",
        "x-codeium-csrf-token": csrf_token,
        "Connect-Protocol-Version": "1"
    }
    body = {
        "cascade_id": conversation_id,
        "items": [
            {
                "text": content
            }
        ]
    }

    config.logger.info("Sending user message to conversation %s via SendUserCascadeMessage", conversation_id)
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(url, headers=headers, json=body)
            if resp.status_code == 200:
                config.logger.info("SendUserCascadeMessage succeeded for %s", conversation_id)
                return True
            else:
                config.logger.warning(
                    "SendUserCascadeMessage returned status %d: %s, falling back to agentapi CLI",
                    resp.status_code, resp.text
                )
    except Exception as e:
        config.logger.warning("SendUserCascadeMessage error: %s, falling back to agentapi CLI", e)

    # Fallback to agentapi CLI send-message
    cmd = [
        str(config.AGENTAPI_BIN),
        "send-message",
        conversation_id,
        content
    ]
    has_valid_dir = bool(cwd and os.path.isdir(cwd))
    working_dir = str(cwd) if has_valid_dir else str(config.USER_HOME_DIR)
    
    config.logger.info("Fallback: sending message via agentapi CLI to conversation %s (cwd=%s)", conversation_id, working_dir)
    env = get_antigravity_env(workspace_path=working_dir if has_valid_dir else None)
    
    for attempt in range(2):
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=working_dir,
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=60.0)
            if proc.returncode == 0:
                break
            elif attempt == 0:
                config.logger.warning("send-message attempt 1 failed, retrying...")
                await asyncio.sleep(1)
                cred_manager.get_credentials(force_refresh=True)
                env = get_antigravity_env(workspace_path=working_dir if has_valid_dir else None)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            try:
                if proc.returncode is None:
                    proc.terminate()
                await asyncio.wait_for(proc.wait(), timeout=3.0)
            except ProcessLookupError:
                pass
            except asyncio.TimeoutError:
                try:
                    if proc.returncode is None:
                        proc.kill()
                    await proc.wait()
                except ProcessLookupError:
                    pass
            raise

    if proc.returncode != 0:
        err_msg = stderr.decode("utf-8", errors="replace").strip()
        out_msg = stdout.decode("utf-8", errors="replace").strip()
        full_err = err_msg or out_msg or f"Exited with code {proc.returncode}"
        config.logger.error("agentapi send-message failed (code %d): %s", proc.returncode, full_err)
        raise RuntimeError(f"agentapi send-message failed: {full_err}")

    out_str = stdout.decode("utf-8", errors="replace").strip()
    try:
        data = json.loads(out_str)
        if "response" in data and "sendMessage" in data["response"]:
            return True
        config.logger.warning("Unexpected success response from agentapi send-message: %s", out_str)
        return True # Soft fallback if format changed but exit was 0
    except Exception as e:
        config.logger.warning("Failed to parse agentapi send-message response, but exit code 0: %s", e)
        return True

def get_transcript_path(conversation_id: str) -> Path:
    return config.BRAIN_DIR / conversation_id / ".system_generated" / "logs" / "transcript.jsonl"

def get_transcript_line_count(conversation_id: str) -> int:
    path = get_transcript_path(conversation_id)
    if not path.exists():
        return 0
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return sum(1 for _ in f)
    except Exception as e:
        config.logger.debug("Failed to read transcript line count: %s", e)
        return 0

def normalize_questions(raw_questions: Any) -> list[dict]:
    if isinstance(raw_questions, str):
        try:
            raw_questions = json.loads(raw_questions)
        except Exception:
            raw_questions = []
    normalized_questions = []
    if isinstance(raw_questions, list):
        for q in raw_questions:
            if not isinstance(q, dict):
                continue
            opts = q.get("options", [])
            norm_opts = []
            for o_idx, o in enumerate(opts):
                if isinstance(o, str):
                    norm_opts.append({"id": str(o_idx + 1), "text": o})
                elif isinstance(o, dict):
                    opt_id = o.get("id")
                    if opt_id is None:
                        opt_id = str(o_idx + 1)
                    opt_text = o.get("text")
                    if opt_text is None:
                        opt_text = str(o)
                    norm_opts.append({
                        "id": str(opt_id),
                        "text": str(opt_text)
                    })
            normalized_questions.append({
                "question": q.get("question", ""),
                "options": norm_opts,
                "is_multi_select": bool(q.get("is_multi_select", False))
            })
    return normalized_questions


async def get_waiting_step_info(conversation_id: str) -> Optional[dict]:
    """
    Queries Language Server GetCascadeTrajectorySteps for a conversation.
    Returns details of any step currently in CORTEX_STEP_STATUS_WAITING.
    """
    ls_addr, csrf_token = cred_manager.get_credentials()
    steps_url = f"http://{ls_addr}/exa.language_server_pb.LanguageServerService/GetCascadeTrajectorySteps"
    headers = {
        "Content-Type": "application/json",
        "x-codeium-csrf-token": csrf_token,
        "Connect-Protocol-Version": "1"
    }
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(steps_url, headers=headers, json={"cascade_id": conversation_id})
            if resp.status_code != 200:
                return None
            steps = resp.json().get("steps", [])
            for s in reversed(steps):
                if s.get("status") == "CORTEX_STEP_STATUS_WAITING":
                    info = s.get("metadata", {}).get("sourceTrajectoryStepInfo", {})
                    step_idx = info.get("stepIndex")
                    traj_id = info.get("trajectoryId")
                    metadata = s.get("metadata", {})
                    tool_call = metadata.get("toolCall", {})
                    tool_summary = metadata.get("toolSummary", "")
                    tool_action = metadata.get("toolAction", "")
                    req = s.get("requestedInteraction") or {}

                    # 1. askQuestion
                    if "askQuestion" in req or "ask_question" in req or s.get("type") == "CORTEX_STEP_TYPE_ASK_QUESTION":
                        q_data = req.get("askQuestion") or req.get("ask_question") or s.get("askQuestion") or {}
                        raw_questions = q_data.get("questions", [])
                        norm_q = normalize_questions(raw_questions)
                        return {
                            "type": "question",
                            "interaction_type": "ask_question",
                            "step_index": step_idx,
                            "trajectory_id": traj_id,
                            "questions": norm_q,
                            "tool_summary": tool_summary or "Pertanyaan dari Agent",
                            "raw_step": s
                        }

                    # 2. permission
                    if "permission" in req or s.get("permission"):
                        p_data = req.get("permission") or s.get("permission") or {}
                        res = p_data.get("resource", {})
                        action = res.get("action") or p_data.get("actionDescription") or "Permission"
                        target = res.get("target", "")
                        reason = p_data.get("reason", "")
                        summary = tool_summary or p_data.get("actionDescription") or "Izin Akses Sistem"
                        return {
                            "type": "approval",
                            "interaction_type": "permission",
                            "step_index": step_idx,
                            "trajectory_id": traj_id,
                            "action": action,
                            "target": target,
                            "reason": reason,
                            "tool_summary": summary,
                            "raw_step": s
                        }

                    # 3. runCommand
                    if "runCommand" in req or "run_command" in req or s.get("runCommand") or s.get("run_command"):
                        cmd_data = req.get("runCommand") or req.get("run_command") or s.get("runCommand") or s.get("run_command") or {}
                        return {
                            "type": "approval",
                            "interaction_type": "run_command",
                            "step_index": step_idx,
                            "trajectory_id": traj_id,
                            "action": "run_command",
                            "target": cmd_data.get("command", "") or cmd_data.get("commandLine", ""),
                            "reason": cmd_data.get("reason", ""),
                            "tool_summary": tool_summary or "Konfirmasi Eksekusi Terminal",
                            "raw_step": s
                        }

                    # 4. approvalInteraction
                    if "approvalInteraction" in req or "approval_interaction" in req or s.get("approvalInteraction") or s.get("approval_interaction"):
                        appr_data = req.get("approvalInteraction") or req.get("approval_interaction") or s.get("approvalInteraction") or s.get("approval_interaction") or {}
                        return {
                            "type": "approval",
                            "interaction_type": "approval_interaction",
                            "step_index": step_idx,
                            "trajectory_id": traj_id,
                            "action": appr_data.get("action", "Tindakan"),
                            "target": appr_data.get("target", ""),
                            "reason": appr_data.get("reason", ""),
                            "tool_summary": tool_summary or "Persetujuan Tindakan",
                            "raw_step": s
                        }

                    # 5. Generic fallback for unknown waiting step
                    return {
                        "type": "approval",
                        "interaction_type": "approval_interaction",
                        "step_index": step_idx,
                        "trajectory_id": traj_id,
                        "action": tool_action or tool_call.get("name", "Tindakan"),
                        "target": "",
                        "reason": "",
                        "tool_summary": tool_summary or "Persetujuan Sistem",
                        "raw_step": s
                    }
    except Exception as e:
        config.logger.debug("Error checking waiting step for %s: %s", conversation_id, e)
    return None


async def get_step_resolution(conversation_id: str, step_index: Optional[int] = None) -> Optional[dict]:
    """
    Checks whether a waiting step in a conversation is still in CORTEX_STEP_STATUS_WAITING
    or has been resolved (approved, rejected, or answered) outside of Telegram (e.g. via Remote Control).

    Returns:
      {
        "is_waiting": bool,
        "approved": bool,
        "status": str,
        "step_index": Optional[int]
      }
      or None if conversation/steps cannot be fetched.
    """
    if not conversation_id:
        return None

    ls_addr, csrf_token = cred_manager.get_credentials()
    steps_url = f"http://{ls_addr}/exa.language_server_pb.LanguageServerService/GetCascadeTrajectorySteps"
    headers = {
        "Content-Type": "application/json",
        "x-codeium-csrf-token": csrf_token,
        "Connect-Protocol-Version": "1"
    }
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(steps_url, headers=headers, json={"cascade_id": conversation_id})
            if resp.status_code != 200:
                return None
            steps = resp.json().get("steps", [])

            # If step_index is given, find that exact step
            target_step = None
            if step_index is not None:
                for s in steps:
                    info = s.get("metadata", {}).get("sourceTrajectoryStepInfo", {})
                    if info.get("stepIndex") == step_index:
                        target_step = s
                        break

            # If target_step not found by index, check if any step is currently WAITING
            if target_step is None:
                waiting_step = None
                for s in reversed(steps):
                    if s.get("status") == "CORTEX_STEP_STATUS_WAITING":
                        waiting_step = s
                        break
                if waiting_step:
                    return {
                        "is_waiting": True,
                        "approved": False,
                        "status": "CORTEX_STEP_STATUS_WAITING",
                        "step_index": waiting_step.get("metadata", {}).get("sourceTrajectoryStepInfo", {}).get("stepIndex")
                    }
                # No step is waiting at all in the trajectory
                return {
                    "is_waiting": False,
                    "approved": True,
                    "status": "CORTEX_STEP_STATUS_DONE",
                    "step_index": step_index
                }

            status = target_step.get("status")
            if status == "CORTEX_STEP_STATUS_WAITING":
                return {
                    "is_waiting": True,
                    "approved": False,
                    "status": status,
                    "step_index": step_index
                }

            # Step is no longer waiting! Determine approval status
            approved = True
            cis = target_step.get("completedInteractions", [])
            for ci in cis:
                r_payload = ci.get("response", {})
                if "permission" in r_payload and r_payload["permission"].get("allow") is False:
                    approved = False
                if "run_command" in r_payload and r_payload["run_command"].get("confirm") is False:
                    approved = False
                if "runCommand" in r_payload and r_payload["runCommand"].get("confirm") is False:
                    approved = False
                if "approvalInteraction" in r_payload and r_payload["approvalInteraction"].get("confirm") is False:
                    approved = False
                if "approval_interaction" in r_payload and r_payload["approval_interaction"].get("confirm") is False:
                    approved = False

            if status in ("CORTEX_STEP_STATUS_ERROR", "CORTEX_STEP_STATUS_CANCELED", "CORTEX_STEP_STATUS_CANCELLED"):
                if not any(ci.get("response", {}).get("permission", {}).get("allow") is True for ci in cis):
                    approved = False

            return {
                "is_waiting": False,
                "approved": approved,
                "status": status,
                "step_index": step_index
            }
    except Exception as e:
        config.logger.debug("Error checking step resolution for %s (step %s): %s", conversation_id, step_index, e)
        return None


async def get_all_cascade_trajectories() -> dict:
    """
    Fetches all cascade trajectories from Language Server GetAllCascadeTrajectories.
    Returns dict mapping cascade_id -> summary dict.
    """
    ls_addr, csrf_token = cred_manager.get_credentials()
    url = f"http://{ls_addr}/exa.language_server_pb.LanguageServerService/GetAllCascadeTrajectories"
    headers = {
        "Content-Type": "application/json",
        "x-codeium-csrf-token": csrf_token,
        "Connect-Protocol-Version": "1"
    }
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(url, headers=headers, json={})
            if resp.status_code == 200:
                return resp.json().get("trajectorySummaries", {})
    except Exception as e:
        config.logger.warning("Failed to fetch all cascade trajectories: %s", e)
    return {}


async def stream_agent_response(
    conversation_id: str,
    start_line_idx: int = 0,
    timeout: float = 600.0
) -> AsyncGenerator[dict, None]:
    """
    Tails the transcript and yields intermediate tool actions, interactive prompts, and the final response.
    Yields dicts with type: 'action', 'question', 'approval', or 'final'
    """
    path = get_transcript_path(conversation_id)
    start_time = asyncio.get_event_loop().time()
    current_line_idx = start_line_idx
    last_known_content = ""
    collected_artifacts = set()
    feedback_artifacts = set()
    last_yielded_waiting_step = None
    last_ls_check_time = 0.0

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

        has_new_lines = False
        if path.exists():
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as f:
                    all_lines = f.readlines()

                if len(all_lines) > current_line_idx:
                    has_new_lines = True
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

                                    if tool_name == "ask_question":
                                        raw_questions = args.get("questions", [])
                                        normalized_questions = normalize_questions(raw_questions)
                                        summary = args.get("toolSummary", "Pertanyaan dari Agent")
                                        if isinstance(summary, str):
                                            summary = summary.strip('"')

                                        # Discover actual waiting step index from Language Server
                                        waiting_step_idx = item.get("step_index")
                                        await asyncio.sleep(0.3)
                                        waiting_info = await get_waiting_step_info(conversation_id)
                                        traj_id = None
                                        if waiting_info:
                                            if waiting_info.get("step_index") is not None:
                                                waiting_step_idx = waiting_info["step_index"]
                                            traj_id = waiting_info.get("trajectory_id")

                                        last_yielded_waiting_step = waiting_step_idx
                                        yield {
                                            "type": "question",
                                            "step_index": waiting_step_idx,
                                            "trajectory_id": traj_id,
                                            "questions": normalized_questions,
                                            "tool_summary": summary
                                        }

                                    elif tool_name in ("ask_permission", "ask_custom_permission"):
                                        summary = args.get("toolSummary", "Permintaan Persetujuan")
                                        if isinstance(summary, str):
                                            summary = summary.strip('"')

                                        waiting_step_idx = item.get("step_index")
                                        await asyncio.sleep(0.3)
                                        waiting_info = await get_waiting_step_info(conversation_id)
                                        traj_id = None
                                        if waiting_info:
                                            if waiting_info.get("step_index") is not None:
                                                waiting_step_idx = waiting_info["step_index"]
                                            traj_id = waiting_info.get("trajectory_id")

                                        last_yielded_waiting_step = waiting_step_idx
                                        yield {
                                            "type": "approval",
                                            "step_index": waiting_step_idx,
                                            "trajectory_id": traj_id,
                                            "action": args.get("Action", args.get("action", "Tindakan")),
                                            "target": args.get("Target", args.get("target", "")),
                                            "reason": args.get("Reason", args.get("reason", "")),
                                            "tool_summary": summary
                                        }

                                    else:
                                        summary = args.get("toolSummary", tool_name or "Bekerja")
                                        if isinstance(summary, str):
                                            summary = summary.strip('"')
                                        yield {
                                            "type": "action",
                                            "action_name": summary
                                        }
                                    
                                    if tool_name == "write_to_file":
                                        metadata = args.get("ArtifactMetadata", {})
                                        if isinstance(metadata, str):
                                            try:
                                                metadata = json.loads(metadata)
                                            except Exception:
                                                metadata = {}
                                        target = args.get("TargetFile")
                                        if target:
                                            collected_artifacts.add(target)
                                            if isinstance(metadata, dict) and (
                                                metadata.get("RequestFeedback") is True or metadata.get("request_feedback") is True
                                            ):
                                                feedback_artifacts.add(target)
                            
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

        # Check Language Server for WAITING steps when transcript is idle (e.g. native permissions, command approval)
        if not has_new_lines and (now - last_ls_check_time >= 1.2):
            last_ls_check_time = now
            waiting_info = await get_waiting_step_info(conversation_id)
            if waiting_info:
                w_step_idx = waiting_info.get("step_index")
                traj_id = waiting_info.get("trajectory_id")
                if w_step_idx != last_yielded_waiting_step:
                    last_yielded_waiting_step = w_step_idx
                    if waiting_info.get("type") == "question":
                        yield {
                            "type": "question",
                            "step_index": w_step_idx,
                            "trajectory_id": traj_id,
                            "questions": waiting_info.get("questions", []),
                            "tool_summary": waiting_info.get("tool_summary", "Pertanyaan dari Agent")
                        }
                    else:
                        yield {
                            "type": "approval",
                            "step_index": w_step_idx,
                            "trajectory_id": traj_id,
                            "action": waiting_info.get("action", "Tindakan"),
                            "target": waiting_info.get("target", ""),
                            "reason": waiting_info.get("reason", ""),
                            "tool_summary": waiting_info.get("tool_summary", "Permintaan Persetujuan")
                        }

        await asyncio.sleep(0.5)


async def respond_user_interaction(
    conversation_id: str,
    interaction_type: str,
    payload: dict
) -> bool:
    """
    Sends user response (answers, choices, approvals) back to Antigravity Language Server
    via ConnectRPC HandleCascadeUserInteraction.
    Uses Language Server GetCascadeTrajectorySteps as single source of truth for step_index,
    trajectory_id, and active requestedInteraction.
    """
    ls_addr, csrf_token = cred_manager.get_credentials()
    url = f"http://{ls_addr}/exa.language_server_pb.LanguageServerService/HandleCascadeUserInteraction"
    headers = {
        "Content-Type": "application/json",
        "x-codeium-csrf-token": csrf_token,
        "Connect-Protocol-Version": "1"
    }

    trajectory_id = payload.get("trajectory_id")
    step_index = payload.get("step_index")

    # Discover the currently waiting step from Language Server (single source of truth)
    waiting_info = await get_waiting_step_info(conversation_id)
    detected_type = None
    if waiting_info:
        if waiting_info.get("trajectory_id"):
            trajectory_id = waiting_info["trajectory_id"]
        if waiting_info.get("step_index") is not None:
            step_index = waiting_info["step_index"]
        detected_type = waiting_info.get("interaction_type") or waiting_info.get("type")
    elif not trajectory_id:
        try:
            all_trajs = await get_all_cascade_trajectories()
            if conversation_id in all_trajs:
                trajectory_id = all_trajs[conversation_id].get("trajectoryId")
        except Exception:
            pass

    # Determine effective interaction type
    effective_type = detected_type or interaction_type
    if effective_type in ("question", "askQuestion"):
        effective_type = "ask_question"
    elif effective_type in ("approval", "approvalInteraction"):
        effective_type = "approval_interaction"
    elif effective_type in ("runCommand",):
        effective_type = "run_command"

    # Format payload for the specific ConnectRPC interaction key
    proto_key = effective_type
    if effective_type == "permission":
        confirm_val = bool(payload.get("confirm", payload.get("allow", True)))
        scope_val = payload.get("scope", "PERMISSION_SCOPE_ONCE")
        sub_payload = {
            "allow": confirm_val,
            "scope": scope_val
        }
    elif effective_type == "run_command":
        confirm_val = bool(payload.get("confirm", payload.get("allow", True)))
        sub_payload = {
            "confirm": confirm_val
        }
    elif effective_type == "approval_interaction":
        confirm_val = bool(payload.get("confirm", payload.get("allow", True)))
        sub_payload = {
            "confirm": confirm_val
        }
    elif effective_type == "ask_question":
        if "responses" in payload:
            sub_payload = {"responses": payload["responses"]}
        elif "confirm" in payload:
            confirm_val = bool(payload["confirm"])
            opt_id = "1" if confirm_val else "2"
            q_text = payload.get("question", "")
            if not q_text and waiting_info and waiting_info.get("questions"):
                q_text = waiting_info["questions"][0].get("question", "")
            sub_payload = {
                "responses": [
                    {
                        "question": q_text,
                        "selected_option_ids": [opt_id],
                        "write_in_response": "",
                        "skipped": False
                    }
                ]
            }
        else:
            sub_payload = {
                "responses": [
                    {
                        "question": payload.get("question", ""),
                        "selected_option_ids": payload.get("selected_option_ids", []),
                        "write_in_response": payload.get("write_in_response", ""),
                        "skipped": payload.get("skipped", False)
                    }
                ]
            }
    else:
        sub_payload = payload

    interaction_dict = {
        proto_key: sub_payload
    }
    if trajectory_id:
        interaction_dict["trajectory_id"] = trajectory_id
    if step_index is not None:
        interaction_dict["step_index"] = step_index

    body = {
        "cascade_id": conversation_id,
        "interaction": interaction_dict
    }

    config.logger.info("Sending HandleCascadeUserInteraction for %s: %s", conversation_id, json.dumps(body))
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(url, headers=headers, json=body)
            if resp.status_code == 200:
                config.logger.info("HandleCascadeUserInteraction succeeded for %s", conversation_id)
                return True
            else:
                config.logger.error(
                    "HandleCascadeUserInteraction failed (%d): %s",
                    resp.status_code, resp.text
                )
                return False
    except Exception as e:
        config.logger.error("Exception during HandleCascadeUserInteraction: %s", e, exc_info=True)
        return False

async def delete_conversation(conversation_id: str) -> bool:
    """
    Deletes a conversation trajectory from Antigravity Language Server and disk.
    """
    try:
        ls_addr, csrf_token = cred_manager.get_credentials()
        url = f"http://{ls_addr}/exa.language_server_pb.LanguageServerService/DeleteCascadeTrajectory"
        headers = {
            "Content-Type": "application/json",
            "x-codeium-csrf-token": csrf_token,
            "Connect-Protocol-Version": "1"
        }
        body = {"cascadeId": conversation_id}
        config.logger.info("Calling DeleteCascadeTrajectory for %s", conversation_id)
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(url, headers=headers, json=body)
            if resp.status_code == 200:
                config.logger.info("DeleteCascadeTrajectory succeeded for %s", conversation_id)
                return True
            else:
                config.logger.warning("DeleteCascadeTrajectory returned %d: %s", resp.status_code, resp.text)
                return False
    except Exception as e:
        config.logger.error("Error calling DeleteCascadeTrajectory for %s: %s", conversation_id, e)
        return False

def clean_user_prompt(text: str) -> str:
    """Strips wrapper XML tags (e.g. <USER_REQUEST>, <original_task>, metadata) to get clean user prompt."""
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
    Fetches all trajectory steps for a conversation from Language Server GetCascadeTrajectorySteps.
    Falls back to parsing transcript.jsonl from disk if ConnectRPC fails.
    """
    if not conversation_id:
        return []

    # 1. Try ConnectRPC GetCascadeTrajectorySteps
    try:
        ls_addr, csrf_token = cred_manager.get_credentials()
        steps_url = f"http://{ls_addr}/exa.language_server_pb.LanguageServerService/GetCascadeTrajectorySteps"
        headers = {
            "Content-Type": "application/json",
            "x-codeium-csrf-token": csrf_token,
            "Connect-Protocol-Version": "1"
        }
        body = {
            "cascade_id": conversation_id
        }
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(steps_url, headers=headers, json=body)
            if resp.status_code == 200:
                steps = resp.json().get("steps", [])
                if steps:
                    return steps
    except Exception as e:
        config.logger.debug("Failed to fetch trajectory steps via LS for %s: %s", conversation_id, e)

    # 2. Fallback to transcript.jsonl
    steps = []
    try:
        path = get_transcript_path(conversation_id)
        if path.exists():
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        step_data = json.loads(line)
                        steps.append(step_data)
                    except Exception:
                        continue
    except Exception as e:
        config.logger.debug("Failed to read transcript fallback for %s: %s", conversation_id, e)

    return steps


def extract_step_content(step: dict) -> dict:
    """
    Extracts consistent information from a step dictionary, whether from
    ConnectRPC GetCascadeTrajectorySteps or transcript.jsonl.

    Returns:
      {
        "type": "USER_INPUT" | "PLANNER_RESPONSE" | "OTHER",
        "step_index": int,
        "status": str,            # "DONE", "WAITING", "RUNNING", "ERROR", etc.
        "content": str,           # user prompt or final model text
        "has_tool_calls": bool,
        "is_waiting": bool,
        "trajectory_id": Optional[str]
      }
    """
    raw_type = step.get("type", "")
    raw_status = step.get("status", "")

    # Normalize status (e.g. CORTEX_STEP_STATUS_DONE -> DONE)
    status = raw_status.replace("CORTEX_STEP_STATUS_", "") if raw_status.startswith("CORTEX_STEP_STATUS_") else raw_status
    if not status:
        status = "DONE"

    # Step index
    source_info = step.get("metadata", {}).get("sourceTrajectoryStepInfo", {})
    step_index = source_info.get("stepIndex")
    if step_index is None:
        step_index = step.get("step_index", 0)
    try:
        step_index = int(step_index)
    except (ValueError, TypeError):
        step_index = 0

    traj_id = source_info.get("trajectoryId") or step.get("trajectory_id")
    is_waiting = (status == "WAITING")

    # 1. User Input
    if raw_type in ("CORTEX_STEP_TYPE_USER_INPUT", "USER_INPUT"):
        user_input = step.get("userInput") or {}
        raw_text = user_input.get("userResponse")
        if not raw_text:
            items = user_input.get("items", [])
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
            "trajectory_id": traj_id
        }

    # 2. Planner Response
    if raw_type in ("CORTEX_STEP_TYPE_PLANNER_RESPONSE", "PLANNER_RESPONSE"):
        pr = step.get("plannerResponse") or {}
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
            "trajectory_id": traj_id
        }

    # 3. Other steps (Tool calls, ephemeral, errors, etc.)
    return {
        "type": "OTHER",
        "step_index": step_index,
        "status": status,
        "content": "",
        "has_tool_calls": False,
        "is_waiting": is_waiting,
        "trajectory_id": traj_id
    }


async def get_initial_user_prompt(conversation_id: str) -> Optional[str]:
    """
    Retrieves the initial user message/prompt that started a conversation.
    Checks Language Server GetCascadeTrajectorySteps first, then falls back to transcript.jsonl.
    """
    if not conversation_id:
        return None

    steps = await get_cascade_trajectory_steps(conversation_id)
    for s in steps:
        info = extract_step_content(s)
        if info["type"] == "USER_INPUT" and info["content"]:
            return info["content"]

    return None