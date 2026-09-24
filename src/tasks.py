import asyncio
import logging
from typing import Optional, Callable, Any

logger = logging.getLogger("agy-telemote.tasks")

# Maximum concurrent agent executions across all topics
MAX_CONCURRENT_AGENTS = 2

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
