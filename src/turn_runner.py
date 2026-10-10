"""
Turn Runner Module (`src/turn_runner.py`)
Headless execution engine that manages the full lifecycle of an agent turn.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import mimetypes
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Protocol, runtime_checkable

from . import agentapi, config, db
from .workspace_hook import run_workspace_triage

logger = logging.getLogger("agy_telemote.turn_runner")

SPECIALIST_EMOJI_MAP: dict[str, str] = {
    "cody": "⚙️ [Cody]",
    "drew": "🔍 [Drew]",
    "alex": "✍️ [Alex]",
    "tom": "🎨 [Tom]",
}


@runtime_checkable
class ProgressSink(Protocol):
    """Transport-agnostic interface for receiving streaming turn execution progress."""

    async def on_heartbeat(self) -> None:
        """Periodic typing or liveness heartbeat signal."""
        ...

    async def on_status(self, text: str) -> None:
        """Informative status update (e.g. specialist badge, current action, thinking)."""
        ...

    async def on_artifact(self, path: Path, mime_type: str) -> None:
        """Deliverable file produced during the turn."""
        ...

    async def on_complete(self, text: str, artifacts: list[str]) -> None:
        """Turn successfully finished with final response content and artifacts."""
        ...

    async def on_error(self, error: str) -> None:
        """Turn failed with an error description."""
        ...


class InMemoryProgressSink:
    """In-memory collecting sink for deterministic verification without external services."""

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

    @classmethod
    def from_dict(cls, data: dict[str, Any], chat_id: int, thread_id: int) -> TurnSession:
        return cls(
            chat_id=chat_id,
            thread_id=thread_id,
            conversation_id=data.get("conversation_id"),
            workspace_path=data.get("workspace_path"),
            model=data.get("model"),
            topic_name=data.get("topic_name"),
            last_synced_step_index=data.get("last_synced_step_index", 0),
        )


class TurnRunner:
    """Coordinates turn lifecycle: triage, streaming subprocess, heartbeats, and database sync."""

    def __init__(
        self,
        db_path: Optional[Path] = None,
        heartbeat_interval: float = 4.0,
    ) -> None:
        self.db_path = db_path
        self.heartbeat_interval = heartbeat_interval

    async def run_turn(
        self,
        prompt: str,
        session: TurnSession | dict[str, Any],
        sink: ProgressSink,
        cwd: Optional[str | Path] = None,
        model: Optional[str] = None,
        timeout: float = 600.0,
        max_total_timeout: float = 1800.0,
    ) -> None:
        if isinstance(session, dict):
            chat_id = session.get("chat_id", 0)
            thread_id = session.get("thread_id", 0)
            sess = TurnSession.from_dict(session, chat_id=chat_id, thread_id=thread_id)
        else:
            sess = session

        workspace = str(cwd or sess.workspace_path or config.PROJECT_DIR)
        selected_model = model or sess.model or config.DEFAULT_MODEL
        current_conv_id = sess.conversation_id

        await sink.on_heartbeat()

        # Workspace triage hook (with timeout safeguard)
        try:
            triage_data = await run_workspace_triage(workspace, prompt, timeout=2.5)
            if triage_data:
                specialist = str(triage_data.get("primary_specialist") or "").lower()
                intent = str(triage_data.get("intent", "task"))
                if specialist in SPECIALIST_EMOJI_MAP:
                    badge = SPECIALIST_EMOJI_MAP[specialist]
                    status_text = f"{badge} Memproses `{intent}`..."
                    await sink.on_status(status_text)
        except Exception as hook_err:
            logger.debug("Workspace triage hook bypassed: %s", hook_err)

        collected_artifacts: list[str] = []
        delivered_milestones: list[str] = []
        final_content = ""
        is_error = False
        seen_artifacts: set[str] = set()

        async def _forward_artifact(raw_path: str | Path) -> None:
            str_path = str(raw_path).strip()
            if not str_path or str_path in seen_artifacts:
                return
            seen_artifacts.add(str_path)
            p = Path(str_path)
            guessed_type, _ = mimetypes.guess_type(str(p))
            mime_type = guessed_type or "application/octet-stream"
            await sink.on_artifact(p, mime_type)

        async def _heartbeat_worker():
            try:
                while True:
                    await asyncio.sleep(self.heartbeat_interval)
                    await sink.on_heartbeat()
            except asyncio.CancelledError:
                pass

        heartbeat_task = asyncio.create_task(_heartbeat_worker())
        try:
            async with contextlib.aclosing(
                agentapi.execute_and_stream_response(
                    prompt=prompt,
                    conversation_id=current_conv_id,
                    model=selected_model,
                    cwd=workspace,
                    timeout=timeout,
                    max_total_timeout=max_total_timeout,
                )
            ) as stream_gen:
                async for chunk in stream_gen:
                    await sink.on_heartbeat()
                    chunk_type = chunk.get("type")

                    if chunk_type == "init":
                        new_cid = chunk.get("conversation_id")
                        if new_cid and new_cid != current_conv_id:
                            current_conv_id = new_cid
                            sess.conversation_id = new_cid
                            if sess.thread_id:
                                await db.update_conversation_id(
                                    sess.thread_id, new_cid, db_path=self.db_path
                                )

                    elif chunk_type == "status":
                        status_text = chunk.get("status_text") or "💭 Berpikir..."
                        await sink.on_status(status_text)

                    elif chunk_type == "action":
                        action_name = chunk.get("action_name", "Bekerja")
                        status_text = (
                            chunk.get("status_text") or f"⚙️ Sedang: `{action_name}`..."
                        )
                        await sink.on_status(status_text)

                    elif chunk_type == "milestone":
                        milestone_text = chunk.get("content", "").strip()
                        if milestone_text:
                            ok = True
                            if hasattr(sink, "on_milestone"):
                                res = await sink.on_milestone(milestone_text)
                                if res is False:
                                    ok = False
                            if ok:
                                delivered_milestones.append(milestone_text)

                    elif chunk_type == "artifact":
                        art = chunk.get("path") or chunk.get("artifact")
                        if art:
                            await _forward_artifact(art)

                    for art in chunk.get("artifacts", []):
                        await _forward_artifact(art)

                    if chunk_type == "final":
                        raw_content = chunk.get("content", "")
                        clean_final = raw_content.replace("\r\n", "\n").strip()
                        if delivered_milestones:
                            for m in delivered_milestones:
                                clean_m = m.replace("\r\n", "\n").strip()
                                if clean_final.startswith(clean_m):
                                    clean_final = clean_final[len(clean_m) :].strip()
                                elif clean_m in clean_final:
                                    clean_final = clean_final.replace(clean_m, "", 1).strip()
                            clean_final = re.sub(r"\n{3,}", "\n\n", clean_final).strip()
                        final_content = clean_final
                        collected_artifacts = chunk.get("artifacts", [])
                        for art in collected_artifacts:
                            await _forward_artifact(art)
                        is_error = chunk.get("is_error", False)
                        new_cid = chunk.get("conversation_id")
                        if new_cid and not current_conv_id:
                            current_conv_id = new_cid
                            sess.conversation_id = new_cid
                            if sess.thread_id:
                                await db.update_conversation_id(
                                    sess.thread_id, new_cid, db_path=self.db_path
                                )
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

        if current_conv_id and sess.thread_id:
            try:
                steps = await agentapi.get_cascade_trajectory_steps(current_conv_id)
                if steps:
                    max_step = max(agentapi.extract_step_content(s)["step_index"] for s in steps)
                    await db.update_last_synced_step(sess.thread_id, max_step, db_path=self.db_path)
                    sess.last_synced_step_index = max_step
            except Exception as e:
                logger.debug(
                    "Could not update last_synced_step for thread %d: %s", sess.thread_id, e
                )

        if is_error:
            await sink.on_error(final_content or "Agent execution failed.")
        else:
            await sink.on_complete(final_content, collected_artifacts)
