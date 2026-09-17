import asyncio
import pytest
from src.tasks import TaskRegistry, QueueItem

@pytest.mark.asyncio
async def test_task_registry_sequential_execution():
    registry = TaskRegistry(max_concurrent=1)
    results = []

    async def job(val):
        await asyncio.sleep(0.05)
        results.append(val)

    item1 = QueueItem("prompt 1", lambda: job(1))
    item2 = QueueItem("prompt 2", lambda: job(2))

    pos1 = await registry.enqueue(thread_id=1, item=item1)
    pos2 = await registry.enqueue(thread_id=1, item=item2)

    assert pos1 == 0
    assert pos2 == 1

    # Wait for queue execution to complete
    await asyncio.sleep(0.2)
    assert results == [1, 2]

@pytest.mark.asyncio
async def test_task_registry_drain():
    registry = TaskRegistry(max_concurrent=1)
    results = []

    async def slow_job(val):
        await asyncio.sleep(0.2)
        results.append(val)

    item1 = QueueItem("p1", lambda: slow_job(1))
    item2 = QueueItem("p2", lambda: slow_job(2))
    item3 = QueueItem("p3", lambda: slow_job(3))

    await registry.enqueue(thread_id=2, item=item1)
    await registry.enqueue(thread_id=2, item=item2)
    await registry.enqueue(thread_id=2, item=item3)

    # Immediately drain thread 2
    drained = registry.drain(thread_id=2)
    assert drained >= 1

    await asyncio.sleep(0.3)
    # At most job 1 might have been cancelled, jobs 2 and 3 were never executed
    assert len(results) <= 1
