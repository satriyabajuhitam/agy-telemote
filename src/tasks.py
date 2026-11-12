from __future__ import annotations

import asyncio
import collections
import contextlib
from dataclasses import dataclass
import inspect
import logging
from pathlib import Path
import time
from typing import Any, Callable, MutableMapping, Optional, Protocol, runtime_checkable

from . import presentation
from .config import MAX_CONCURRENT_AGENTS
from .intake import IngestedPrompt
from .turn_runner import ProgressSink, TurnRunner, TurnSession

logger = logging.getLogger("agy-telemote.tasks")


@dataclass(frozen=True)
class TopicQueueStatus:
    """Snapshot of topic queue state."""

    thread_id: int
    is_active: bool
    queued_count: int
    active_prompt: Optional[str] = None
    chat_id: Optional[int] = None


@dataclass
class QueuedTurn:
    """Private internal record of a queued turn."""

    prompt: IngestedPrompt
    enqueued_at: float
    status_msg_id: Optional[int] = None
    is_executing: bool = False
    _drained: bool = False
    initial_position: int = 0
    legacy_execute_fn: Optional[Callable[[], Any]] = None


@runtime_checkable
class QueueNotifier(Protocol):
    """Adapter interface receiving queue position transitions."""

    async def notify_queued(
        self, thread_id: int, prompt: IngestedPrompt, position: int
    ) -> Optional[int]:
        """Announce that a prompt has been placed at position #N in the queue.

        Returns the created status_msg_id if one was created, or existing status_msg_id.
        """
        ...

    async def notify_position_changed(
        self,
        thread_id: int,
        prompt: IngestedPrompt,
        new_position: int,
        status_msg_id: Optional[int],
    ) -> None:
        """Update an existing status bubble when a preceding queued turn completes."""
        ...

    async def notify_drained(
        self, thread_id: int, prompt: IngestedPrompt, status_msg_id: Optional[int]
    ) -> None:
        """Clean up status bubbles and reactions for a prompt drained before execution."""
        ...


class TelegramQueueNotifier:
    """Production implementation of QueueNotifier backed by src/presentation.py."""

    def _render_status_text(self, position: int, has_files: bool = False) -> str:
        """Render user-facing queue status message."""
        if position > 0:
            return (
                f"📥 Queued at position #{position}. Waiting for previous task to complete..."
            )
        return "⚙️ Connecting to agent..." if has_files else "🤔 Thinking..."

    async def notify_queued(
        self, thread_id: int, prompt: IngestedPrompt, position: int
    ) -> Optional[int]:
        if prompt.status_msg_id is not None:
            return prompt.status_msg_id

        bot = getattr(prompt, "bot", None)
        if not bot or not prompt.chat_id:
            return None

        txt = self._render_status_text(position, has_files=bool(prompt.files))
        try:
            msgs = await presentation.deliver_text(
                bot,
                prompt.chat_id,
                thread_id,
                txt,
            )
            if msgs and hasattr(msgs[0], "message_id"):
                return msgs[0].message_id
            return None
        except Exception as e:
            logger.warning("Could not send initial queue status: %s", e)
            return None

    async def notify_position_changed(
        self,
        thread_id: int,
        prompt: IngestedPrompt,
        new_position: int,
        status_msg_id: Optional[int],
    ) -> None:
        if status_msg_id is None:
            return

        bot = getattr(prompt, "bot", None)
        if not bot or not prompt.chat_id:
            return

        txt = self._render_status_text(new_position, has_files=bool(prompt.files))
        try:
            await presentation.safe_edit_message_text(
                bot,
                prompt.chat_id,
                status_msg_id,
                txt,
            )
        except Exception as e:
            logger.warning("Could not edit queue position status message: %s", e)

    async def notify_drained(
        self, thread_id: int, prompt: IngestedPrompt, status_msg_id: Optional[int]
    ) -> None:
        bot = getattr(prompt, "bot", None)
        if not bot or not prompt.chat_id:
            return

        if status_msg_id is not None:
            with contextlib.suppress(Exception):
                effective_bot = bot if hasattr(bot, "delete_message") else getattr(bot, "bot", bot)
                if effective_bot and hasattr(effective_bot, "delete_message"):
                    await effective_bot.delete_message(
                        chat_id=prompt.chat_id, message_id=status_msg_id
                    )

        if prompt.user_message_id is not None:
            with contextlib.suppress(Exception):
                await presentation.set_reaction(bot, prompt.chat_id, prompt.user_message_id, None)


class QueueItem:
    """A single queued prompt waiting to be processed."""

    __slots__ = ("prompt", "execute_fn", "position_callback")

    def __init__(
        self,
        prompt: str,
        execute_fn: Callable[[], Any],
        position_callback: Optional[Callable[[int], Any]] = None,
    ):
        self.prompt = prompt
        self.execute_fn = execute_fn
        self.position_callback = position_callback


class _TopicQueueBuffer:
    """Encapsulated FIFO queue maintaining an internal buffer for safe inspection."""

    def __init__(self) -> None:
        self._q: asyncio.Queue[QueuedTurn] = asyncio.Queue()
        self._pending: collections.deque[QueuedTurn] = collections.deque()

    async def put(self, turn: QueuedTurn) -> None:
        self._pending.append(turn)
        await self._q.put(turn)

    async def get(self) -> QueuedTurn:
        turn = await self._q.get()
        if self._pending:
            self._pending.popleft()
        return turn

    def get_nowait(self) -> QueuedTurn:
        turn = self._q.get_nowait()
        if self._pending:
            self._pending.popleft()
        return turn

    def task_done(self) -> None:
        self._q.task_done()

    def qsize(self) -> int:
        return self._q.qsize()

    def empty(self) -> bool:
        return self._q.empty()

    async def join(self) -> None:
        await self._q.join()

    def get_pending(self) -> list[QueuedTurn]:
        """Safely inspect remaining pending turns without accessing private queue attributes."""
        return list(self._pending)


class _TopicKeyDict(collections.UserDict):
    """Dictionary keyed by composite (chat_id, thread_id) with fallback lookup for bare thread_id ints.

    Bare integer subscripting (dict[thread_id]) is reserved strictly for single-user
    legacy test backward compatibility.
    """

    def _resolve_int_key(self, thread_id: int) -> tuple[int, int]:
        default_key = (0, thread_id)
        if type(thread_id) is not int:
            return default_key
        # Check for explicit legacy single-user default key (0, thread_id)
        for k in self.data.keys():
            if (
                isinstance(k, tuple)
                and len(k) == 2
                and type(k[1]) is int
                and k[1] == thread_id
                and type(k[0]) is int
                and k[0] == 0
            ):
                return k
        # Fallback to any composite key matching thread_id where the topic id is int
        for k in self.data.keys():
            if (
                isinstance(k, tuple)
                and len(k) == 2
                and type(k[0]) is int
                and type(k[1]) is int
                and k[1] == thread_id
            ):
                return k
        return default_key

    def _norm(self, key: Any) -> Any:
        if type(key) is int:
            return self._resolve_int_key(key)
        return key

    def __getitem__(self, key: Any) -> Any:
        return self.data[self._norm(key)]

    def __setitem__(self, key: Any, value: Any) -> None:
        self.data[self._norm(key)] = value

    def __delitem__(self, key: Any) -> None:
        del self.data[self._norm(key)]

    def __contains__(self, key: Any) -> bool:
        return self._norm(key) in self.data

    def get(self, key: Any, default: Any = None) -> Any:
        return self.data.get(self._norm(key), default)

    def pop(self, key: Any, *args: Any) -> Any:
        return self.data.pop(self._norm(key), *args)

    def setdefault(self, key: Any, default: Any = None) -> Any:
        return self.data.setdefault(self._norm(key), default)


class TopicQueue:
    """Per-topic FIFO queue ensuring serial turn execution and bounded global concurrency."""

    def __init__(
        self,
        max_concurrent: int = MAX_CONCURRENT_AGENTS,
        turn_runner: Optional[Any] = None,
        notifier: Optional[QueueNotifier] = None,
        sink_factory: Optional[
            Callable[[IngestedPrompt, TurnSession, Optional[int]], ProgressSink]
        ] = None,
        concurrency_semaphore: Optional[asyncio.Semaphore] = None,
    ) -> None:
        self._concurrency_semaphore = concurrency_semaphore or asyncio.Semaphore(max_concurrent)
        self._turn_runner = turn_runner
        self._notifier: QueueNotifier = notifier or TelegramQueueNotifier()
        self._sink_factory = sink_factory
        self._queues: MutableMapping[tuple[int, int], _TopicQueueBuffer] = _TopicKeyDict()
        self._workers: MutableMapping[tuple[int, int], asyncio.Task[None]] = _TopicKeyDict()
        self._active_tasks: MutableMapping[tuple[int, int], asyncio.Task[None]] = _TopicKeyDict()
        self._active_turns: MutableMapping[tuple[int, int], QueuedTurn] = _TopicKeyDict()
        self._active_prompts: MutableMapping[tuple[int, int], str] = _TopicKeyDict()
        self._dispatching: MutableMapping[tuple[int, int], int] = _TopicKeyDict()
        self._is_shutting_down: bool = False

    def _normalize_key(
        self, key: tuple[int, int] | int, chat_id: Optional[int] = None
    ) -> tuple[int, int]:
        if isinstance(key, tuple):
            return key
        if chat_id is not None:
            return (chat_id, key)
        resolved = self._resolve_keys(key, None)
        return resolved[0] if resolved else (0, key)

    def _resolve_keys(
        self, thread_id: int, chat_id: Optional[int] = None
    ) -> list[tuple[int, int]]:
        if type(thread_id) is not int:
            return []
        if chat_id is not None:
            if type(chat_id) is not int:
                return []
            return [(chat_id, thread_id)]
        matched: list[tuple[int, int]] = []
        seen: set[tuple[int, int]] = set()
        for store in (
            self._queues,
            self._active_tasks,
            self._active_turns,
            self._active_prompts,
            self._workers,
            self._dispatching,
        ):
            for k in store.keys():
                if (
                    isinstance(k, tuple)
                    and len(k) == 2
                    and type(k[0]) is int
                    and type(k[1]) is int
                    and k[1] == thread_id
                    and k not in seen
                ):
                    seen.add(k)
                    matched.append(k)
        return matched if matched else [(0, thread_id)]

    def _get_or_create_queue(self, key: tuple[int, int] | int) -> _TopicQueueBuffer:
        norm_key = self._normalize_key(key)
        if norm_key not in self._queues:
            self._queues[norm_key] = _TopicQueueBuffer()
        return self._queues[norm_key]

    def _calculate_position(self, key: tuple[int, int] | int, q: _TopicQueueBuffer) -> int:
        """Calculate queue position taking into account active turn, semaphore status, and in-flight dispatches."""
        norm_key = self._normalize_key(key)
        active_turn = self._active_turns.get(norm_key)
        if active_turn:
            offset = 1 if active_turn.is_executing else 2
        elif self._concurrency_semaphore.locked():
            offset = 1
        else:
            offset = 0

        in_flight = max(0, self._dispatching.get(norm_key, 0) - 1)
        return offset + q.qsize() + in_flight

    async def dispatch(self, prompt: IngestedPrompt) -> int:
        """Enqueue an IngestedPrompt for execution. Returns 0-based queue position.

        Announces queue position via notifier.
        Starts per-topic consumer task if not already running.
        Raises RuntimeError if TopicQueue is currently shutting down.
        """
        if self._is_shutting_down:
            raise RuntimeError("Cannot dispatch turn: TopicQueue is shutting down.")

        chat_id = prompt.chat_id or 0
        thread_id = prompt.thread_id
        key = (chat_id, thread_id)
        self._dispatching[key] = self._dispatching.get(key, 0) + 1
        status_msg_id = prompt.status_msg_id
        notified = False
        try:
            q = self._get_or_create_queue(key)
            position = self._calculate_position(key, q)

            notified_id = await self._notifier.notify_queued(thread_id, prompt, position)
            notified = True
            if status_msg_id is None:
                status_msg_id = notified_id

            if self._is_shutting_down:
                with contextlib.suppress(Exception):
                    await self._notifier.notify_drained(thread_id, prompt, status_msg_id)
                raise RuntimeError("Cannot dispatch turn: TopicQueue is shutting down.")

            turn = QueuedTurn(
                prompt=prompt,
                enqueued_at=time.time(),
                status_msg_id=status_msg_id,
                initial_position=position,
            )
            q = self._get_or_create_queue(key)
            await q.put(turn)

            if key not in self._workers or self._workers[key].done():
                self._workers[key] = asyncio.create_task(self._consumer(key))

            return position
        except asyncio.CancelledError:
            if notified and status_msg_id is not None:
                with contextlib.suppress(Exception):
                    await self._notifier.notify_drained(thread_id, prompt, status_msg_id)
            raise
        finally:
            self._dispatching[key] = self._dispatching.get(key, 1) - 1
            if self._dispatching[key] <= 0:
                self._dispatching.pop(key, None)
                if (
                    (key not in self._workers or self._workers[key].done())
                    and not self.is_active(thread_id, chat_id=chat_id)
                    and key in self._queues
                    and self._queues[key].empty()
                ):
                    self._queues.pop(key, None)
                    self._workers.pop(key, None)

    async def enqueue(
        self, thread_id: int, item: QueueItem, chat_id: Optional[int] = None
    ) -> int:
        """Legacy enqueue method for backwards compatibility."""
        effective_chat_id = chat_id or 0
        key = (effective_chat_id, thread_id)
        q = self._get_or_create_queue(key)
        position = self._calculate_position(key, q)

        prompt = IngestedPrompt(
            chat_id=effective_chat_id,
            thread_id=thread_id,
            user_message_id=None,
            prompt=item.prompt,
            files=(),
        )
        turn = QueuedTurn(
            prompt=prompt,
            enqueued_at=time.time(),
            initial_position=position,
            legacy_execute_fn=getattr(item, "execute_fn", None),
        )
        await q.put(turn)

        if key not in self._workers or self._workers[key].done():
            self._workers[key] = asyncio.create_task(self._consumer(key))

        return position

    async def _safe_notify_drained(self, thread_id: int, turn: QueuedTurn) -> None:
        """Centralized helper to safely notify that a queued or active turn was drained/cancelled."""
        if hasattr(turn, "prompt") and not getattr(turn, "_drained", False):
            turn._drained = True
            status_msg_id = getattr(turn, "status_msg_id", None)
            if status_msg_id is None and hasattr(turn, "prompt"):
                status_msg_id = getattr(turn.prompt, "status_msg_id", None)
            effective_thread_id = (
                thread_id if thread_id is not None else getattr(turn.prompt, "thread_id", 0)
            )
            with contextlib.suppress(Exception):
                await self._notifier.notify_drained(
                    effective_thread_id, turn.prompt, status_msg_id
                )

    async def _consumer(self, key: tuple[int, int] | int) -> None:
        """Consumes the queue for a given (chat_id, thread_id) topic sequentially."""
        norm_key = self._normalize_key(key)
        chat_id, thread_id = norm_key
        try:
            q = self._get_or_create_queue(norm_key)
            while not q.empty():
                turn = await q.get()
                self._active_turns[norm_key] = turn

                async def _run_wrapped() -> None:
                    try:
                        async with self._concurrency_semaphore:
                            turn.is_executing = True
                            if turn.initial_position > 0 and turn.status_msg_id is not None:
                                with contextlib.suppress(Exception):
                                    await self._notifier.notify_position_changed(
                                        thread_id, turn.prompt, 0, turn.status_msg_id
                                    )
                            if turn.legacy_execute_fn:
                                res = turn.legacy_execute_fn()
                                if inspect.isawaitable(res):
                                    await res
                            else:
                                await self._execute_turn(turn)
                    except asyncio.CancelledError:
                        await self._safe_notify_drained(thread_id, turn)
                        raise

                turn_task = asyncio.create_task(_run_wrapped())
                self._active_tasks[norm_key] = turn_task
                self._active_prompts[norm_key] = turn.prompt.prompt

                try:
                    await turn_task
                except asyncio.CancelledError:
                    if not turn_task.done():
                        turn_task.cancel()
                        with contextlib.suppress(asyncio.CancelledError, Exception):
                            await turn_task
                    logger.info(
                        "Thread %d (chat %d): turn execution cancelled", thread_id, chat_id
                    )
                    await self._safe_notify_drained(thread_id, turn)
                    curr = asyncio.current_task()
                    cancelling = getattr(curr, "cancelling", None)
                    if cancelling is not None and cancelling() > 0:
                        raise
                    elif curr is not None and curr.cancelled():
                        raise
                except Exception as e:
                    logger.exception(
                        "Thread %d (chat %d): turn execution failed: %s", thread_id, chat_id, e
                    )
                finally:
                    self._active_tasks.pop(norm_key, None)
                    self._active_prompts.pop(norm_key, None)
                    self._active_turns.pop(norm_key, None)
                    q.task_done()

                # Recalculate positions and notify waiting items
                for new_pos, remaining in enumerate(q.get_pending(), 1):
                    try:
                        await self._notifier.notify_position_changed(
                            thread_id, remaining.prompt, new_pos, remaining.status_msg_id
                        )
                    except Exception as e:
                        logger.warning(
                            "Error notifying position change in thread %d (chat %d): %s",
                            thread_id,
                            chat_id,
                            e,
                        )
        finally:
            q = self._queues.get(norm_key)
            if q is not None and not q.empty() and not self._is_shutting_down:
                self._workers[norm_key] = asyncio.create_task(self._consumer(norm_key))
            elif self._dispatching.get(norm_key, 0) > 0:
                self._workers.pop(norm_key, None)
            else:
                self._queues.pop(norm_key, None)
                self._workers.pop(norm_key, None)

    async def _execute_turn(self, turn: QueuedTurn) -> None:
        prompt = turn.prompt
        thread_id = prompt.thread_id

        # 1. Resolve Target Project, model, conversation_id from DB
        from . import config, db

        topic = await db.get_topic(prompt.chat_id, thread_id)
        raw_ws = topic.get("workspace_path", "") if topic else ""
        project_root = Path(config.PROJECT_DIR).resolve()
        workspace = str(project_root)
        ws_error: Optional[str] = None

        if raw_ws:
            try:
                candidate = Path(raw_ws).resolve()
            except Exception:
                candidate = None

            if candidate == project_root:
                # [EDGE-TURN-BIND-01]: Default Home Anchor execution
                workspace = str(project_root)
            elif getattr(config, "LOCK_SINGLE_PROJECT", False):
                if candidate is not None and candidate.is_dir() and (
                    candidate == project_root or candidate.is_relative_to(project_root)
                ):
                    workspace = str(candidate)
                else:
                    workspace = str(project_root)
            else:
                try:
                    from .workspace import resolve_workspace_target
                    resolved_ws = resolve_workspace_target(raw_ws)
                    if resolved_ws.path.is_dir():
                        workspace = str(resolved_ws.path)
                    else:
                        ws_error = str(resolved_ws.path)
                except Exception:
                    ws_error = str(candidate) if candidate is not None else str(raw_ws)

        model = topic.get("model", config.DEFAULT_MODEL) if topic else config.DEFAULT_MODEL
        effort = (
            topic.get("effort")
            if topic and topic.get("effort") in config.ALLOWED_EFFORTS
            else getattr(config, "DEFAULT_EFFORT", "medium")
        )
        session = TurnSession(
            chat_id=prompt.chat_id,
            thread_id=thread_id,
            conversation_id=topic.get("conversation_id") if topic else None,
            workspace_path=workspace,
            model=model,
            topic_name=topic.get("topic_name") if topic else None,
            effort=effort,
        )

        # 2. ProgressSink creation via sink_factory or default TelegramProgressSink
        if self._sink_factory is not None:
            sink = self._sink_factory(prompt, session, turn.status_msg_id)
        else:
            sink = presentation.TelegramProgressSink(
                bot=prompt.bot,
                chat_id=prompt.chat_id,
                thread_id=thread_id,
                status_msg_id=turn.status_msg_id,
                user_message_id=prompt.user_message_id,
            )

        # 3. TurnRunner execution
        runner = self._turn_runner or TurnRunner()
        try:
            if ws_error is not None:
                err_msg = (
                    f"Bound workspace directory '{ws_error}' does not exist or is not a directory. "
                    f"Use '/bind {raw_ws} --create' to create it, or '/bind default' to reset to default workspace."
                )
                logger.error(
                    "Turn execution failed closed for chat %d thread %d: %s",
                    prompt.chat_id,
                    thread_id,
                    err_msg,
                )
                if hasattr(sink, "on_error"):
                    await sink.on_error(err_msg)
                if prompt.user_message_id and prompt.bot:
                    with contextlib.suppress(Exception):
                        await presentation.set_reaction(
                            prompt.bot, prompt.chat_id, prompt.user_message_id, None
                        )
                return

            result = await runner.run_turn(
                prompt=prompt.prompt,
                session=session,
                sink=sink,
                cwd=workspace,
                model=model,
            )
            logger.info(
                "Turn completed for thread %d: conversation_id=%s, last_synced_step_index=%d, is_error=%s",
                thread_id,
                getattr(result, "conversation_id", None),
                getattr(result, "last_synced_step_index", 0),
                getattr(result, "is_error", False),
            )
            if (
                hasattr(result, "is_error")
                and result.is_error
                and prompt.user_message_id
                and prompt.bot
            ):
                await presentation.set_reaction(
                    prompt.bot, prompt.chat_id, prompt.user_message_id, None
                )
        except (asyncio.CancelledError, Exception) as exc:
            is_cancel = isinstance(exc, asyncio.CancelledError)
            if is_cancel:
                logger.info("Task for thread %d was cancelled.", thread_id)
            else:
                logger.exception("Error executing turn for thread %d: %s", thread_id, exc)
            if prompt.user_message_id and prompt.bot:
                with contextlib.suppress(Exception):
                    await presentation.set_reaction(
                        prompt.bot, prompt.chat_id, prompt.user_message_id, None
                    )
            raise
        finally:
            current_sink_status_id = getattr(sink, "status_msg_id", None)
            if current_sink_status_id is not None:
                turn.status_msg_id = current_sink_status_id
            if hasattr(sink, "_safe_delete_status"):
                with contextlib.suppress(Exception):
                    await sink._safe_delete_status()

    def cancel(self, thread_id: int, chat_id: Optional[int] = None) -> bool:
        """Cancel the currently executing turn task for a topic."""
        cancelled = False
        for key in self._resolve_keys(thread_id, chat_id):
            task = self._active_tasks.get(key)
            if task and not task.done():
                task.cancel()
                cancelled = True
        return cancelled

    async def _drain_single(self, key: tuple[int, int] | int) -> int:
        norm_key = self._normalize_key(key)
        chat_id, thread_id = norm_key
        active_task = self._active_tasks.get(norm_key)
        active_turn = self._active_turns.get(norm_key)
        drained_turns: list[QueuedTurn] = []

        was_active_running = bool(active_task and not active_task.done() and active_turn)
        was_contended = bool(was_active_running and not active_turn.is_executing)
        if was_contended and active_turn:
            drained_turns.append(active_turn)

        if active_task and not active_task.done():
            active_task.cancel()

        # Immediately purge all pending queued items from q so consumer cannot pick up new work
        q = self._queues.get(norm_key)
        if q:
            while not q.empty():
                try:
                    turn = q.get_nowait()
                    q.task_done()
                    drained_turns.append(turn)
                except asyncio.QueueEmpty:
                    break

        pending_drained_count = len(drained_turns)
        if was_active_running and active_turn and active_turn not in drained_turns:
            drained_turns.append(active_turn)

        # Await active task cancellation to guarantee permit release and cleanup
        if active_task and not active_task.done():
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await active_task

        worker = self._workers.get(norm_key)
        if worker and not worker.done():
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await worker

        # Notify drained items defensively (including cancelled active turn if not yet notified)
        for turn in drained_turns:
            await self._safe_notify_drained(thread_id, turn)

        return pending_drained_count

    async def drain(self, thread_id: int, chat_id: Optional[int] = None) -> int:
        """Cancel active turn AND drain all pending queued prompts for a topic.

        Cleans up status bubbles and reactions for cancelled/unexecuted prompts via notifier.
        Returns total number of pending items drained.
        """
        total_drained = 0
        for key in self._resolve_keys(thread_id, chat_id):
            total_drained += await self._drain_single(key)
        return total_drained

    def is_active(self, thread_id: int, chat_id: Optional[int] = None) -> bool:
        for key in self._resolve_keys(thread_id, chat_id):
            task = self._active_tasks.get(key)
            if task and not task.done():
                return True
            if key in self._active_turns:
                return True
        return False

    def queue_size(self, thread_id: int, chat_id: Optional[int] = None) -> int:
        total = 0
        for key in self._resolve_keys(thread_id, chat_id):
            q = self._queues.get(key)
            if q:
                total += q.qsize()
        return total

    def is_topic_busy(self, thread_id: int, chat_id: Optional[int] = None) -> bool:
        """Return True if a turn is actively running or queued in the topic."""
        return self.is_active(thread_id, chat_id=chat_id) or self.queue_size(thread_id, chat_id=chat_id) > 0

    def count(self) -> int:
        return sum(1 for t in self._active_tasks.values() if not t.done())

    def queued_count(self) -> int:
        return sum(q.qsize() for q in self._queues.values())

    def status(self, thread_id: int, chat_id: Optional[int] = None) -> TopicQueueStatus:
        active_prompt: Optional[str] = None
        keys = sorted(
            self._resolve_keys(thread_id, chat_id),
            key=lambda k: (0 if k[0] != 0 else 1, k[0]),
        )
        resolved_chat_id = chat_id
        active_key = None
        for key in keys:
            task = self._active_tasks.get(key)
            has_active_task = bool(task and not task.done())
            if key in self._active_prompts or has_active_task:
                active_key = key
                if key in self._active_prompts:
                    active_prompt = self._active_prompts[key]
                if resolved_chat_id is None and key[0] != 0:
                    resolved_chat_id = key[0]
                break
        if resolved_chat_id is None and active_key is None:
            for key in keys:
                if key[0] != 0 and self.queue_size(thread_id, chat_id=key[0]) > 0:
                    resolved_chat_id = key[0]
                    break
            if resolved_chat_id is None:
                for key in keys:
                    if key[0] != 0:
                        resolved_chat_id = key[0]
                        break
        effective_chat_id = chat_id if chat_id is not None else resolved_chat_id
        return TopicQueueStatus(
            thread_id=thread_id,
            is_active=self.is_active(thread_id, chat_id=effective_chat_id),
            queued_count=self.queue_size(thread_id, chat_id=effective_chat_id),
            active_prompt=active_prompt,
            chat_id=resolved_chat_id,
        )

    async def join(self, thread_id: int, chat_id: Optional[int] = None) -> None:
        for key in self._resolve_keys(thread_id, chat_id):
            q = self._queues.get(key)
            if q:
                await q.join()

    async def cancel_all(self, timeout: float = 3.0) -> None:
        """Set shutdown flag, cancel all active tasks, drain all queues, and await consumer termination cleanly."""
        self._is_shutting_down = True

        async def _invoke_drain(key: tuple[int, int] | int) -> int:
            if isinstance(key, tuple):
                c_id, t_id = key
                return await self.drain(t_id, chat_id=c_id)
            return await self.drain(key)

        async def _teardown() -> None:
            all_keys = (
                set(self._queues.keys())
                | set(self._active_tasks.keys())
                | set(self._active_turns.keys())
            )
            if all_keys:
                await asyncio.gather(
                    *(_invoke_drain(k) for k in all_keys),
                    return_exceptions=True,
                )
            workers = [w for w in self._workers.values() if not w.done()]
            for w in workers:
                w.cancel()
            if workers:
                await asyncio.gather(*workers, return_exceptions=True)

        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(_teardown(), timeout=timeout)


# Backwards-compatibility aliases (DEPRECATED: Use TopicQueue and topic_queue)
# TaskRegistry and registry are deprecated and preserved solely for backwards-compatibility.
TaskRegistry = TopicQueue
topic_queue = TopicQueue()
registry = topic_queue
