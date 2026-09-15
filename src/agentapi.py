import os
import json
import asyncio
from pathlib import Path
from typing import Optional, Callable, Dict, Any
from . import config

# Active background tasks keyed by thread_id
active_tasks: Dict[int, asyncio.Task] = {}

def register_active_task(thread_id: int, task: asyncio.Task) -> None:
    active_tasks[thread_id] = task

def unregister_active_task(thread_id: int) -> None:
    active_tasks.pop(thread_id, None)

def cancel_active_task(thread_id: int) -> bool:
    task = active_tasks.get(thread_id)
    if task and not task.done():
        task.cancel()
        return True
    return False

def is_task_active(thread_id: int) -> bool:
    task = active_tasks.get(thread_id)
    if not task or task.done():
        return False
    if hasattr(task, "cancelling") and task.cancelling() > 0:
        return False
    return True

async def new_conversation(
    prompt: str,
    model: str = "flash",
    cwd: Optional[str] = None
) -> str:
    """
    Creates a new conversation in Antigravity agent runtime.
    Returns the generated conversationId.
    """
    model_tier = model if model in config.ALLOWED_MODELS else config.DEFAULT_MODEL
    cmd = [
        str(config.AGENTAPI_BIN),
        "new-conversation",
        f"--model={model_tier}",
        prompt
    ]
    working_dir = cwd or str(config.DEFAULT_WORKSPACE_ROOT)
    os.makedirs(working_dir, exist_ok=True)

    config.logger.info("Executing new-conversation in cwd: %s with model: %s", working_dir, model_tier)
    env = config.get_antigravity_env(workspace_path=working_dir)
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=working_dir,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE
    )
    stdout, stderr = await proc.communicate()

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
    content: str
) -> bool:
    """
    Sends a message to an existing conversation.
    """
    cmd = [
        str(config.AGENTAPI_BIN),
        "send-message",
        conversation_id,
        content
    ]
    config.logger.info("Sending message to conversation %s", conversation_id)
    env = config.get_antigravity_env()
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE
    )
    stdout, stderr = await proc.communicate()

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
        return True
    except Exception:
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
    except Exception:
        return 0

async def wait_for_response(
    conversation_id: str,
    start_line_idx: int = 0,
    on_heartbeat: Optional[Callable[[], Any]] = None,
    poll_interval: float = 0.5,
    heartbeat_interval: float = 3.5,
    timeout: float = 600.0
) -> str:
    """
    Watches transcript.jsonl until PLANNER_RESPONSE with status DONE and no tool_calls appears.
    Invokes on_heartbeat periodically.
    """
    path = get_transcript_path(conversation_id)
    start_time = asyncio.get_event_loop().time()
    last_heartbeat_time = 0.0

    current_line_idx = start_line_idx

    while True:
        now = asyncio.get_event_loop().time()
        if now - start_time > timeout:
            raise asyncio.TimeoutError(f"Timed out waiting for response in conversation {conversation_id}")

        if on_heartbeat and (now - last_heartbeat_time >= heartbeat_interval):
            last_heartbeat_time = now
            try:
                res = on_heartbeat()
                if asyncio.iscoroutine(res):
                    await res
            except Exception as e:
                config.logger.debug("Heartbeat error: %s", e)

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

                        # Check for terminal planner response
                        if item.get("type") == "PLANNER_RESPONSE" and item.get("status") == "DONE":
                            tool_calls = item.get("tool_calls")
                            content = item.get("content")
                            # If it did not call tools and has content, it is the final answer!
                            if not tool_calls and content:
                                return content
                    current_line_idx = len(all_lines)
            except Exception as e:
                config.logger.debug("Error reading transcript: %s", e)

        await asyncio.sleep(poll_interval)
