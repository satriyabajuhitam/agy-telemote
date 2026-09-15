import asyncio
import logging

logger = logging.getLogger("tele-gateway.tasks")

class TaskRegistry:
    def __init__(self):
        self._tasks = {}

    def register(self, thread_id: int, task: asyncio.Task) -> None:
        self._tasks[thread_id] = task

    def unregister(self, thread_id: int) -> None:
        self._tasks.pop(thread_id, None)

    def cancel(self, thread_id: int) -> bool:
        task = self._tasks.get(thread_id)
        if task and not task.done():
            task.cancel()
            return True
        return False

    def is_active(self, thread_id: int) -> bool:
        task = self._tasks.get(thread_id)
        if not task or task.done():
            return False
        if hasattr(task, "cancelling") and task.cancelling() > 0:
            return False
        return True

    def count(self) -> int:
        return sum(1 for t in self._tasks.values() if not t.done())

    def cancel_all(self) -> None:
        for t in self._tasks.values():
            if not t.done():
                t.cancel()

registry = TaskRegistry()
