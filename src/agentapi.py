import os
import json
import asyncio
from pathlib import Path
from typing import Optional, Callable, Any, AsyncGenerator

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
                cred_manager.get_credentials()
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
    cmd = [
        str(config.AGENTAPI_BIN),
        "send-message",
        conversation_id,
        content
    ]
    has_valid_dir = bool(cwd and os.path.isdir(cwd))
    working_dir = str(cwd) if has_valid_dir else str(config.USER_HOME_DIR)
    
    config.logger.info("Sending message to conversation %s (cwd=%s)", conversation_id, working_dir)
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
                cred_manager.get_credentials()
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

async def stream_agent_response(
    conversation_id: str,
    start_line_idx: int = 0,
    timeout: float = 600.0
) -> AsyncGenerator[dict, None]:
    """
    Tails the transcript and yields intermediate tool actions and the final response.
    Yields dicts with type: 'action' or 'final'
    """
    path = get_transcript_path(conversation_id)
    start_time = asyncio.get_event_loop().time()
    current_line_idx = start_line_idx
    last_known_content = ""
    collected_artifacts = set()

    while True:
        now = asyncio.get_event_loop().time()
        
        if now - start_time > timeout:
            yield {
                "type": "final",
                "content": last_known_content + "\
\
_[⚠️ Output terpotong karena batas waktu tunggu 10 menit]_",
                "artifacts": list(collected_artifacts)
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
                                    summary = tool.get("args", {}).get("toolSummary", tool.get("name", "Bekerja"))
                                    yield {
                                        "type": "action",
                                        "action_name": summary
                                    }
                                    
                                    if tool.get("name") == "write_to_file":
                                        args = tool.get("args", {})
                                        if "ArtifactMetadata" in args:
                                            target = args.get("TargetFile")
                                            if target:
                                                collected_artifacts.add(target)
                            
                            if not tool_calls and content:
                                yield {
                                    "type": "final",
                                    "content": content,
                                    "artifacts": list(collected_artifacts)
                                }
                                return
                                
                    current_line_idx = len(all_lines)
            except Exception as e:
                config.logger.debug("Error reading transcript: %s", e)

        await asyncio.sleep(0.5)