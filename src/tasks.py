from __future__ import annotations

import asyncio
import collections
import contextlib
from dataclasses import dataclass
import inspect
import logging
from pathlib import Path
import time
from typing import Any, Callable, Optional, Protocol, runtime_checkable

from . import presentation
from .intake import IngestedPrompt
from .turn_runner import ProgressSink, TurnRunner, TurnSession

logger = logging.getLogger("agy-telemote.tasks")

# Maximum concurrent agent executions across all topics
MAX_CONCURRENT_AGENTS = 2


@dataclass(frozen=True)
class TopicQueueStatus:
    """Snapshot of topic queue state."""

    thread_id: int
    is_active: bool
    queued_count: int
    active_prompt: Optional[str] = None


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
        self._queues: dict[int, _TopicQueueBuffer] = {}
        self._workers: dict[int, asyncio.Task[None]] = {}
        self._active_tasks: dict[int, asyncio.Task[None]] = {}
        self._active_turns: dict[int, QueuedTurn] = {}
        self._active_prompts: dict[int, str] = {}
        self._dispatching: dict[int, int] = {}
        self._is_shutting_down: bool = False

    def _get_or_create_queue(self, thread_id: int) -> _TopicQueueBuffer:
        if thread_id not in self._queues:
            self._queues[thread_id] = _TopicQueueBuffer()
        return self._queues[thread_id]

    def _calculate_position(self, thread_id: int, q: _TopicQueueBuffer) -> int:
        """Calculate queue position taking into account active turn, semaphore status, and in-flight dispatches."""
        active_turn = self._active_turns.get(thread_id)
        if active_turn:
            offset = 1 if active_turn.is_executing else 2
        elif self._concurrency_semaphore.locked():
            offset = 1
        else:
            offset = 0

        in_flight = max(0, self._dispatching.get(thread_id, 0) - 1)
        return offset + q.qsize() + in_flight

    async def dispatch(self, prompt: IngestedPrompt) -> int:
        """Enqueue an IngestedPrompt for execution. Returns 0-based queue position.

        Announces queue position via notifier.
        Starts per-topic consumer task if not already running.
        Raises RuntimeError if TopicQueue is currently shutting down.
        """
        if self._is_shutting_down:
            raise RuntimeError("Cannot dispatch turn: TopicQueue is shutting down.")

        thread_id = prompt.thread_id
        self._dispatching[thread_id] = self._dispatching.get(thread_id, 0) + 1
        status_msg_id = prompt.status_msg_id
        notified = False
        try:
            q = self._get_or_create_queue(thread_id)
            position = self._calculate_position(thread_id, q)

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
            q = self._get_or_create_queue(thread_id)
            await q.put(turn)

            if thread_id not in self._workers or self._workers[thread_id].done():
                self._workers[thread_id] = asyncio.create_task(self._consumer(thread_id))

            return position
        except asyncio.CancelledError:
            if notified and status_msg_id is not None:
                with contextlib.suppress(Exception):
                    await self._notifier.notify_drained(thread_id, prompt, status_msg_id)
            raise
        finally:
            self._dispatching[thread_id] -= 1
            if self._dispatching[thread_id] <= 0:
                self._dispatching.pop(thread_id, None)
                if (
                    (thread_id not in self._workers or self._workers[thread_id].done())
                    and not self.is_active(thread_id)
                    and thread_id in self._queues
                    and self._queues[thread_id].empty()
                ):
                    self._queues.pop(thread_id, None)
                    self._workers.pop(thread_id, None)

    async def enqueue(self, thread_id: int, item: QueueItem) -> int:
        """Legacy enqueue method for backwards compatibility."""
        q = self._get_or_create_queue(thread_id)
        position = self._calculate_position(thread_id, q)

        prompt = IngestedPrompt(
            chat_id=0,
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

        if thread_id not in self._workers or self._workers[thread_id].done():
            self._workers[thread_id] = asyncio.create_task(self._consumer(thread_id))

        return position

    async def _consumer(self, thread_id: int) -> None:
        """Consumes the queue for a given thread sequentially."""
        try:
            q = self._get_or_create_queue(thread_id)
            while not q.empty():
                turn = await q.get()
                self._active_turns[thread_id] = turn

                async def _run_wrapped() -> None:
                    acquired = False
                    try:
                        async with self._concurrency_semaphore:
                            acquired = True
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
                        if not acquired and not getattr(turn, "_drained", False):
                            turn._drained = True
                            with contextlib.suppress(Exception):
                                await self._notifier.notify_drained(
                                    thread_id, turn.prompt, turn.status_msg_id
                                )
                        raise

                turn_task = asyncio.create_task(_run_wrapped())
                self._active_tasks[thread_id] = turn_task
                self._active_prompts[thread_id] = turn.prompt.prompt

                try:
                    await turn_task
                except asyncio.CancelledError:
                    logger.info("Thread %d: turn execution cancelled", thread_id)
                    if not turn.is_executing and not getattr(turn, "_drained", False):
                        turn._drained = True
                        with contextlib.suppress(Exception):
                            await self._notifier.notify_drained(
                                thread_id, turn.prompt, turn.status_msg_id
                            )
                except Exception as e:
                    logger.exception("Thread %d: turn execution failed: %s", thread_id, e)
                finally:
                    self._active_tasks.pop(thread_id, None)
                    self._active_prompts.pop(thread_id, None)
                    self._active_turns.pop(thread_id, None)
                    q.task_done()

                # Recalculate positions and notify waiting items
                for new_pos, remaining in enumerate(q.get_pending(), 1):
                    try:
                        await self._notifier.notify_position_changed(
                            thread_id, remaining.prompt, new_pos, remaining.status_msg_id
                        )
                    except Exception as e:
                        logger.warning(
                            "Error notifying position change in thread %d: %s", thread_id, e
                        )
        finally:
            q = self._queues.get(thread_id)
            if q is not None and not q.empty() and not self._is_shutting_down:
                self._workers[thread_id] = asyncio.create_task(self._consumer(thread_id))
            elif self._dispatching.get(thread_id, 0) > 0:
                self._workers.pop(thread_id, None)
            else:
                self._queues.pop(thread_id, None)
                self._workers.pop(thread_id, None)

    async def _execute_turn(self, turn: QueuedTurn) -> None:
        prompt = turn.prompt
        thread_id = prompt.thread_id

        # 1. Resolve Target Project, model, conversation_id from DB
        from . import config, db

        topic = await db.get_topic(prompt.chat_id, thread_id)
        raw_ws = topic.get("workspace_path", "") if topic else ""
        project_root = Path(config.PROJECT_DIR).resolve()
        workspace = str(project_root)
        if raw_ws:
            try:
                ws_path = Path(raw_ws).resolve()
                if ws_path.is_dir() and (
                    ws_path == project_root or ws_path.is_relative_to(project_root)
                ):
                    workspace = str(ws_path)
            except Exception:
                workspace = str(project_root)
        model = topic.get("model", config.DEFAULT_MODEL) if topic else config.DEFAULT_MODEL
        session = TurnSession(
            chat_id=prompt.chat_id,
            thread_id=thread_id,
            conversation_id=topic.get("conversation_id") if topic else None,
            workspace_path=workspace,
            model=model,
            topic_name=topic.get("topic_name") if topic else None,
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
            if hasattr(sink, "_safe_delete_status"):
                with contextlib.suppress(Exception):
                    await sink._safe_delete_status()

    def cancel(self, thread_id: int) -> bool:
        """Cancel the currently executing turn task for a topic."""
        task = self._active_tasks.get(thread_id)
        if task and not task.done():
            task.cancel()
            return True
        return False

    async def drain(self, thread_id: int) -> int:
        """Cancel active turn AND drain all pending queued prompts for a topic.

        Cleans up status bubbles and reactions for unexecuted pending prompts via notifier.
        Returns total number of pending items drained.
        """
        # 1. Cancel active turn task
        active_task = self._active_tasks.get(thread_id)
        active_turn = self._active_turns.get(thread_id)
        drained_turns: list[QueuedTurn] = []

        was_contended = bool(
            active_task
            and not active_task.done()
            and active_turn
            and not active_turn.is_executing
        )
        if was_contended and active_turn:
            drained_turns.append(active_turn)

        if active_task and not active_task.done():
            active_task.cancel()

        # 2. Immediately purge all pending queued items from q so consumer cannot pick up new work
        q = self._queues.get(thread_id)
        if q:
            while not q.empty():
                try:
                    turn = q.get_nowait()
                    q.task_done()
                    drained_turns.append(turn)
                except asyncio.QueueEmpty:
                    break

        # 3. Await active task cancellation to guarantee permit release and cleanup
        if active_task and not active_task.done():
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await active_task

        worker = self._workers.get(thread_id)
        if worker and not worker.done():
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await worker

        # 4. Notify drained items defensively
        for turn in drained_turns:
            if hasattr(turn, "prompt") and not getattr(turn, "_drained", False):
                turn._drained = True
                with contextlib.suppress(Exception):
                    await self._notifier.notify_drained(
                        thread_id, turn.prompt, getattr(turn, "status_msg_id", None)
                    )

        return len(drained_turns)

    def is_active(self, thread_id: int) -> bool:
        task = self._active_tasks.get(thread_id)
        return bool(task and not task.done())

    def queue_size(self, thread_id: int) -> int:
        q = self._queues.get(thread_id)
        return q.qsize() if q else 0

    def count(self) -> int:
        return sum(1 for t in self._active_tasks.values() if not t.done())

    def queued_count(self) -> int:
        return sum(q.qsize() for q in self._queues.values())

    def status(self, thread_id: int) -> TopicQueueStatus:
        return TopicQueueStatus(
            thread_id=thread_id,
            is_active=self.is_active(thread_id),
            queued_count=self.queue_size(thread_id),
            active_prompt=self._active_prompts.get(thread_id),
        )

    async def join(self, thread_id: int) -> None:
        q = self._queues.get(thread_id)
        if q:
            await q.join()

    async def cancel_all(self, timeout: float = 3.0) -> None:
        """Set shutdown flag, cancel all active tasks, drain all queues, and await consumer termination cleanly."""
        self._is_shutting_down = True

        async def _teardown() -> None:
            all_threads = (
                set(self._queues.keys())
                | set(self._active_tasks.keys())
                | set(self._active_turns.keys())
            )
            if all_threads:
                await asyncio.gather(
                    *(self.drain(thread_id) for thread_id in all_threads),
                    return_exceptions=True,
                )
            workers = [w for w in self._workers.values() if not w.done()]
            for w in workers:
                w.cancel()
            if workers:
                await asyncio.gather(*workers, return_exceptions=True)

        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(_teardown(), timeout=timeout)


# Backwards-compatibility aliases
TaskRegistry = TopicQueue
topic_queue = TopicQueue()
registry = topic_queue
