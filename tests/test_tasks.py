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


@pytest.mark.asyncio
async def test_task_registry_queued_count():
    registry = TaskRegistry(max_concurrent=1)
    assert registry.queued_count() == 0

    block_event_10 = asyncio.Event()
    block_event_20 = asyncio.Event()

    async def blocking_job_10():
        await block_event_10.wait()

    async def blocking_job_20():
        await block_event_20.wait()

    # Enqueue first item in thread 10
    await registry.enqueue(thread_id=10, item=QueueItem("p10_1", blocking_job_10))
    # Enqueue first item in thread 20
    await registry.enqueue(thread_id=20, item=QueueItem("p20_1", blocking_job_20))

    # Give workers a brief moment to dequeue active jobs and enter execution
    await asyncio.sleep(0.02)
    # The active jobs are currently being processed, so queues are currently empty
    assert registry.queued_count() == 0

    # Now enqueue waiting items behind the active jobs
    await registry.enqueue(thread_id=10, item=QueueItem("p10_2", lambda: asyncio.sleep(0.01)))
    await registry.enqueue(thread_id=10, item=QueueItem("p10_3", lambda: asyncio.sleep(0.01)))
    await registry.enqueue(thread_id=20, item=QueueItem("p20_2", lambda: asyncio.sleep(0.01)))

    # Thread 10 queue has 2 items; Thread 20 queue has 1 item -> total queued is 3
    assert registry.queued_count() == 3

    # Drain thread 10
    registry.drain(thread_id=10)
    # Only thread 20's 1 item remains in queue
    assert registry.queued_count() == 1

    # Unblock and drain thread 20
    block_event_10.set()
    block_event_20.set()
    registry.drain(thread_id=20)
    assert registry.queued_count() == 0


@pytest.mark.asyncio
async def test_task_registry_cancel_all_clears_queued_count():
    registry = TaskRegistry(max_concurrent=1)
    block_event = asyncio.Event()

    async def blocking():
        await block_event.wait()

    await registry.enqueue(thread_id=1, item=QueueItem("act", blocking))
    await asyncio.sleep(0.01)
    await registry.enqueue(thread_id=1, item=QueueItem("q1", lambda: None))
    await registry.enqueue(thread_id=2, item=QueueItem("q2", lambda: None))

    assert registry.queued_count() >= 1
    registry.cancel_all()
    assert registry.queued_count() == 0
    block_event.set()


