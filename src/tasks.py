from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
import logging
from typing import Any, Callable, Optional, Protocol, runtime_checkable

from . import presentation
from .intake import IngestedPrompt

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

    async def notify_queued(
        self, thread_id: int, prompt: IngestedPrompt, position: int
    ) -> Optional[int]:
        if prompt.status_msg_id is not None:
            return prompt.status_msg_id

        bot = getattr(prompt, "bot", None)
        if not bot or not prompt.chat_id:
            return None

        txt = (
            f"📥 Queued at position #{position}. Waiting for previous task to complete..."
            if position > 0
            else ("⚙️ Connecting to agent..." if prompt.files else "🤔 Thinking...")
        )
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

        txt = (
            ("⚙️ Connecting to agent..." if prompt.files else "🤔 Thinking...")
            if new_position == 0
            else f"📥 Queued at position #{new_position}. Waiting for previous task to complete..."
        )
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
                await presentation.set_reaction(
                    bot, prompt.chat_id, prompt.user_message_id, None
                )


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


class TaskRegistry:
    def __init__(self, max_concurrent: int = MAX_CONCURRENT_AGENTS):
        self._semaphore = asyncio.Semaphore(max_concurrent)
        self._holding_semaphore: set[int] = set()
        self._lock = asyncio.Lock()
        self._queues = {}  # type: dict[int, asyncio.Queue]
        self._workers = {} # type: dict[int, asyncio.Task]
        self._active_task = {} # type: dict[int, asyncio.Task]

    def pause_concurrency(self, thread_id: int) -> None:
        """Safely release the concurrency semaphore slot when waiting for user response."""
        if thread_id in self._holding_semaphore:
            self._holding_semaphore.remove(thread_id)
            self._semaphore.release()
            logger.info("Thread %d: concurrency paused (semaphore released)", thread_id)

    async def resume_concurrency(self, thread_id: int) -> None:
        """Re-acquire the concurrency semaphore slot before continuing LLM execution."""
        async with self._lock:
            if thread_id in self._holding_semaphore:
                return

        # Acquire semaphore outside the lock to prevent head-of-line lock blocking
        await self._semaphore.acquire()

        async with self._lock:
            self._holding_semaphore.add(thread_id)
            logger.info("Thread %d: concurrency resumed (semaphore acquired)", thread_id)

    def _get_or_create_queue(self, thread_id: int) -> asyncio.Queue:
        if thread_id not in self._queues:
            self._queues[thread_id] = asyncio.Queue()
        return self._queues[thread_id]

    async def enqueue(self, thread_id: int, item: QueueItem) -> int:
        """Add a prompt to the topic's queue. Returns queue position (0-based)."""
        q = self._get_or_create_queue(thread_id)
        position = q.qsize()  # 0 = will be processed next
        await q.put(item)

        # Start worker if not already running
        if thread_id not in self._workers or self._workers[thread_id].done():
            self._workers[thread_id] = asyncio.create_task(
                self._worker(thread_id)
            )

        return position

    async def _worker(self, thread_id: int) -> None:
        """Consumes the queue for a given thread sequentially."""
        try:
            q = self._queues[thread_id]

            while not q.empty():
                item = await q.get() # type: QueueItem

                # Notify position to any items still waiting behind
                remaining = q.qsize()
                if remaining > 0:
                    logger.info("Thread %d: processing item, %d still queued", thread_id, remaining)

                async def _execute_wrapped():
                    await self.resume_concurrency(thread_id)
                    try:
                        await item.execute_fn()
                    finally:
                        self.pause_concurrency(thread_id)

                task = asyncio.create_task(_execute_wrapped())
                self._active_task[thread_id] = task
                try:
                    await task
                except asyncio.CancelledError:
                    logger.info("Thread %d: active task was cancelled.", thread_id)
                except Exception as e:
                    logger.error("Thread %d: task failed: %s", thread_id, e, exc_info=True)
                finally:
                    self._active_task.pop(thread_id, None)
                    q.task_done()
        finally:
            # Cleanup empty queue and worker reference
            self._queues.pop(thread_id, None)
            self._workers.pop(thread_id, None)

    def cancel(self, thread_id: int) -> bool:
        """Cancel the currently executing task for a thread."""
        task = self._active_task.get(thread_id)
        if task and not task.done():
            task.cancel()
            return True
        return False

    def drain(self, thread_id: int) -> int:
        """Cancel current task AND clear all pending items in the queue. Returns items drained."""
        self.cancel(thread_id)
        self.pause_concurrency(thread_id)
        q = self._queues.get(thread_id)
        if not q:
            return 0
        drained = 0
        while not q.empty():
            try:
                q.get_nowait()
                q.task_done()
                drained += 1
            except asyncio.QueueEmpty:
                break
        return drained

    def is_active(self, thread_id: int) -> bool:
        task = self._active_task.get(thread_id)
        if task and not task.done():
            return True
        return False

    def queue_size(self, thread_id: int) -> int:
        q = self._queues.get(thread_id)
        return q.qsize() if q else 0

    def count(self) -> int:
        return sum(1 for t in self._active_task.values() if not t.done())

    def queued_count(self) -> int:
        """Returns the total number of items currently waiting in all queues."""
        return sum(q.qsize() for q in self._queues.values())

    def cancel_all(self) -> None:
        all_threads = set(self._queues.keys()) | set(self._active_task.keys())
        for thread_id in all_threads:
            self.drain(thread_id)
        # Also cancel worker tasks
        for w in list(self._workers.values()):
            if not w.done():
                w.cancel()


registry = TaskRegistry()
