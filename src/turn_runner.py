import asyncio
import contextlib
import logging
import mimetypes
import re
import json
import time
import os
import signal
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Protocol, runtime_checkable, Callable, Awaitable, Sequence
from urllib.parse import unquote, urlparse

from . import config, db, agentapi
from .formatting import clean_agent_response, extract_transient_status

logger = logging.getLogger("agy_telemote.turn_runner")

@runtime_checkable
class ProgressSink(Protocol):
    async def on_heartbeat(self) -> None: ...
    async def on_status(self, text: str) -> None: ...
    async def on_artifact(self, path: Path, mime_type: str) -> bool | None: ...
    async def on_milestone(self, text: str) -> None: ...
    async def on_complete(self, text: str, artifacts: list[str]) -> None: ...
    async def on_error(self, error: str) -> None: ...

class InMemoryProgressSink:
    def __init__(self) -> None:
        self.heartbeats: int = 0
        self.statuses: list[str] = []
        self.artifacts: list[tuple[Path, str]] = []
        self.milestones: list[str] = []
        self.completed_text: Optional[str] = None
        self.completed_artifacts: list[str] = []
        self.errors: list[str] = []

    async def on_heartbeat(self) -> None:
        self.heartbeats += 1

    async def on_status(self, text: str) -> None:
        self.statuses.append(text)

    async def on_artifact(self, path: Path, mime_type: str) -> None:
        self.artifacts.append((path, mime_type))

    async def on_milestone(self, text: str) -> None:
        self.milestones.append(text)

    async def on_complete(self, text: str, artifacts: list[str]) -> None:
        self.completed_text = text
        self.completed_artifacts = list(artifacts)

    async def on_error(self, error: str) -> None:
        self.errors.append(error)

@dataclass
class TurnSession:
    chat_id: int
    thread_id: int
    conversation_id: Optional[str] = None
    workspace_path: Optional[str | Path] = None
    model: Optional[str] = None
    topic_name: Optional[str] = None
    last_synced_step_index: int = 0
    artifacts: Optional[list[str]] = None
    effort: Optional[str] = None

    @classmethod
    def from_dict(cls, data: dict[str, Any], chat_id: int, thread_id: int) -> 'TurnSession':
        return cls(
            chat_id=chat_id,
            thread_id=thread_id,
            conversation_id=data.get("conversation_id"),
            workspace_path=data.get("workspace_path"),
            model=data.get("model"),
            topic_name=data.get("topic_name"),
            last_synced_step_index=data.get("last_synced_step_index", 0),
            artifacts=data.get("artifacts"),
            effort=data.get("effort"),
        )

@dataclass(frozen=True)
class TurnResult:
    conversation_id: Optional[str]
    final_text: str
    artifacts: list[str]
    last_synced_step_index: int
    is_error: bool

def _preexec_setup():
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

ARTIFACT_TOOLS = frozenset({"write_to_file", "write_file", "edit_file"})
DELIVERABLE_EXTENSIONS = frozenset({
    ".md",
    ".pdf",
    ".png",
    ".jpg",
    ".jpeg",
    ".svg",
    ".html",
    ".csv",
    ".json",
})
SOURCE_CODE_EXTENSIONS = frozenset({
    ".py",
    ".ts",
    ".js",
    ".json",
    ".tsx",
    ".jsx",
})


def extract_artifact_candidate_path(parameters: dict[str, Any]) -> str | None:
    for key in ("Path", "TargetFile", "path", "file_path"):
        val = parameters.get(key)
        if val and isinstance(val, (str, Path)):
            s = str(val).strip()
            if s:
                return s
    return None


def is_deliverable_artifact(
    file_path: str | Path,
    parameters: dict[str, Any] | None = None,
) -> bool:
    params = parameters or {}
    if params.get("ArtifactMetadata"):
        return True

    p = Path(file_path)
    ext = p.suffix.lower()
    parts = p.parts
    is_artifact_dir = ".scratch" in parts or (".gemini" in parts and "brain" in parts)

    if ext in SOURCE_CODE_EXTENSIONS:
        if not is_artifact_dir:
            return False
        if ext in {".py", ".ts", ".js", ".tsx", ".jsx"}:
            return False

    if ext in DELIVERABLE_EXTENSIONS:
        return True

    return False


def resolve_and_validate_artifact_path(
    candidate: str | Path,
    working_dir: str | Path,
    allowed_dirs: Optional[Sequence[str | Path]] = None,
) -> Optional[Path]:
    candidate_str = str(candidate).strip()
    if not candidate_str:
        return None

    if candidate_str.startswith("file://"):
        candidate_str = unquote(urlparse(candidate_str).path)

    candidate_str = candidate_str.replace("\\", "/")
    unquoted = unquote(candidate_str)

    if "\x00" in candidate_str or "\x00" in unquoted:
        logger.warning("Security warning: Null byte detected in artifact path: %r", candidate_str)
        return None

    try:
        candidate_path = Path(unquoted)
        working_path = Path(working_dir).resolve()
        if candidate_path.is_absolute():
            resolved_path = candidate_path.resolve()
        else:
            resolved_path = (working_path / candidate_path).resolve()
    except (ValueError, OSError) as exc:
        logger.warning(
            "Security warning: Failed to resolve artifact path %r: %s",
            candidate_str,
            exc,
        )
        return None

    roots: list[Path] = [working_path]
    try:
        roots.append(config.BRAIN_DIR.resolve())
    except Exception:
        pass

    try:
        ide_brain = (config.USER_HOME_DIR / ".gemini" / "antigravity" / "brain").resolve()
        if ide_brain != config.BRAIN_DIR.resolve():
            roots.append(ide_brain)
    except Exception:
        pass

    if allowed_dirs:
        for ad in allowed_dirs:
            try:
                roots.append(Path(ad).resolve())
            except Exception:
                pass

    is_allowed = False
    for root in roots:
        try:
            if resolved_path.is_relative_to(root):
                is_allowed = True
                break
        except (ValueError, AttributeError):
            pass

    if not is_allowed:
        logger.warning(
            "Security warning: Artifact path escapes allowed directories: %s (raw: %r)",
            resolved_path,
            candidate_str,
        )
        return None

    return resolved_path



class TurnRunner:
    def __init__(
        self,
        db_path: Optional[Path] = None,
        heartbeat_interval: float = 4.0,
        process_launcher: Optional[Callable[..., Awaitable[asyncio.subprocess.Process]]] = None,
    ) -> None:
        self.db_path = db_path
        self.heartbeat_interval = heartbeat_interval
        self.process_launcher = process_launcher or asyncio.create_subprocess_exec
        self._launcher = self.process_launcher

    def _kill_process_group(self, pid: int, sig: signal.Signals) -> None:
        try:
            os.killpg(pid, sig)
        except (ProcessLookupError, Exception):
            pass

    async def run_turn(
        self,
        prompt: str,
        session: TurnSession | dict[str, Any],
        sink: ProgressSink,
        cwd: Optional[str | Path] = None,
        model: Optional[str] = None,
        timeout: float = 600.0,
        max_total_timeout: float = 1800.0,
        effort: Optional[str] = None,
    ) -> TurnResult:
        if isinstance(session, dict):
            chat_id = session.get("chat_id", 0)
            thread_id = session.get("thread_id", 0)
            sess = TurnSession.from_dict(session, chat_id=chat_id, thread_id=thread_id)
        else:
            sess = session

        workspace = str(cwd or sess.workspace_path or config.PROJECT_DIR)
        selected_model = model or sess.model or config.DEFAULT_MODEL
        current_conv_id = sess.conversation_id

        raw_effort = effort or getattr(sess, "effort", None)
        if isinstance(raw_effort, str):
            clean_effort = raw_effort.strip().lower()
            if clean_effort not in config.ALLOWED_EFFORTS:
                raw_effort = None
        else:
            raw_effort = None

        if not raw_effort and getattr(sess, "chat_id", None) is not None:
            try:
                topic_rec = await db.get_topic(
                    sess.chat_id, getattr(sess, "thread_id", 0), db_path=self.db_path
                )
                if topic_rec:
                    raw_effort = topic_rec.get("effort")
            except Exception as e:
                logger.warning(
                    "Database error fetching topic effort for chat %s thread %s: %s",
                    getattr(sess, "chat_id", 0),
                    getattr(sess, "thread_id", 0),
                    e,
                )

        if isinstance(raw_effort, str):
            clean_effort = raw_effort.strip().lower()
            selected_effort = (
                clean_effort
                if clean_effort in config.ALLOWED_EFFORTS
                else getattr(config, "DEFAULT_EFFORT", "medium")
            )
        else:
            selected_effort = getattr(config, "DEFAULT_EFFORT", "medium")

        if hasattr(sess, "effort"):
            sess.effort = selected_effort

        cwd_str = workspace
        if cwd_str.startswith("file://"):
            cwd_str = cwd_str[7:]
        target_dir = Path(cwd_str).resolve()
        target_dir.mkdir(parents=True, exist_ok=True)
        working_dir = str(target_dir)

        await sink.on_heartbeat()

        collected_artifacts: set[str] = set()
        delivered_milestones: list[str] = []
        final_content = ""
        current_step_text = ""
        is_error = False
        forwarded_artifacts: set[str] = set()
        max_step_index = sess.last_synced_step_index
        candidate_artifacts: set[Path] = set()
        if getattr(sess, "artifacts", None):
            for art in sess.artifacts:
                if art and isinstance(art, (str, Path)):
                    p = resolve_and_validate_artifact_path(art, working_dir)
                    if p is not None and is_deliverable_artifact(p):
                        candidate_artifacts.add(p)

        last_action_name = ""
        last_status_text = ""

        async def _forward_artifact(raw_path: str | Path) -> None:
            str_path = str(raw_path).strip()
            if not str_path or str_path in forwarded_artifacts:
                return
            p = resolve_and_validate_artifact_path(str_path, working_dir)
            if p is None:
                return
            if str(p) in forwarded_artifacts:
                forwarded_artifacts.add(str_path)
                return
            try:
                if not p.is_file():
                    logger.warning("Advisory warning: Artifact file not found on disk: %s", p)
                    return
                if p.stat().st_size == 0:
                    logger.warning("Advisory notice: Skipping 0-byte empty artifact file: %s", p)
                    return
            except (PermissionError, OSError) as exc:
                logger.warning("Filesystem error inspecting artifact %s: %s", p, exc)
                return
            collected_artifacts.add(str(p))
            guessed_type, _ = mimetypes.guess_type(str(p))
            mime_type = guessed_type or "application/octet-stream"
            try:
                res = await sink.on_artifact(p, mime_type)
                if res is not False:
                    forwarded_artifacts.add(str(p))
                    forwarded_artifacts.add(str_path)
            except (PermissionError, OSError) as exc:
                logger.warning("Filesystem error delivering artifact %s: %s", p, exc)
            except Exception as exc:
                logger.warning("Failed to deliver artifact %s: %s", p, exc)

        async def _heartbeat_worker():
            try:
                while True:
                    await asyncio.sleep(self.heartbeat_interval)
                    await sink.on_heartbeat()
            except asyncio.CancelledError:
                pass

        heartbeat_task = asyncio.create_task(_heartbeat_worker())

        mapped_model = agentapi.map_model(selected_model)
        project_id = agentapi.get_or_create_project_id(working_dir)

        cmd = [
            str(config.AGY_BIN),
            "-p", prompt,
            "--model", mapped_model,
            "--effort", selected_effort,
            "--print-timeout", "0",
            "--output-format", "stream-json",
            "--dangerously-skip-permissions",
            "--add-dir", working_dir,
            "--project", project_id,
        ]
        if current_conv_id:
            cmd.extend(["--conversation", current_conv_id])

        env = agentapi.get_antigravity_env(workspace_path=working_dir)

        proc = None
        stderr_drain_task = None
        stderr_chunks = []

        try:
            proc = await self.process_launcher(
                *cmd,
                cwd=working_dir,
                env=env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=10 * 1024 * 1024,
                preexec_fn=_preexec_setup
            )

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

            start_time = time.monotonic()
            last_activity_time = start_time

            while True:
                now = time.monotonic()
                time_since_activity = now - last_activity_time
                total_elapsed = now - start_time

                if time_since_activity >= timeout:
                    is_error = True
                    idle_mins = int(timeout // 60)
                    notice = f"_[⚠️ Output terhenti karena tidak ada aktivitas selama {idle_mins} menit]_"
                    final_content = f"{clean_agent_response(final_content)}\n\n{notice}" if final_content else notice
                    break

                if total_elapsed >= max_total_timeout:
                    is_error = True
                    total_mins = int(max_total_timeout // 60)
                    notice = f"_[⚠️ Output terpotong karena batas waktu total {total_mins} menit terlampaui]_"
                    final_content = f"{clean_agent_response(final_content)}\n\n{notice}" if final_content else notice
                    break

                wait_timeout = min(timeout - time_since_activity, max_total_timeout - total_elapsed)
                try:
                    line = await asyncio.wait_for(proc.stdout.readline(), timeout=max(0.005, wait_timeout))
                except asyncio.TimeoutError:
                    continue

                if not line:
                    break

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
                    if cid and cid != current_conv_id:
                        current_conv_id = cid
                        sess.conversation_id = cid
                        if sess.thread_id is not None:
                            await db.update_conversation_id(
                                sess.chat_id, sess.thread_id, cid, db_path=self.db_path
                            )

                elif event_type == "step_update":
                    su = data.get("step_update") if isinstance(data.get("step_update"), dict) else {}

                    try:
                        step_idx = int(su.get("step_index", -1))
                        if step_idx >= 0:
                            max_step_index = max(max_step_index, step_idx)
                    except (ValueError, TypeError):
                        pass

                    step_type = su.get("step_type")
                    state = su.get("state")
                    tool_name = su.get("tool_name", "") or ""
                    tool_info = su.get("tool_info") if isinstance(su.get("tool_info"), dict) else {}
                    effective_tool = tool_name or tool_info.get("name") or ""
                    if effective_tool in ARTIFACT_TOOLS and state in ("DONE", None):
                        params = (
                            tool_info.get("parameters")
                            if isinstance(tool_info.get("parameters"), dict)
                            else (su.get("parameters") if isinstance(su.get("parameters"), dict) else {})
                        )
                        candidate_str = extract_artifact_candidate_path(params)
                        if candidate_str:
                            resolved_file = resolve_and_validate_artifact_path(candidate_str, working_dir)
                            if resolved_file is not None and is_deliverable_artifact(resolved_file, params):
                                candidate_artifacts.add(resolved_file)
                                await _forward_artifact(resolved_file)

                    if step_type == "tool" and state == "ACTIVE":
                        display_name = agentapi.TOOL_NAME_MAP.get(tool_name, tool_name or "Working")
                        if display_name != last_action_name:
                            last_action_name = display_name
                            last_status_text = ""
                            status_text = f"⚙️ Running: `{display_name}`..."
                            await sink.on_status(status_text)

                    elif step_type in ("thinking", "thought") or su.get("thinking"):
                        raw_thinking = su.get("thinking") or su.get("text_delta", "")
                        transient_status = extract_transient_status(f"<thinking>{raw_thinking}</thinking>")
                        if transient_status and transient_status != last_status_text:
                            last_status_text = transient_status
                            await sink.on_status(transient_status)

                    elif step_type == "agent_response":
                        delta = su.get("text_delta", "")
                        if delta:
                            current_step_text += delta
                            final_content += delta
                            transient_status = extract_transient_status(current_step_text)
                            if transient_status and transient_status != last_status_text:
                                last_status_text = transient_status
                                await sink.on_status(transient_status)

                        if state == "DONE":
                            transient_status = extract_transient_status(current_step_text)
                            if transient_status and transient_status != last_status_text:
                                last_status_text = transient_status
                                await sink.on_status(transient_status)

                            cleaned_milestone = clean_agent_response(current_step_text)
                            if cleaned_milestone:
                                last_status_text = ""
                                ok = True
                                if hasattr(sink, "on_milestone"):
                                    res = await sink.on_milestone(cleaned_milestone)
                                    if res is False:
                                        ok = False
                                if ok:
                                    delivered_milestones.append(cleaned_milestone)
                            current_step_text = ""

                elif event_type == "result":
                    res = data.get("result") if isinstance(data.get("result"), dict) else {}
                    cid = res.get("conversation_id") or current_conv_id
                    if cid and cid != current_conv_id:
                        current_conv_id = cid
                        sess.conversation_id = cid
                        if sess.thread_id is not None:
                            await db.update_conversation_id(
                                sess.chat_id, sess.thread_id, cid, db_path=self.db_path
                            )
                    res_artifacts = res.get("artifacts")
                    if isinstance(res_artifacts, list):
                        for art in res_artifacts:
                            if art and isinstance(art, (str, Path)):
                                resolved_file = resolve_and_validate_artifact_path(art, working_dir)
                                if resolved_file is not None and is_deliverable_artifact(resolved_file):
                                    candidate_artifacts.add(resolved_file)
                    resp_text = res.get("response", "")
                    status = res.get("status", "SUCCESS")
                    err_msg = res.get("error", "")

                    if status == "ERROR" or (not resp_text and err_msg):
                        is_error = True
                        error_details = err_msg or "Internal agent execution error."
                        if final_content:
                            final_content = clean_agent_response(final_content)
                            final_content += f"\n\n⚠️ **Agent Error:** `{error_details}`"
                        else:
                            final_content = f"⚠️ Agent execution failed: `{error_details}`"
                    elif resp_text:
                        final_content = clean_agent_response(resp_text)
                    else:
                        final_content = clean_agent_response(final_content)

                    break

        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("TurnRunner encountered error during execution: %s", exc)
            final_content = str(exc)
            is_error = True
        finally:
            heartbeat_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat_task

            if proc is not None:
                if proc.returncode is None:
                    self._kill_process_group(proc.pid, signal.SIGTERM)
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=1.5)
                    except (asyncio.TimeoutError, ProcessLookupError, Exception):
                        self._kill_process_group(proc.pid, signal.SIGKILL)
                        try:
                            await proc.wait()
                        except (ProcessLookupError, Exception):
                            pass

                transport = getattr(proc, "_transport", None)
                if transport and not transport.is_closing():
                    try:
                        transport.close()
                    except Exception:
                        pass

            if stderr_drain_task:
                stderr_drain_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await stderr_drain_task

        if max_step_index > sess.last_synced_step_index and sess.thread_id is not None:
            try:
                await db.update_last_synced_step(sess.chat_id, sess.thread_id, max_step_index, db_path=self.db_path)
                sess.last_synced_step_index = max_step_index
            except Exception as e:
                logger.debug(
                    "Could not update last_synced_step for chat %d thread %d: %s", sess.chat_id, sess.thread_id, e
                )

        if proc and proc.returncode is not None and proc.returncode != 0 and not is_error:
            is_error = True
            stderr_out = b"".join(stderr_chunks).decode("utf-8", errors="replace").strip()
            err_details = stderr_out or f"Exited with code {proc.returncode}"
            clean_resp = clean_agent_response(final_content)
            if clean_resp:
                final_content = f"{clean_resp}\n\n⚠️ _[Eksekusi terhenti dengan kode {proc.returncode}: {err_details[:400]}]_"
            else:
                final_content = f"⚠️ Eksekusi agent terhenti dengan kode {proc.returncode}.\n`{err_details[:500]}`"

        if delivered_milestones and not is_error:
            clean_final = final_content.replace("\r\n", "\n").strip()
            for m in delivered_milestones:
                clean_m = m.replace("\r\n", "\n").strip()
                if clean_final.startswith(clean_m):
                    clean_final = clean_final[len(clean_m) :].strip()
                elif clean_m in clean_final:
                    clean_final = clean_final.replace(clean_m, "", 1).strip()
            clean_final = re.sub(r"\n{3,}", "\n\n", clean_final).strip()
            final_content = clean_final

        if is_error:
            await sink.on_error(final_content or "Agent execution failed.")
        else:
            for cand_path in sorted(candidate_artifacts):
                if str(cand_path) not in forwarded_artifacts:
                    await _forward_artifact(cand_path)

            verified_artifacts: list[str] = []
            for art_str in sorted(collected_artifacts):
                art_path = Path(art_str)
                try:
                    if not art_path.is_file():
                        logger.warning("Advisory warning: Artifact file not found on disk at completion: %s", art_path)
                    elif art_path.stat().st_size == 0:
                        logger.warning("Advisory notice: Skipping 0-byte empty artifact file at completion: %s", art_path)
                    else:
                        verified_artifacts.append(art_str)
                except (PermissionError, OSError) as exc:
                    logger.warning("Filesystem error inspecting artifact %s: %s", art_path, exc)

            collected_artifacts = set(verified_artifacts)
            if hasattr(sess, "artifacts"):
                sess.artifacts = list(verified_artifacts)

            await sink.on_complete(final_content, list(verified_artifacts))

        return TurnResult(
            conversation_id=current_conv_id,
            final_text=final_content,
            artifacts=list(sorted(collected_artifacts)),
            last_synced_step_index=max_step_index,
            is_error=is_error,
        )
