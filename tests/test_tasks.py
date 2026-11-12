import asyncio
import collections
import os
from pathlib import Path
from typing import Optional
from unittest.mock import AsyncMock, MagicMock
import pytest

from src.intake import IngestedPrompt
from src.tasks import (
    QueueItem,
    QueueNotifier,
    TaskRegistry,
    TelegramQueueNotifier,
    TopicQueue,
    TopicQueueStatus,
    QueuedTurn,
    _TopicKeyDict,
    _TopicQueueBuffer,
)
from src.turn_runner import InMemoryProgressSink, TurnResult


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
    drained = await registry.drain(thread_id=2)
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
    await registry.drain(thread_id=10)
    # Only thread 20's 1 item remains in queue
    assert registry.queued_count() == 1

    # Unblock and drain thread 20
    block_event_10.set()
    block_event_20.set()
    await registry.drain(thread_id=20)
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
    await registry.cancel_all()
    assert registry.queued_count() == 0
    block_event.set()


class TestQueueNotifier:
    """Test fixture implementing QueueNotifier protocol."""

    __test__ = False

    def __init__(self) -> None:
        self.queued_events: list[tuple[int, IngestedPrompt, int, asyncio.Event]] = []
        self.changed_events: list[
            tuple[int, IngestedPrompt, int, Optional[int], asyncio.Event]
        ] = []
        self.drained_events: list[tuple[int, IngestedPrompt, Optional[int], asyncio.Event]] = []

    async def notify_queued(
        self, thread_id: int, prompt: IngestedPrompt, position: int
    ) -> Optional[int]:
        ev = asyncio.Event()
        self.queued_events.append((thread_id, prompt, position, ev))
        ev.set()
        return prompt.status_msg_id if prompt.status_msg_id is not None else (1000 + position)

    async def notify_position_changed(
        self,
        thread_id: int,
        prompt: IngestedPrompt,
        new_position: int,
        status_msg_id: Optional[int],
    ) -> None:
        ev = asyncio.Event()
        self.changed_events.append((thread_id, prompt, new_position, status_msg_id, ev))
        ev.set()

    async def notify_drained(
        self, thread_id: int, prompt: IngestedPrompt, status_msg_id: Optional[int]
    ) -> None:
        ev = asyncio.Event()
        self.drained_events.append((thread_id, prompt, status_msg_id, ev))
        ev.set()


def test_queue_notifier_protocols_and_models():
    assert isinstance(TestQueueNotifier(), QueueNotifier)
    notifier = TelegramQueueNotifier()
    assert isinstance(notifier, QueueNotifier)

    status = TopicQueueStatus(
        thread_id=42,
        is_active=True,
        queued_count=3,
        active_prompt="test prompt",
    )
    assert status.thread_id == 42
    assert status.is_active is True
    assert status.queued_count == 3
    assert status.active_prompt == "test prompt"
    with pytest.raises(AttributeError):
        status.is_active = False  # frozen dataclass

    dummy_prompt = IngestedPrompt(
        chat_id=100,
        thread_id=42,
        user_message_id=999,
        prompt="hello",
        files=(),
    )
    turn = QueuedTurn(prompt=dummy_prompt, enqueued_at=123.45, status_msg_id=777)
    assert turn.prompt == dummy_prompt
    assert turn.enqueued_at == 123.45
    assert turn.status_msg_id == 777


@pytest.mark.asyncio
async def test_telegram_queue_notifier_notify_queued():
    notifier = TelegramQueueNotifier()
    mock_bot = AsyncMock()
    mock_sent_msg = MagicMock()
    mock_sent_msg.message_id = 1234
    mock_bot.send_message.return_value = mock_sent_msg

    # Position 0 without files -> "🤔 Thinking..."
    prompt0 = IngestedPrompt(
        chat_id=100,
        thread_id=42,
        user_message_id=999,
        prompt="hello",
        files=(),
        bot=mock_bot,
    )
    msg_id = await notifier.notify_queued(thread_id=42, prompt=prompt0, position=0)
    assert msg_id == 1234
    assert "Thinking..." in mock_bot.send_message.call_args.kwargs["text"]

    # Position 0 with files -> "⚙️ Connecting to agent..."
    prompt0_files = IngestedPrompt(
        chat_id=100,
        thread_id=42,
        user_message_id=999,
        prompt="hello",
        files=(Path("/tmp/foo.txt"),),
        bot=mock_bot,
    )
    mock_bot.send_message.reset_mock()
    msg_id = await notifier.notify_queued(thread_id=42, prompt=prompt0_files, position=0)
    assert msg_id == 1234
    assert "Connecting to agent..." in mock_bot.send_message.call_args.kwargs["text"]

    # Position > 0 -> "📥 Queued at position #2..."
    mock_bot.send_message.reset_mock()
    msg_id = await notifier.notify_queued(thread_id=42, prompt=prompt0, position=2)
    assert msg_id == 1234
    assert "Queued at position #2" in mock_bot.send_message.call_args.kwargs["text"]

    # Pre-existing status_msg_id should not re-send
    prompt_existing = IngestedPrompt(
        chat_id=100,
        thread_id=42,
        user_message_id=999,
        prompt="hello",
        files=(),
        status_msg_id=555,
        bot=mock_bot,
    )
    mock_bot.send_message.reset_mock()
    msg_id = await notifier.notify_queued(thread_id=42, prompt=prompt_existing, position=1)
    assert msg_id == 555
    mock_bot.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_telegram_queue_notifier_notify_position_changed():
    notifier = TelegramQueueNotifier()
    mock_bot = AsyncMock()
    mock_bot.edit_message_text = AsyncMock()

    prompt = IngestedPrompt(
        chat_id=100,
        thread_id=42,
        user_message_id=999,
        prompt="hello",
        files=(),
        bot=mock_bot,
    )

    # Position changed to 0 -> "Thinking..."
    await notifier.notify_position_changed(
        thread_id=42, prompt=prompt, new_position=0, status_msg_id=1234
    )
    mock_bot.edit_message_text.assert_called_once()
    assert "Thinking..." in mock_bot.edit_message_text.call_args.kwargs["text"]

    # Position changed to 1 -> "Queued at position #1"
    mock_bot.edit_message_text.reset_mock()
    await notifier.notify_position_changed(
        thread_id=42, prompt=prompt, new_position=1, status_msg_id=1234
    )
    mock_bot.edit_message_text.assert_called_once()
    assert "Queued at position #1" in mock_bot.edit_message_text.call_args.kwargs["text"]


@pytest.mark.asyncio
async def test_telegram_queue_notifier_notify_drained_and_exception_suppression():
    notifier = TelegramQueueNotifier()
    mock_bot = AsyncMock()
    mock_bot.delete_message = AsyncMock(side_effect=Exception("Network error deleting bubble"))
    mock_bot.set_message_reaction = AsyncMock(
        side_effect=Exception("Network error clearing reaction")
    )

    prompt = IngestedPrompt(
        chat_id=100,
        thread_id=42,
        user_message_id=999,
        prompt="hello",
        files=(),
        bot=mock_bot,
    )

    # notify_drained should cleanly suppress exceptions
    await notifier.notify_drained(thread_id=42, prompt=prompt, status_msg_id=1234)
    mock_bot.delete_message.assert_called_once_with(chat_id=100, message_id=1234)


class DummyTurnRunner:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def run_turn(self, prompt, session, sink, cwd, model):
        self.calls.append(prompt)
        return TurnResult(
            conversation_id="conv-1",
            final_text=f"Response for {prompt}",
            artifacts=[],
            last_synced_step_index=1,
            is_error=False,
        )


def test_topic_queue_interface_invariants():
    assert not hasattr(TopicQueue, "pause_concurrency")
    assert not hasattr(TopicQueue, "resume_concurrency")
    tq = TopicQueue(max_concurrent=2)
    assert not hasattr(tq, "pause_concurrency")
    assert not hasattr(tq, "resume_concurrency")
    assert hasattr(tq, "dispatch")
    assert hasattr(tq, "join")


@pytest.mark.asyncio
async def test_topic_queue_fifo_deterministic_execution():
    notifier = TestQueueNotifier()
    execution_order: list[str] = []

    turn1_started = asyncio.Event()
    turn1_release = asyncio.Event()
    turn2_started = asyncio.Event()
    turn2_release = asyncio.Event()

    class BarrierRunner:
        async def run_turn(self, prompt, session, sink, cwd, model):
            execution_order.append(f"start:{prompt}")
            if prompt == "prompt-1":
                turn1_started.set()
                await turn1_release.wait()
            elif prompt == "prompt-2":
                turn2_started.set()
                await turn2_release.wait()
            execution_order.append(f"finish:{prompt}")
            return TurnResult("c1", "ok", [], 1, False)

    queue = TopicQueue(
        max_concurrent=2,
        turn_runner=BarrierRunner(),
        notifier=notifier,
        sink_factory=lambda p, s, sm: InMemoryProgressSink(),
    )

    p1 = IngestedPrompt(chat_id=1, thread_id=10, user_message_id=1, prompt="prompt-1", files=())
    p2 = IngestedPrompt(chat_id=1, thread_id=10, user_message_id=2, prompt="prompt-2", files=())

    pos1 = await queue.dispatch(p1)
    assert pos1 == 0

    await turn1_started.wait()
    assert queue.is_active(10) is True

    # Dispatch second prompt while first is active -> queue position should be 1
    pos2 = await queue.dispatch(p2)
    assert pos2 == 1
    assert any(pos == 1 for _, _, pos, _ in notifier.queued_events)

    # Release turn 1
    turn1_release.set()

    # Wait for turn 2 to start
    await turn2_started.wait()

    # Turn 2 position changed to 0 notification should have fired
    assert any(pos == 0 for _, _, pos, _, _ in notifier.changed_events)

    turn2_release.set()
    await queue.join(10)

    assert execution_order == [
        "start:prompt-1",
        "finish:prompt-1",
        "start:prompt-2",
        "finish:prompt-2",
    ]


@pytest.mark.asyncio
async def test_topic_queue_concurrency_saturation_and_permit_release():
    notifier = TestQueueNotifier()

    turn_a_started = asyncio.Event()
    turn_a_release = asyncio.Event()
    turn_b_started = asyncio.Event()
    turn_b_release = asyncio.Event()
    turn_c_started = asyncio.Event()
    turn_c_release = asyncio.Event()

    class MultiTopicRunner:
        async def run_turn(self, prompt, session, sink, cwd, model):
            if prompt == "topic-a":
                turn_a_started.set()
                await turn_a_release.wait()
            elif prompt == "topic-b":
                turn_b_started.set()
                await turn_b_release.wait()
            elif prompt == "topic-c":
                turn_c_started.set()
                await turn_c_release.wait()
            return TurnResult("c1", "done", [], 1, False)

    # Max concurrent = 2 across all topics
    queue = TopicQueue(
        max_concurrent=2,
        turn_runner=MultiTopicRunner(),
        notifier=notifier,
        sink_factory=lambda p, s, sm: InMemoryProgressSink(),
    )

    p_a = IngestedPrompt(chat_id=1, thread_id=100, user_message_id=1, prompt="topic-a", files=())
    p_b = IngestedPrompt(chat_id=1, thread_id=200, user_message_id=2, prompt="topic-b", files=())
    p_c = IngestedPrompt(chat_id=1, thread_id=300, user_message_id=3, prompt="topic-c", files=())

    await queue.dispatch(p_a)
    await queue.dispatch(p_b)

    await turn_a_started.wait()
    await turn_b_started.wait()

    assert queue.count() == 2

    # Dispatch topic C while topics A and B saturate max_concurrent=2
    await queue.dispatch(p_c)

    # Yield control to event loop so consumer dequeues prompt into _active_tasks
    await asyncio.sleep(0)

    # Prompt C is registered in active tasks (not in limbo) but blocked on semaphore permit
    assert queue.is_active(300) is True
    assert turn_c_started.is_set() is False

    # Release topic A
    turn_a_release.set()
    await queue.join(100)

    # Now topic C acquires the released permit and starts immediately
    await turn_c_started.wait()
    assert turn_c_started.is_set() is True

    turn_b_release.set()
    turn_c_release.set()

    await queue.join(200)
    await queue.join(300)
    assert queue.count() == 0


@pytest.mark.asyncio
async def test_topic_queue_cancellation_releases_concurrency_permit():
    turn1_started = asyncio.Event()
    turn2_started = asyncio.Event()
    turn2_release = asyncio.Event()

    class CancelRunner:
        async def run_turn(self, prompt, session, sink, cwd, model):
            if prompt == "cancel-me":
                turn1_started.set()
                await asyncio.Event().wait()  # Block until cancelled
            elif prompt == "next-task":
                turn2_started.set()
                await turn2_release.wait()
            return TurnResult("c1", "ok", [], 1, False)

    # Max concurrent = 1
    queue = TopicQueue(
        max_concurrent=1,
        turn_runner=CancelRunner(),
        sink_factory=lambda p, s, sm: InMemoryProgressSink(),
    )

    p1 = IngestedPrompt(chat_id=1, thread_id=1, user_message_id=1, prompt="cancel-me", files=())
    p2 = IngestedPrompt(chat_id=1, thread_id=2, user_message_id=2, prompt="next-task", files=())

    await queue.dispatch(p1)
    await queue.dispatch(p2)

    await turn1_started.wait()
    assert turn2_started.is_set() is False

    # Cancel turn 1 -> its RAII semaphore release must allow turn 2 to start immediately
    cancelled = queue.cancel(thread_id=1)
    assert cancelled is True

    await turn2_started.wait()
    assert turn2_started.is_set() is True

    turn2_release.set()
    await queue.join(2)


@pytest.mark.asyncio
async def test_topic_queue_exception_releases_permit_and_continues():
    turn2_started = asyncio.Event()
    turn2_release = asyncio.Event()

    class ExceptionRunner:
        async def run_turn(self, prompt, session, sink, cwd, model):
            if prompt == "throw-error":
                raise RuntimeError("Subprocess failure simulation")
            elif prompt == "succeed":
                turn2_started.set()
                await turn2_release.wait()
            return TurnResult("c1", "ok", [], 1, False)

    queue = TopicQueue(
        max_concurrent=1,
        turn_runner=ExceptionRunner(),
        sink_factory=lambda p, s, sm: InMemoryProgressSink(),
    )

    p1 = IngestedPrompt(chat_id=1, thread_id=10, user_message_id=1, prompt="throw-error", files=())
    p2 = IngestedPrompt(chat_id=1, thread_id=10, user_message_id=2, prompt="succeed", files=())

    await queue.dispatch(p1)
    await queue.dispatch(p2)

    # Prompt 2 should proceed despite prompt 1's exception
    await turn2_started.wait()
    assert turn2_started.is_set() is True

    turn2_release.set()
    await queue.join(10)


@pytest.mark.asyncio
async def test_topic_queue_async_drain_and_bubble_cleanup():
    notifier = TestQueueNotifier()
    active_started = asyncio.Event()

    class BarrierRunner:
        async def run_turn(self, prompt, session, sink, cwd, model):
            active_started.set()
            await asyncio.Event().wait()  # Block until cancelled
            return TurnResult("c1", "ok", [], 1, False)

    queue = TopicQueue(
        max_concurrent=1,
        turn_runner=BarrierRunner(),
        notifier=notifier,
        sink_factory=lambda p, s, sm: InMemoryProgressSink(),
    )

    p_active = IngestedPrompt(chat_id=1, thread_id=50, user_message_id=1, prompt="active", files=())
    p_q1 = IngestedPrompt(
        chat_id=1, thread_id=50, user_message_id=2, prompt="q1", files=(), status_msg_id=2001
    )
    p_q2 = IngestedPrompt(
        chat_id=1, thread_id=50, user_message_id=3, prompt="q2", files=(), status_msg_id=2002
    )

    await queue.dispatch(p_active)
    await active_started.wait()
    assert queue.is_active(50) is True

    await queue.dispatch(p_q1)
    await queue.dispatch(p_q2)
    assert queue.queue_size(50) == 2

    # Drain topic 50
    drained = await queue.drain(50)
    assert drained == 2
    assert queue.queue_size(50) == 0
    assert queue.is_active(50) is False

    # Verify notifier.notify_drained was called for both queued items with their status_msg_id
    drained_status_ids = [msg_id for _, _, msg_id, _ in notifier.drained_events]
    assert 2001 in drained_status_ids
    assert 2002 in drained_status_ids


@pytest.mark.asyncio
async def test_topic_queue_drain_defensive_notification_exception_suppression():
    active_started = asyncio.Event()

    class FaultyNotifier(TestQueueNotifier):
        async def notify_drained(self, thread_id, prompt, status_msg_id):
            raise RuntimeError("Telegram API network failure")

    class BarrierRunner:
        async def run_turn(self, prompt, session, sink, cwd, model):
            active_started.set()
            await asyncio.Event().wait()
            return TurnResult("c1", "ok", [], 1, False)

    queue = TopicQueue(
        max_concurrent=1,
        turn_runner=BarrierRunner(),
        notifier=FaultyNotifier(),
        sink_factory=lambda p, s, sm: InMemoryProgressSink(),
    )

    p_active = IngestedPrompt(chat_id=1, thread_id=60, user_message_id=1, prompt="active", files=())
    p_q1 = IngestedPrompt(chat_id=1, thread_id=60, user_message_id=2, prompt="q1", files=())
    p_q2 = IngestedPrompt(chat_id=1, thread_id=60, user_message_id=3, prompt="q2", files=())

    await queue.dispatch(p_active)
    await active_started.wait()
    await queue.dispatch(p_q1)
    await queue.dispatch(p_q2)

    # drain must not raise despite FaultyNotifier exception
    drained = await queue.drain(60)
    assert drained == 2
    assert queue.queue_size(60) == 0


@pytest.mark.asyncio
async def test_topic_queue_cancel_method():
    active_started = asyncio.Event()

    class BarrierRunner:
        async def run_turn(self, prompt, session, sink, cwd, model):
            active_started.set()
            await asyncio.Event().wait()
            return TurnResult("c1", "ok", [], 1, False)

    queue = TopicQueue(
        max_concurrent=1,
        turn_runner=BarrierRunner(),
        sink_factory=lambda p, s, sm: InMemoryProgressSink(),
    )

    # When no task active, cancel returns False
    assert queue.cancel(999) is False

    p = IngestedPrompt(chat_id=1, thread_id=70, user_message_id=1, prompt="active", files=())
    await queue.dispatch(p)
    await active_started.wait()

    # When task active, cancel returns True
    assert queue.cancel(70) is True


@pytest.mark.asyncio
async def test_topic_queue_cancel_all_and_shutdown_rejection():
    started_70 = asyncio.Event()
    started_80 = asyncio.Event()

    class BarrierRunner:
        async def run_turn(self, prompt, session, sink, cwd, model):
            if prompt == "p70":
                started_70.set()
            elif prompt == "p80":
                started_80.set()
            await asyncio.Event().wait()
            return TurnResult("c1", "ok", [], 1, False)

    queue = TopicQueue(
        max_concurrent=2,
        turn_runner=BarrierRunner(),
        sink_factory=lambda p, s, sm: InMemoryProgressSink(),
    )

    p70 = IngestedPrompt(chat_id=1, thread_id=70, user_message_id=1, prompt="p70", files=())
    p80 = IngestedPrompt(chat_id=1, thread_id=80, user_message_id=2, prompt="p80", files=())
    p70_q = IngestedPrompt(chat_id=1, thread_id=70, user_message_id=3, prompt="p70_q", files=())

    await queue.dispatch(p70)
    await queue.dispatch(p80)
    await started_70.wait()
    await started_80.wait()
    await queue.dispatch(p70_q)

    # cancel_all terminates workers, sets shutdown flag, drains all queues
    await queue.cancel_all(timeout=1.0)
    assert queue._is_shutting_down is True
    assert queue.queued_count() == 0
    assert queue.count() == 0

    # New dispatch must be rejected with RuntimeError
    p_new = IngestedPrompt(chat_id=1, thread_id=90, user_message_id=4, prompt="p90", files=())
    with pytest.raises(RuntimeError, match="TopicQueue is shutting down"):
        await queue.dispatch(p_new)


@pytest.mark.asyncio
async def test_topic_queue_immediate_head_of_queue_notification():
    notifier = TestQueueNotifier()
    runner = DummyTurnRunner()
    received_status_ids = []

    queue = TopicQueue(
        max_concurrent=1,
        turn_runner=runner,
        notifier=notifier,
        sink_factory=lambda p, s, sm: received_status_ids.append(sm) or InMemoryProgressSink(),
    )

    prompt = IngestedPrompt(
        chat_id=1, thread_id=101, user_message_id=1, prompt="immediate", files=()
    )
    pos = await queue.dispatch(prompt)

    assert pos == 0
    # notify_queued must be invoked with position 0
    assert len(notifier.queued_events) == 1
    t_id, p, position, _ = notifier.queued_events[0]
    assert t_id == 101
    assert p == prompt
    assert position == 0

    await queue.join(101)
    # The assigned status_msg_id (1000 + 0 = 1000) should have been passed to the sink
    assert received_status_ids == [1000]


@pytest.mark.asyncio
async def test_topic_queue_consumer_teardown_race_condition():
    """Simulate active consumer completing and tearing down while a second dispatch is suspended in notify_queued.

    Verifies:
    1. _queues[thread_id] is not prematurely discarded/orphaned.
    2. No KeyError is raised in _consumer.
    3. The second prompt executes to completion with a re-instantiated consumer.
    """
    execution_order: list[str] = []
    turn1_started = asyncio.Event()
    turn1_allow_finish = asyncio.Event()
    turn2_notify_started = asyncio.Event()
    turn2_notify_allow_resume = asyncio.Event()

    class RacingNotifier(TestQueueNotifier):
        async def notify_queued(
            self, thread_id: int, prompt: IngestedPrompt, position: int
        ) -> Optional[int]:
            if prompt.prompt == "prompt-2":
                turn2_notify_started.set()
                await turn2_notify_allow_resume.wait()
            return await super().notify_queued(thread_id, prompt, position)

    class RacingRunner:
        async def run_turn(self, prompt, session, sink, cwd, model):
            execution_order.append(f"start:{prompt}")
            if prompt == "prompt-1":
                turn1_started.set()
                await turn1_allow_finish.wait()
            execution_order.append(f"finish:{prompt}")
            return TurnResult("c1", "ok", [], 1, False)

    notifier = RacingNotifier()
    runner = RacingRunner()
    queue = TopicQueue(
        max_concurrent=1,
        turn_runner=runner,
        notifier=notifier,
        sink_factory=lambda p, s, sm: InMemoryProgressSink(),
    )

    p1 = IngestedPrompt(chat_id=1, thread_id=202, user_message_id=1, prompt="prompt-1", files=())
    p2 = IngestedPrompt(chat_id=1, thread_id=202, user_message_id=2, prompt="prompt-2", files=())

    # 1. Dispatch prompt-1
    await queue.dispatch(p1)
    await turn1_started.wait()

    # 2. Begin dispatch of prompt-2 in background; it will suspend at notify_queued
    dispatch_task = asyncio.create_task(queue.dispatch(p2))
    await turn2_notify_started.wait()

    # 3. Allow prompt-1 to finish and let consumer worker complete and teardown
    turn1_allow_finish.set()
    # Wait for turn 1's worker to complete
    worker1 = queue._workers.get(202)
    if worker1:
        await worker1

    # 4. Now allow prompt-2's notify_queued to resume and complete dispatch
    turn2_notify_allow_resume.set()
    pos2 = await dispatch_task
    assert pos2 == 1

    # 5. Join queue and verify both executed cleanly without KeyError or dropped turn
    await queue.join(202)
    assert execution_order == [
        "start:prompt-1",
        "finish:prompt-1",
        "start:prompt-2",
        "finish:prompt-2",
    ]


@pytest.mark.asyncio
async def test_topic_queue_rapid_sequential_dispatches():
    """Verify rapid sequential dispatches execute in strict FIFO order with correct positions."""
    execution_order: list[str] = []
    notifier = TestQueueNotifier()

    class QuickRunner:
        async def run_turn(self, prompt, session, sink, cwd, model):
            execution_order.append(prompt)
            return TurnResult("c1", "ok", [], 1, False)

    queue = TopicQueue(
        max_concurrent=1,
        turn_runner=QuickRunner(),
        notifier=notifier,
        sink_factory=lambda p, s, sm: InMemoryProgressSink(),
    )

    prompts = [
        IngestedPrompt(chat_id=1, thread_id=303, user_message_id=i, prompt=f"rapid-{i}", files=())
        for i in range(5)
    ]

    positions = []
    for p in prompts:
        pos = await queue.dispatch(p)
        positions.append(pos)

    # First was position 0; rest were queued
    assert positions[0] == 0

    await queue.join(303)
    assert execution_order == [f"rapid-{i}" for i in range(5)]


@pytest.mark.asyncio
async def test_topic_queue_dispatch_shutdown_during_notification():
    """Verify that if cancel_all() occurs while dispatch is awaiting notify_queued,

    dispatch raises RuntimeError upon resume and cleans up in-flight dispatch tracking.
    """
    turn_notify_started = asyncio.Event()
    turn_notify_allow_resume = asyncio.Event()

    class PausingNotifier(TestQueueNotifier):
        async def notify_queued(
            self, thread_id: int, prompt: IngestedPrompt, position: int
        ) -> Optional[int]:
            turn_notify_started.set()
            await turn_notify_allow_resume.wait()
            return await super().notify_queued(thread_id, prompt, position)

    notifier = PausingNotifier()
    runner = DummyTurnRunner()
    queue = TopicQueue(
        max_concurrent=1,
        turn_runner=runner,
        notifier=notifier,
        sink_factory=lambda p, s, sm: InMemoryProgressSink(),
    )

    prompt = IngestedPrompt(
        chat_id=1, thread_id=404, user_message_id=1, prompt="interrupted", files=()
    )
    dispatch_task = asyncio.create_task(queue.dispatch(prompt))
    await turn_notify_started.wait()

    # Cancel all / shut down while dispatch is in flight
    cancel_task = asyncio.create_task(queue.cancel_all(timeout=1.0))
    while not queue._is_shutting_down:
        await asyncio.sleep(0)

    # Allow notify_queued to resume
    turn_notify_allow_resume.set()

    with pytest.raises(RuntimeError, match="TopicQueue is shutting down"):
        await dispatch_task

    await cancel_task
    assert queue.queued_count() == 0
    assert queue.is_active(404) is False
    assert queue._dispatching.get(404, 0) == 0

    # Verify notifier received notify_drained to clean up the status bubble
    assert len(notifier.drained_events) == 1
    t_id, drained_p, drained_msg_id, _ = notifier.drained_events[0]
    assert t_id == 404
    assert drained_p == prompt
    assert drained_msg_id == 1000


@pytest.mark.asyncio
async def test_topic_queue_preexisting_status_msg_id_preserved():
    """Verify that pre-existing status_msg_id on IngestedPrompt is preserved."""
    notifier = TestQueueNotifier()
    runner = DummyTurnRunner()
    received_status_ids = []

    queue = TopicQueue(
        max_concurrent=1,
        turn_runner=runner,
        notifier=notifier,
        sink_factory=lambda p, s, sm: received_status_ids.append(sm) or InMemoryProgressSink(),
    )

    prompt = IngestedPrompt(
        chat_id=1,
        thread_id=505,
        user_message_id=1,
        prompt="pre-existing",
        files=(),
        status_msg_id=9876,
    )
    pos = await queue.dispatch(prompt)
    assert pos == 0

    await queue.join(505)
    assert received_status_ids == [9876]


class ContentionBarrierSemaphore(asyncio.Semaphore):
    """Semaphore that signals an asyncio.Event barrier upon saturated contention."""

    def __init__(self, value: int):
        super().__init__(value)
        self.contention_reached = asyncio.Event()

    async def acquire(self) -> bool:
        if self.locked():
            self.contention_reached.set()
        return await super().acquire()


@pytest.mark.asyncio
async def test_topic_queue_concurrency_contention_drain_and_status_cleanup():
    notifier = TestQueueNotifier()
    sem = ContentionBarrierSemaphore(2)

    turn_a_started = asyncio.Event()
    turn_a_release = asyncio.Event()
    turn_b_started = asyncio.Event()
    turn_b_release = asyncio.Event()

    class ContentionRunner:
        async def run_turn(self, prompt, session, sink, cwd, model):
            if prompt == "task-a":
                turn_a_started.set()
                await turn_a_release.wait()
            elif prompt == "task-b":
                turn_b_started.set()
                await turn_b_release.wait()
            elif prompt == "task-c":
                raise AssertionError("Task C should have been drained before execution!")
            return TurnResult("c1", "done", [], 1, False)

    queue = TopicQueue(
        max_concurrent=2,
        turn_runner=ContentionRunner(),
        notifier=notifier,
        sink_factory=lambda p, s, sm: InMemoryProgressSink(),
        concurrency_semaphore=sem,
    )

    p_a = IngestedPrompt(chat_id=1, thread_id=100, user_message_id=1, prompt="task-a", files=())
    p_b = IngestedPrompt(chat_id=1, thread_id=200, user_message_id=2, prompt="task-b", files=())
    p_c = IngestedPrompt(
        chat_id=1, thread_id=300, user_message_id=3, prompt="task-c", files=(), status_msg_id=3001
    )

    await queue.dispatch(p_a)
    await queue.dispatch(p_b)
    await turn_a_started.wait()
    await turn_b_started.wait()
    assert queue.count() == 2

    # Dispatch 3rd turn in Topic C under saturated concurrency
    pos_c = await queue.dispatch(p_c)
    assert pos_c == 1
    assert any(pos == 1 and t_id == 300 for t_id, _, pos, _ in notifier.queued_events)

    # Wait deterministically until consumer dequeues prompt into active task and blocks on semaphore
    await sem.contention_reached.wait()

    assert queue.is_active(300) is True
    assert 300 in queue._active_turns
    assert queue._active_turns[300].is_executing is False

    # Drain topic 300 while turn is blocked on concurrency contention
    drained = await queue.drain(300)
    assert drained == 1

    # Verify notifier received notify_drained with prompt and status_msg_id
    assert len(notifier.drained_events) == 1
    t_id, drained_prompt, drained_status_id, _ = notifier.drained_events[0]
    assert t_id == 300
    assert drained_prompt == p_c
    assert drained_status_id == 3001

    # Topic 300 state is fully cleaned up
    assert queue.is_active(300) is False
    assert 300 not in queue._active_turns
    assert 300 not in queue._active_tasks
    assert queue.queue_size(300) == 0

    turn_a_release.set()
    turn_b_release.set()
    await queue.join(100)
    await queue.join(200)
    assert queue.count() == 0


@pytest.mark.asyncio
async def test_topic_queue_concurrency_contention_cancel_cleans_status_bubble():
    notifier = TestQueueNotifier()
    sem = ContentionBarrierSemaphore(2)

    turn_a_started = asyncio.Event()
    turn_a_release = asyncio.Event()
    turn_b_started = asyncio.Event()
    turn_b_release = asyncio.Event()

    class ContentionRunner:
        async def run_turn(self, prompt, session, sink, cwd, model):
            if prompt == "task-a":
                turn_a_started.set()
                await turn_a_release.wait()
            elif prompt == "task-b":
                turn_b_started.set()
                await turn_b_release.wait()
            return TurnResult("c1", "done", [], 1, False)

    queue = TopicQueue(
        max_concurrent=2,
        turn_runner=ContentionRunner(),
        notifier=notifier,
        sink_factory=lambda p, s, sm: InMemoryProgressSink(),
        concurrency_semaphore=sem,
    )

    p_a = IngestedPrompt(chat_id=1, thread_id=100, user_message_id=1, prompt="task-a", files=())
    p_b = IngestedPrompt(chat_id=1, thread_id=200, user_message_id=2, prompt="task-b", files=())
    p_c = IngestedPrompt(
        chat_id=1, thread_id=300, user_message_id=3, prompt="task-c", files=(), status_msg_id=4001
    )

    await queue.dispatch(p_a)
    await queue.dispatch(p_b)
    await turn_a_started.wait()
    await turn_b_started.wait()

    await queue.dispatch(p_c)
    await sem.contention_reached.wait()

    assert queue.is_active(300) is True
    assert 300 in queue._active_turns
    assert queue._active_turns[300].is_executing is False

    # Cancel topic 300 active task directly
    assert queue.cancel(300) is True

    # Await active task completion
    worker_c = queue._workers.get(300)
    if worker_c:
        await worker_c

    # Verify notifier received notify_drained
    assert len(notifier.drained_events) == 1
    t_id, drained_prompt, drained_status_id, _ = notifier.drained_events[0]
    assert t_id == 300
    assert drained_prompt == p_c
    assert drained_status_id == 4001

    assert queue.is_active(300) is False
    assert 300 not in queue._active_turns

    turn_a_release.set()
    turn_b_release.set()
    await queue.join(100)
    await queue.join(200)


@pytest.mark.asyncio
async def test_topic_queue_drain_contention_and_queued_items_combined():
    notifier = TestQueueNotifier()
    sem = ContentionBarrierSemaphore(2)

    turn_a_started = asyncio.Event()
    turn_a_release = asyncio.Event()
    turn_b_started = asyncio.Event()
    turn_b_release = asyncio.Event()

    class ContentionRunner:
        async def run_turn(self, prompt, session, sink, cwd, model):
            if prompt == "task-a":
                turn_a_started.set()
                await turn_a_release.wait()
            elif prompt == "task-b":
                turn_b_started.set()
                await turn_b_release.wait()
            return TurnResult("c1", "done", [], 1, False)

    queue = TopicQueue(
        max_concurrent=2,
        turn_runner=ContentionRunner(),
        notifier=notifier,
        sink_factory=lambda p, s, sm: InMemoryProgressSink(),
        concurrency_semaphore=sem,
    )

    p_a = IngestedPrompt(chat_id=1, thread_id=100, user_message_id=1, prompt="task-a", files=())
    p_b = IngestedPrompt(chat_id=1, thread_id=200, user_message_id=2, prompt="task-b", files=())
    p_c1 = IngestedPrompt(
        chat_id=1, thread_id=300, user_message_id=3, prompt="task-c1", files=(), status_msg_id=5001
    )
    p_c2 = IngestedPrompt(
        chat_id=1, thread_id=300, user_message_id=4, prompt="task-c2", files=(), status_msg_id=5002
    )

    await queue.dispatch(p_a)
    await queue.dispatch(p_b)
    await turn_a_started.wait()
    await turn_b_started.wait()

    await queue.dispatch(p_c1)
    await sem.contention_reached.wait()  # C1 dequeued and waiting on semaphore

    pos_c2 = await queue.dispatch(p_c2)  # C2 queued behind contended C1
    assert pos_c2 == 2  # Correctly accounts for unexecuted C1 at pos 1 + C2 at pos 2
    assert queue.queue_size(300) == 1

    drained = await queue.drain(300)
    assert drained == 2  # 1 contended + 1 queued

    drained_status_ids = [msg_id for _, _, msg_id, _ in notifier.drained_events]
    assert 5001 in drained_status_ids
    assert 5002 in drained_status_ids

    turn_a_release.set()
    turn_b_release.set()
    await queue.join(100)
    await queue.join(200)


@pytest.mark.asyncio
async def test_topic_queue_contention_position_progression_and_turn_execution():
    notifier = TestQueueNotifier()
    sem = ContentionBarrierSemaphore(2)

    turn_a_started = asyncio.Event()
    turn_a_release = asyncio.Event()
    turn_b_started = asyncio.Event()
    turn_b_release = asyncio.Event()
    turn_c_started = asyncio.Event()
    turn_c_release = asyncio.Event()

    class ContentionRunner:
        async def run_turn(self, prompt, session, sink, cwd, model):
            if prompt == "task-a":
                turn_a_started.set()
                await turn_a_release.wait()
            elif prompt == "task-b":
                turn_b_started.set()
                await turn_b_release.wait()
            elif prompt == "task-c":
                turn_c_started.set()
                await turn_c_release.wait()
            return TurnResult("c1", "done", [], 1, False)

    queue = TopicQueue(
        max_concurrent=2,
        turn_runner=ContentionRunner(),
        notifier=notifier,
        sink_factory=lambda p, s, sm: InMemoryProgressSink(),
        concurrency_semaphore=sem,
    )

    p_a = IngestedPrompt(chat_id=1, thread_id=100, user_message_id=1, prompt="task-a", files=())
    p_b = IngestedPrompt(chat_id=1, thread_id=200, user_message_id=2, prompt="task-b", files=())
    p_c = IngestedPrompt(
        chat_id=1, thread_id=300, user_message_id=3, prompt="task-c", files=(), status_msg_id=6001
    )

    await queue.dispatch(p_a)
    await queue.dispatch(p_b)
    await turn_a_started.wait()
    await turn_b_started.wait()

    pos_c = await queue.dispatch(p_c)
    assert pos_c == 1
    await sem.contention_reached.wait()

    assert queue.is_active(300) is True
    assert queue._active_turns[300].is_executing is False

    # Release topic A -> permits available, topic C acquires semaphore
    turn_a_release.set()
    await queue.join(100)

    await turn_c_started.wait()
    assert queue._active_turns[300].is_executing is True

    # When C acquired semaphore, its status bubble transitioned to position 0 ("Thinking...")
    assert any(t_id == 300 and pos == 0 and s_id == 6001 for t_id, _, pos, s_id, _ in notifier.changed_events)

    turn_b_release.set()
    turn_c_release.set()
    await queue.join(200)
    await queue.join(300)
    assert queue.count() == 0


@pytest.mark.asyncio
async def test_topic_queue_target_project_boundary_containment(monkeypatch, tmp_path):
    from src import config, db

    monkeypatch.setattr(config, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", True)

    recorded_sessions = []
    recorded_cwds = []

    class BoundarySpyRunner:
        async def run_turn(self, prompt, session, sink, cwd, model):
            recorded_sessions.append(session)
            recorded_cwds.append(cwd)
            return TurnResult("conv-1", "response", [], 1, False)

    queue = TopicQueue(
        max_concurrent=1,
        turn_runner=BoundarySpyRunner(),
        sink_factory=lambda p, s, sm: InMemoryProgressSink(),
    )

    # 1. External directory: /tmp or outside tmp_path should fall back to config.PROJECT_DIR
    external_dir = "/tmp" if tmp_path != Path("/tmp") else "/etc"
    monkeypatch.setattr(
        db,
        "get_topic",
        AsyncMock(return_value={"workspace_path": external_dir, "model": "flash"}),
    )

    p1 = IngestedPrompt(chat_id=1, thread_id=101, user_message_id=1, prompt="p1", files=())
    await queue.dispatch(p1)
    await queue.join(101)

    assert recorded_cwds[0] == str(tmp_path)
    assert recorded_sessions[0].workspace_path == str(tmp_path)

    # 2. Non-existent path should fall back to config.PROJECT_DIR
    non_existent = str(tmp_path / "non_existent_dir_999999")
    monkeypatch.setattr(
        db,
        "get_topic",
        AsyncMock(return_value={"workspace_path": non_existent, "model": "flash"}),
    )

    p2 = IngestedPrompt(chat_id=1, thread_id=102, user_message_id=2, prompt="p2", files=())
    await queue.dispatch(p2)
    await queue.join(102)

    assert recorded_cwds[1] == str(tmp_path)
    assert recorded_sessions[1].workspace_path == str(tmp_path)

    # 3. Valid directory inside config.PROJECT_DIR should be preserved
    valid_subdir = tmp_path / "valid_subdir"
    valid_subdir.mkdir()
    monkeypatch.setattr(
        db,
        "get_topic",
        AsyncMock(return_value={"workspace_path": str(valid_subdir), "model": "flash"}),
    )

    p3 = IngestedPrompt(chat_id=1, thread_id=103, user_message_id=3, prompt="p3", files=())
    await queue.dispatch(p3)
    await queue.join(103)

    assert recorded_cwds[2] == str(valid_subdir.resolve())
    assert recorded_sessions[2].workspace_path == str(valid_subdir.resolve())


@pytest.mark.asyncio
async def test_topic_queue_cancel_all_bounded_teardown_timeout(monkeypatch):
    queue = TopicQueue(max_concurrent=1)

    # Simulate a drain call that hangs indefinitely
    hang_event = asyncio.Event()

    async def hanging_drain(thread_id: int) -> int:
        await hang_event.wait()
        return 0

    monkeypatch.setattr(queue, "drain", hanging_drain)
    queue._queues[999] = MagicMock()

    start_time = asyncio.get_event_loop().time()
    # cancel_all must complete bounded by timeout and suppress TimeoutError
    await queue.cancel_all(timeout=0.05)
    elapsed = asyncio.get_event_loop().time() - start_time

    assert elapsed < 0.5
    assert queue._is_shutting_down is True
    hang_event.set()


def test_queued_turn_legacy_execute_fn_dataclass_field():
    p = IngestedPrompt(chat_id=1, thread_id=1, user_message_id=1, prompt="hi", files=())
    turn_default = QueuedTurn(prompt=p, enqueued_at=100.0)
    assert turn_default.legacy_execute_fn is None

    async def dummy():
        pass

    turn_custom = QueuedTurn(prompt=p, enqueued_at=100.0, legacy_execute_fn=dummy)
    assert turn_custom.legacy_execute_fn is dummy


def test_telegram_queue_notifier_render_status_text_deduplication():
    notifier = TelegramQueueNotifier()
    assert hasattr(notifier, "_render_status_text")

    # Position > 0
    assert (
        notifier._render_status_text(1)
        == "📥 Queued at position #1. Waiting for previous task to complete..."
    )
    assert (
        notifier._render_status_text(5)
        == "📥 Queued at position #5. Waiting for previous task to complete..."
    )

    # Position 0 with and without files
    assert notifier._render_status_text(0, has_files=False) == "🤔 Thinking..."
    assert notifier._render_status_text(0, has_files=True) == "⚙️ Connecting to agent..."


def test_topic_queue_no_private_queue_attribute_access():
    import inspect
    import re
    from src import tasks

    src = inspect.getsource(tasks)
    assert not re.search(
        r"\._queue\b", src
    ), "Private attribute ._queue of asyncio.Queue must not be accessed in src/tasks.py"


def test_topic_queue_calculate_position():
    """Verify _calculate_position shared helper calculates accurate queue positions."""
    sem = asyncio.Semaphore(1)
    queue = TopicQueue(max_concurrent=1, concurrency_semaphore=sem)
    q = queue._get_or_create_queue(10)

    # Empty queue, unlocked semaphore, no in-flight -> position 0
    assert queue._calculate_position(10, q) == 0

    # Semaphore locked -> offset 1
    sem._value = 0
    assert queue._calculate_position(10, q) == 1
    sem._value = 1

    # Active turn executing -> offset 1
    prompt = IngestedPrompt(chat_id=1, thread_id=10, user_message_id=1, prompt="p", files=())
    t = QueuedTurn(prompt=prompt, enqueued_at=1.0)
    t.is_executing = True
    queue._active_turns[10] = t
    assert queue._calculate_position(10, q) == 1

    # Active turn waiting for semaphore permit (not executing) -> offset 2
    t.is_executing = False
    assert queue._calculate_position(10, q) == 2

    # In-flight dispatches account for offset
    queue._dispatching[10] = 3
    # in_flight = max(0, 3 - 1) = 2. position = 2 (offset) + 0 (qsize) + 2 (in_flight) = 4
    assert queue._calculate_position(10, q) == 4


@pytest.mark.asyncio
async def test_topic_queue_concurrent_dispatches_monotonic_positions():
    """Verify concurrent in-flight dispatches on the same thread receive strictly sequential positions."""
    if hasattr(asyncio, "Barrier"):
        started_barrier = asyncio.Barrier(3)
        wait_fn = started_barrier.wait
    else:
        barrier_count = 0
        barrier_event = asyncio.Event()

        async def wait_fn() -> None:
            nonlocal barrier_count
            barrier_count += 1
            if barrier_count == 3:
                barrier_event.set()
            else:
                await barrier_event.wait()

    class BarrierNotifier(TestQueueNotifier):
        async def notify_queued(
            self, thread_id: int, prompt: IngestedPrompt, position: int
        ) -> Optional[int]:
            await wait_fn()
            return await super().notify_queued(thread_id, prompt, position)

    notifier = BarrierNotifier()
    runner = DummyTurnRunner()
    queue = TopicQueue(
        max_concurrent=1,
        turn_runner=runner,
        notifier=notifier,
        sink_factory=lambda p, s, sm: InMemoryProgressSink(),
    )

    p1 = IngestedPrompt(chat_id=1, thread_id=10, user_message_id=1, prompt="p1", files=())
    p2 = IngestedPrompt(chat_id=1, thread_id=10, user_message_id=2, prompt="p2", files=())
    p3 = IngestedPrompt(chat_id=1, thread_id=10, user_message_id=3, prompt="p3", files=())

    pos1, pos2, pos3 = await asyncio.gather(
        queue.dispatch(p1),
        queue.dispatch(p2),
        queue.dispatch(p3),
    )

    assert pos1 == 0
    assert pos2 == 1
    assert pos3 == 2
    await queue.join(10)


@pytest.mark.asyncio
async def test_topic_queue_consumer_1_based_position_recalculation():
    """Verify waiting turn positions in queue decrement to 1-based positions, never 0."""
    notifier = TestQueueNotifier()
    t1_started = asyncio.Event()
    t1_resume = asyncio.Event()

    class PausingRunner:
        async def run_turn(self, prompt, session, sink, cwd, model):
            if prompt == "t1":
                t1_started.set()
                await t1_resume.wait()
            return TurnResult("c1", "done", [], 1, False)

    queue = TopicQueue(
        max_concurrent=1,
        turn_runner=PausingRunner(),
        notifier=notifier,
        sink_factory=lambda p, s, sm: InMemoryProgressSink(),
    )

    p1 = IngestedPrompt(
        chat_id=1, thread_id=50, user_message_id=1, prompt="t1", files=(), status_msg_id=101
    )
    p2 = IngestedPrompt(
        chat_id=1, thread_id=50, user_message_id=2, prompt="t2", files=(), status_msg_id=102
    )
    p3 = IngestedPrompt(
        chat_id=1, thread_id=50, user_message_id=3, prompt="t3", files=(), status_msg_id=103
    )

    pos1 = await queue.dispatch(p1)
    assert pos1 == 0
    await t1_started.wait()

    pos2 = await queue.dispatch(p2)
    pos3 = await queue.dispatch(p3)
    assert pos2 == 1
    assert pos3 == 2

    # Allow t1 to complete
    t1_resume.set()
    await queue.join(50)

    p2_positions = [ev[2] for ev in notifier.changed_events if ev[1].prompt == "t2"]
    p3_positions = [ev[2] for ev in notifier.changed_events if ev[1].prompt == "t3"]

    assert p2_positions == [1, 0]
    assert p3_positions == [2, 1, 0]


@pytest.mark.asyncio
async def test_topic_queue_multi_user_flat_dm_isolation():
    """Verify TopicQueue isolates concurrent flat DM sessions (thread_id=0) across distinct chat_ids."""
    notifier = TestQueueNotifier()
    u1_active_started = asyncio.Event()
    u1_active_release = asyncio.Event()
    u2_active_started = asyncio.Event()
    u2_active_release = asyncio.Event()
    u2_queued_executed = asyncio.Event()
    executed_turns: list[tuple[int, int, str]] = []

    class MultiUserRunner:
        async def run_turn(self, prompt, session, sink, cwd, model):
            if prompt == "u1-active":
                u1_active_started.set()
                await u1_active_release.wait()
            elif prompt == "u2-active":
                u2_active_started.set()
                await u2_active_release.wait()
            elif prompt == "u2-queued":
                u2_queued_executed.set()
            executed_turns.append((session.chat_id, session.thread_id, prompt))
            return TurnResult("c1", "ok", [], 1, False)

    queue = TopicQueue(
        max_concurrent=2,
        turn_runner=MultiUserRunner(),
        notifier=notifier,
        sink_factory=lambda p, s, sm: InMemoryProgressSink(),
    )

    p_u1_act = IngestedPrompt(
        chat_id=101, thread_id=0, user_message_id=11, prompt="u1-active", files=(), status_msg_id=8001
    )
    p_u1_q = IngestedPrompt(
        chat_id=101, thread_id=0, user_message_id=12, prompt="u1-queued", files=(), status_msg_id=8002
    )
    p_u2_act = IngestedPrompt(
        chat_id=202, thread_id=0, user_message_id=21, prompt="u2-active", files=(), status_msg_id=9001
    )
    p_u2_q = IngestedPrompt(
        chat_id=202, thread_id=0, user_message_id=22, prompt="u2-queued", files=(), status_msg_id=9002
    )

    try:
        pos_u1_1 = await queue.dispatch(p_u1_act)
        pos_u2_1 = await queue.dispatch(p_u2_act)
        assert pos_u1_1 == 0
        assert pos_u2_1 == 0

        await asyncio.wait_for(u1_active_started.wait(), timeout=2.0)
        await asyncio.wait_for(u2_active_started.wait(), timeout=2.0)

        pos_u1_2 = await queue.dispatch(p_u1_q)
        pos_u2_2 = await queue.dispatch(p_u2_q)
        assert pos_u1_2 == 1
        assert pos_u2_2 == 1

        # Internal dictionaries are keyed by composite (chat_id, thread_id)
        assert (101, 0) in queue._active_tasks
        assert (202, 0) in queue._active_tasks
        assert (101, 0) in queue._active_turns
        assert (202, 0) in queue._active_turns
        assert (101, 0) in queue._queues
        assert (202, 0) in queue._queues

        # Scoped inspection per (chat_id, thread_id)
        assert queue.is_active(0, chat_id=101) is True
        assert queue.is_active(0, chat_id=202) is True
        assert queue.queue_size(0, chat_id=101) == 1
        assert queue.queue_size(0, chat_id=202) == 1

        st_u1 = queue.status(0, chat_id=101)
        st_u2 = queue.status(0, chat_id=202)
        assert st_u1.is_active is True
        assert st_u1.queued_count == 1
        assert st_u1.active_prompt == "u1-active"
        assert st_u2.is_active is True
        assert st_u2.queued_count == 1
        assert st_u2.active_prompt == "u2-active"

        # User 1 drains their flat DM queue (chat_id=101, thread_id=0)
        drained_u1 = await queue.drain(0, chat_id=101)
        assert drained_u1 == 1

        # User 1 is completely stopped and drained
        assert queue.is_active(0, chat_id=101) is False
        assert queue.queue_size(0, chat_id=101) == 0

        # User 2 is 100% unaffected!
        assert queue.is_active(0, chat_id=202) is True
        assert queue.queue_size(0, chat_id=202) == 1
        assert queue.status(0, chat_id=202).active_prompt == "u2-active"

        # Also test cancel scoped to User 1 when nothing is running does not cancel User 2
        assert queue.cancel(0, chat_id=101) is False
        assert queue.is_active(0, chat_id=202) is True

        # Release User 2 and join User 2's queue
        u2_active_release.set()
        await asyncio.wait_for(queue.join(0, chat_id=202), timeout=2.0)
        assert u2_queued_executed.is_set() is True

        assert (202, 0, "u2-active") in executed_turns
        assert (202, 0, "u2-queued") in executed_turns
        assert not any(cid == 101 for cid, _, _ in executed_turns)
    finally:
        await queue.cancel_all(timeout=1.0)


@pytest.mark.asyncio
async def test_topic_queue_multi_user_flat_dm_cancel_isolation():
    """Verify calling cancel(0, chat_id=101) only cancels User 1's active turn, leaving User 2 running."""
    notifier = TestQueueNotifier()
    u1_started = asyncio.Event()
    u2_started = asyncio.Event()
    u2_release = asyncio.Event()

    class CancelIsolationRunner:
        async def run_turn(self, prompt, session, sink, cwd, model):
            if prompt == "u1":
                u1_started.set()
                await asyncio.Event().wait()
            elif prompt == "u2":
                u2_started.set()
                await u2_release.wait()
            return TurnResult("c1", "ok", [], 1, False)

    queue = TopicQueue(
        max_concurrent=2,
        turn_runner=CancelIsolationRunner(),
        notifier=notifier,
        sink_factory=lambda p, s, sm: InMemoryProgressSink(),
    )

    p1 = IngestedPrompt(
        chat_id=101, thread_id=0, user_message_id=1, prompt="u1", files=(), status_msg_id=7101
    )
    p2 = IngestedPrompt(
        chat_id=202, thread_id=0, user_message_id=2, prompt="u2", files=(), status_msg_id=7202
    )

    try:
        await queue.dispatch(p1)
        await queue.dispatch(p2)
        await asyncio.wait_for(u1_started.wait(), timeout=2.0)
        await asyncio.wait_for(u2_started.wait(), timeout=2.0)

        assert queue.cancel(0, chat_id=101) is True
        await asyncio.wait_for(queue.join(0, chat_id=101), timeout=2.0)

        assert queue.is_active(0, chat_id=101) is False
        assert queue.is_active(0, chat_id=202) is True

        # User 1's cancelled active turn had notify_drained invoked; User 2 did not
        drained_ids = [msg_id for _, _, msg_id, _ in notifier.drained_events]
        assert 7101 in drained_ids
        assert 7202 not in drained_ids

        u2_release.set()
        await asyncio.wait_for(queue.join(0, chat_id=202), timeout=2.0)
        assert queue.is_active(0, chat_id=202) is False
    finally:
        await queue.cancel_all(timeout=1.0)


@pytest.mark.asyncio
async def test_topic_queue_active_turn_cancellation_status_bubble_teardown():
    """Verify cancelling an actively executing turn (turn.is_executing == True) via drain()
    invokes notify_drained alongside sink._safe_delete_status() without leaving orphaned status bubbles.
    """
    notifier = TestQueueNotifier()
    active_started = asyncio.Event()
    safe_delete_called = asyncio.Event()

    class SpySink(InMemoryProgressSink):
        async def _safe_delete_status(self) -> None:
            safe_delete_called.set()

    class ActiveCancelRunner:
        async def run_turn(self, prompt, session, sink, cwd, model):
            await sink.on_status("⚙️ Running: `Analyzing code`...")
            active_started.set()
            await asyncio.Event().wait()
            return TurnResult("c1", "ok", [], 1, False)

    queue = TopicQueue(
        max_concurrent=1,
        turn_runner=ActiveCancelRunner(),
        notifier=notifier,
        sink_factory=lambda p, s, sm: SpySink(),
    )

    p_active = IngestedPrompt(
        chat_id=101,
        thread_id=10,
        user_message_id=55,
        prompt="active-running",
        files=(),
        status_msg_id=7001,
    )
    try:
        await queue.dispatch(p_active)
        await asyncio.wait_for(active_started.wait(), timeout=2.0)

        assert queue._active_turns[(101, 10)].is_executing is True

        # Drain while turn is actively executing with 0 queued turns
        drained = await queue.drain(10, chat_id=101)
        assert drained == 0
        assert safe_delete_called.is_set() is True

        # notify_drained must have been called exactly once for status_msg_id=7001
        drained_status_ids = [msg_id for _, _, msg_id, _ in notifier.drained_events]
        assert drained_status_ids == [7001]
    finally:
        await queue.cancel_all(timeout=1.0)


@pytest.mark.asyncio
async def test_topic_queue_default_chat_id_zero_when_falsy():
    """Verify dispatch defaults chat_id to 0 in composite key when prompt.chat_id is 0."""
    runner = DummyTurnRunner()
    queue = TopicQueue(
        max_concurrent=1,
        turn_runner=runner,
        sink_factory=lambda p, s, sm: InMemoryProgressSink(),
    )
    p = IngestedPrompt(chat_id=0, thread_id=77, user_message_id=1, prompt="zero-chat", files=())
    pos = await queue.dispatch(p)
    assert pos == 0
    await asyncio.wait_for(queue.join(77), timeout=2.0)
    assert runner.calls == ["zero-chat"]


@pytest.mark.asyncio
async def test_topic_queue_active_turn_dynamic_sink_status_id_synced_to_notify_drained():
    """Verify that if a sink replaces status_msg_id during turn execution (e.g. after a milestone),
    drain() passes the latest sink.status_msg_id to notify_drained.
    """
    notifier = TestQueueNotifier()
    active_started = asyncio.Event()

    class DynamicStatusSink(InMemoryProgressSink):
        def __init__(self, initial_status_id: Optional[int]) -> None:
            super().__init__()
            self.status_msg_id = initial_status_id

        async def on_status(self, text: str) -> None:
            await super().on_status(text)
            self.status_msg_id = 9999

        async def _safe_delete_status(self) -> None:
            self.status_msg_id = None

    class DynamicStatusRunner:
        async def run_turn(self, prompt, session, sink, cwd, model):
            await sink.on_status("⚙️ Running: `Executing step`...")
            active_started.set()
            await asyncio.Event().wait()
            return TurnResult("c1", "ok", [], 1, False)

    queue = TopicQueue(
        max_concurrent=1,
        turn_runner=DynamicStatusRunner(),
        notifier=notifier,
        sink_factory=lambda p, s, sm: DynamicStatusSink(sm),
    )

    p = IngestedPrompt(
        chat_id=303, thread_id=15, user_message_id=9, prompt="dyn", files=(), status_msg_id=1111
    )
    try:
        await queue.dispatch(p)
        await asyncio.wait_for(active_started.wait(), timeout=2.0)

        drained = await queue.drain(15, chat_id=303)
        assert drained == 0

        drained_status_ids = [msg_id for _, _, msg_id, _ in notifier.drained_events]
        assert drained_status_ids == [9999]
    finally:
        await queue.cancel_all(timeout=1.0)


@pytest.mark.asyncio
async def test_topic_queue_single_arg_backward_compat_across_all_methods():
    """Verify single-argument calls (is_active, queue_size, status, cancel, drain, join)
    remain 100% backward compatible when prompts were dispatched with non-zero chat_id.
    """
    notifier = TestQueueNotifier()
    started = asyncio.Event()

    class BlockingRunner:
        async def run_turn(self, prompt, session, sink, cwd, model):
            started.set()
            await asyncio.Event().wait()
            return TurnResult("c1", "ok", [], 1, False)

    queue = TopicQueue(
        max_concurrent=1,
        turn_runner=BlockingRunner(),
        notifier=notifier,
        sink_factory=lambda p, s, sm: InMemoryProgressSink(),
    )

    p1 = IngestedPrompt(
        chat_id=555, thread_id=88, user_message_id=1, prompt="compat-1", files=(), status_msg_id=6101
    )
    p2 = IngestedPrompt(
        chat_id=555, thread_id=88, user_message_id=2, prompt="compat-2", files=(), status_msg_id=6102
    )

    try:
        await queue.dispatch(p1)
        await asyncio.wait_for(started.wait(), timeout=2.0)
        await queue.dispatch(p2)

        assert queue.is_active(88) is True
        assert queue.queue_size(88) == 1
        st = queue.status(88)
        assert st.thread_id == 88
        assert st.is_active is True
        assert st.queued_count == 1
        assert st.active_prompt == "compat-1"

        drained = await queue.drain(88)
        assert drained == 1
        assert queue.is_active(88) is False
        assert queue.queue_size(88) == 0
        await asyncio.wait_for(queue.join(88), timeout=2.0)
    finally:
        await queue.cancel_all(timeout=1.0)


def test_topic_key_dict_userdict_inheritance_and_mapping_contracts():
    assert issubclass(_TopicKeyDict, collections.UserDict)
    d = _TopicKeyDict()
    assert isinstance(d, collections.UserDict)

    # 1. Setting and getting via bare int normalizes to (0, thread_id)
    d[42] = "val_42"
    assert (0, 42) in d.data
    assert (0, 42) in d
    assert 42 in d
    assert d[42] == "val_42"
    assert d[(0, 42)] == "val_42"
    assert d.get(42) == "val_42"
    assert d.get((0, 42)) == "val_42"

    # 2. setdefault normalizes and returns existing or default
    assert d.setdefault(42, "new_val") == "val_42"
    assert d.setdefault(99, "val_99") == "val_99"
    assert (0, 99) in d.data
    assert d[99] == "val_99"
    assert d.setdefault((101, 5), "val_composite") == "val_composite"
    assert (101, 5) in d.data

    # 3. del normalizes keys
    del d[42]
    assert 42 not in d
    assert (0, 42) not in d.data
    with pytest.raises(KeyError):
        del d[42]

    del d[(101, 5)]
    assert (101, 5) not in d
    with pytest.raises(KeyError):
        del d[(101, 5)]

    # 4. pop normalizes keys
    assert d.pop(99) == "val_99"
    assert 99 not in d
    assert d.pop(99, "default_val") == "default_val"
    with pytest.raises(KeyError):
        d.pop(99)

    # 5. update normalizes keys
    d.update({10: "val_10", 20: "val_20"})
    assert (0, 10) in d.data
    assert (0, 20) in d.data
    assert d[10] == "val_10"
    assert d[20] == "val_20"

    d.update([(30, "val_30")])
    assert (0, 30) in d.data
    assert d[30] == "val_30"

    # 6. popitem and clear
    k, v = d.popitem()
    assert isinstance(k, tuple)
    assert len(d) == 2
    d.clear()
    assert len(d) == 0

    # 8. Initializer with mapping
    d2 = _TopicKeyDict({55: "val_55"})
    assert (0, 55) in d2.data
    assert d2[55] == "val_55"


def test_topic_key_dict_fallback_resolution_for_composite_keys():
    d = _TopicKeyDict()

    # Pre-populate with composite key (chat_id, thread_id)
    d[(123, 77)] = "foo"
    assert (123, 77) in d.data
    assert (0, 77) not in d.data

    # Lookup via bare int resolves to composite key
    assert 77 in d
    assert d[77] == "foo"
    assert d.get(77) == "foo"
    assert d.setdefault(77, "bar") == "foo"

    # Deleting via bare int deletes the underlying composite key
    del d[77]
    assert 77 not in d
    assert (123, 77) not in d.data
    with pytest.raises(KeyError):
        del d[77]

    # Pop via bare int when stored under composite
    d[(456, 88)] = "bar"
    assert d.pop(88) == "bar"
    assert (456, 88) not in d.data
    assert 88 not in d


def test_topic_key_dict_boolean_keys_prevent_coercion():
    d = _TopicKeyDict()

    # Store with boolean keys True and False
    d[True] = "bool_true"
    d[False] = "bool_false"

    # Crucial assertion: boolean keys must NOT be coerced to (0, 1) or (0, 0)
    assert (0, 1) not in d.data
    assert (0, 0) not in d.data
    assert (0, True) not in d.data
    assert (0, False) not in d.data

    assert True in d
    assert False in d
    assert d[True] == "bool_true"
    assert d[False] == "bool_false"
    assert d.get(True) == "bool_true"
    assert d.get(False) == "bool_false"

    # Integer lookups 1 and 0 must NOT match boolean keys
    assert 1 not in d
    assert 0 not in d
    assert d.get(1) is None
    assert d.get(0) is None

    # Deleting boolean key True
    del d[True]
    assert True not in d
    assert False in d
    assert d[False] == "bool_false"

    # setdefault with boolean key
    assert d.setdefault(True, "new_true") == "new_true"
    assert (0, 1) not in d.data
    assert d.pop(True) == "new_true"
    assert (0, 1) not in d.data


def test_topic_queue_status_chat_id_field_and_population():
    # Default is None
    st = TopicQueueStatus(thread_id=1, is_active=False, queued_count=0)
    assert st.chat_id is None

    # Explicit chat_id
    st2 = TopicQueueStatus(thread_id=1, is_active=False, queued_count=0, chat_id=123)
    assert st2.chat_id == 123

    # Frozen dataclass invariant
    with pytest.raises(AttributeError):
        st2.chat_id = 456

    # TopicQueue.status populates chat_id
    queue = TopicQueue(max_concurrent=1)
    status_scoped = queue.status(thread_id=10, chat_id=999)
    assert status_scoped.thread_id == 10
    assert status_scoped.chat_id == 999

    status_unscoped = queue.status(thread_id=10)
    assert status_unscoped.thread_id == 10
    assert status_unscoped.chat_id is None


@pytest.mark.asyncio
async def test_topic_queue_safe_notify_drained_deduplication_and_suppression():
    notifier = TestQueueNotifier()
    queue = TopicQueue(max_concurrent=1, notifier=notifier)

    prompt = IngestedPrompt(
        chat_id=10, thread_id=20, user_message_id=1, prompt="p", files=(), status_msg_id=777
    )
    turn = QueuedTurn(prompt=prompt, enqueued_at=100.0, status_msg_id=777)
    assert turn._drained is False

    # First call: triggers notify_drained and sets turn._drained = True
    await queue._safe_notify_drained(20, turn)
    assert turn._drained is True
    assert len(notifier.drained_events) == 1
    t_id, p, s_id, _ = notifier.drained_events[0]
    assert t_id == 20
    assert p == prompt
    assert s_id == 777

    # Second and third calls: deduplicated, no additional notification
    await queue._safe_notify_drained(20, turn)
    await queue._safe_notify_drained(20, turn)
    assert len(notifier.drained_events) == 1

    # Exception suppression
    class FailingNotifier(TestQueueNotifier):
        async def notify_drained(self, thread_id, prompt, status_msg_id):
            raise RuntimeError("Telegram API failure")

    queue_failing = TopicQueue(max_concurrent=1, notifier=FailingNotifier())
    turn2 = QueuedTurn(prompt=prompt, enqueued_at=100.0, status_msg_id=888)
    # Must not raise
    await queue_failing._safe_notify_drained(20, turn2)
    assert turn2._drained is True

    # Safe against objects without prompt
    await queue._safe_notify_drained(20, object())


@pytest.mark.asyncio
async def test_topic_queue_drain_and_cancel_notification_deduplication():
    """Verify that when an actively executing turn is cancelled via drain(),
    both _run_wrapped and _drain_single invoke _safe_notify_drained,
    resulting in exactly one notify_drained event.
    """
    notifier = TestQueueNotifier()
    active_started = asyncio.Event()

    class BarrierRunner:
        async def run_turn(self, prompt, session, sink, cwd, model):
            active_started.set()
            await asyncio.Event().wait()
            return TurnResult("c1", "ok", [], 1, False)

    queue = TopicQueue(
        max_concurrent=1,
        turn_runner=BarrierRunner(),
        notifier=notifier,
        sink_factory=lambda p, s, sm: InMemoryProgressSink(),
    )

    prompt = IngestedPrompt(
        chat_id=1, thread_id=99, user_message_id=1, prompt="test-dedup", files=(), status_msg_id=5555
    )
    await queue.dispatch(prompt)
    await active_started.wait()

    # Drain while executing
    await queue.drain(99)

    # notifier.drained_events must contain status_msg_id=5555 EXACTLY once
    matching_events = [ev for ev in notifier.drained_events if ev[2] == 5555]
    assert len(matching_events) == 1


def test_topic_key_dict_boolean_composite_key_prevents_coercion():
    d = _TopicKeyDict()

    # Pre-populate with composite keys where the second element is boolean
    d[(10, True)] = "composite_bool_true"
    d[(20, False)] = "composite_bool_false"

    # Integer lookups 1 and 0 must NOT match (10, True) or (20, False)
    assert 1 not in d
    assert 0 not in d
    assert d.get(1) is None
    assert d.get(0) is None
    with pytest.raises(KeyError):
        del d[1]
    with pytest.raises(KeyError):
        del d[0]
    assert d.pop(1, "def_1") == "def_1"
    assert d.pop(0, "def_0") == "def_0"

    # Composite boolean access works directly
    assert (10, True) in d
    assert d[(10, True)] == "composite_bool_true"

    # Now store legitimate integer composite key
    d[(30, 1)] = "composite_int_one"
    assert 1 in d
    assert d[1] == "composite_int_one"


@pytest.mark.asyncio
async def test_topic_queue_safe_notify_drained_fallback_to_prompt_status_id():
    notifier = TestQueueNotifier()
    queue = TopicQueue(max_concurrent=1, notifier=notifier)

    prompt = IngestedPrompt(
        chat_id=1, thread_id=2, user_message_id=3, prompt="fallback-test", files=(), status_msg_id=8888
    )
    # turn.status_msg_id is None, prompt.status_msg_id is 8888
    turn = QueuedTurn(prompt=prompt, enqueued_at=100.0, status_msg_id=None)

    await queue._safe_notify_drained(2, turn)
    assert len(notifier.drained_events) == 1
    assert notifier.drained_events[0][2] == 8888


@pytest.mark.asyncio
async def test_topic_queue_drain_single_bare_int_and_teardown():
    notifier = TestQueueNotifier()
    queue = TopicQueue(max_concurrent=1, notifier=notifier)

    # Calling _drain_single with bare int must not raise TypeError
    drained = await queue._drain_single(777)
    assert drained == 0


def test_topic_queue_status_resolves_chat_id_from_active_topic_among_multiple():
    queue = TopicQueue(max_concurrent=1)

    # Simulate two topics sharing thread_id 50: (100, 50) idle and (200, 50) active
    queue._queues[(100, 50)] = _TopicKeyDict()
    queue._active_prompts[(200, 50)] = "active_work_in_chat_200"

    # Status without chat_id should resolve to active topic (200) rather than idle (100)
    status = queue.status(50)
    assert status.thread_id == 50
    assert status.chat_id == 200
    assert status.active_prompt == "active_work_in_chat_200"


@pytest.mark.asyncio
async def test_consumer_cancellation_cancels_turn_task_and_propagates():
    notifier = TestQueueNotifier()
    turn_running = asyncio.Event()

    class SleepRunner:
        async def run_turn(self, prompt, session, sink, cwd, model):
            turn_running.set()
            await asyncio.sleep(100.0)
            return TurnResult("c1", "ok", [], 1, False)

    queue = TopicQueue(
        max_concurrent=1,
        turn_runner=SleepRunner(),
        notifier=notifier,
        sink_factory=lambda p, s, sm: InMemoryProgressSink(),
    )

    prompt = IngestedPrompt(
        chat_id=1, thread_id=55, user_message_id=1, prompt="worker-cancel", files=(), status_msg_id=123
    )
    await queue.dispatch(prompt)
    await turn_running.wait()

    worker_task = queue._workers[(1, 55)]
    active_turn_task = queue._active_tasks[(1, 55)]

    # Cancel worker directly
    worker_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await worker_task

    # Both worker and turn task must be done (not orphaned)
    assert active_turn_task.done()
    assert worker_task.done()


def test_topic_queue_resolve_keys_rejects_boolean_thread_ids():
    queue = TopicQueue(max_concurrent=1)
    queue._queues[(10, True)] = _TopicQueueBuffer()
    queue._queues[(20, False)] = _TopicQueueBuffer()
    queue._queues[(True, 1)] = _TopicQueueBuffer()
    queue._queues[(False, 0)] = _TopicQueueBuffer()
    queue._queues[(30, 1)] = _TopicQueueBuffer()
    queue._queues[(30, 0)] = _TopicQueueBuffer()

    # _resolve_keys(1) must only match (30, 1) and not (10, True) or (True, 1)
    matched_1 = queue._resolve_keys(1)
    assert matched_1 == [(30, 1)]

    # _resolve_keys(0) must only match (30, 0) and not (20, False) or (False, 0)
    matched_0 = queue._resolve_keys(0)
    assert matched_0 == [(30, 0)]

    # Calling _resolve_keys directly with booleans must return empty list
    assert queue._resolve_keys(True) == []
    assert queue._resolve_keys(False) == []
    assert queue._resolve_keys(1, chat_id=True) == []
    assert queue._resolve_keys(True, chat_id=10) == []

    # is_active and queue_size with booleans must safely return False and 0
    assert queue.is_active(True) is False
    assert queue.is_active(False) is False
    assert queue.queue_size(True) == 0
    assert queue.queue_size(False) == 0


def test_topic_key_dict_resolve_int_key_rejects_boolean_keys():
    d = _TopicKeyDict()
    d[(True, 1)] = "bool_chat"
    d[(10, True)] = "bool_thread"
    d[(30, 1)] = "int_one"

    # Integer 1 matches (30, 1)
    assert d._resolve_int_key(1) == (30, 1)

    # Calling _resolve_int_key with booleans must NOT match integer thread IDs
    assert d._resolve_int_key(True) == (0, True)
    assert d._resolve_int_key(False) == (0, False)


@pytest.mark.asyncio
async def test_topic_queue_status_multi_user_flat_dm_scoped_metrics():
    queue = TopicQueue(max_concurrent=1)
    q1 = _TopicQueueBuffer()
    dummy_turn1 = MagicMock(spec=QueuedTurn)
    dummy_turn2 = MagicMock(spec=QueuedTurn)
    await q1.put(dummy_turn1)
    await q1.put(dummy_turn2)

    q2 = _TopicQueueBuffer()
    dummy_turn3 = MagicMock(spec=QueuedTurn)
    dummy_turn4 = MagicMock(spec=QueuedTurn)
    dummy_turn5 = MagicMock(spec=QueuedTurn)
    await q2.put(dummy_turn3)
    await q2.put(dummy_turn4)
    await q2.put(dummy_turn5)

    queue._queues[(100, 0)] = q1
    queue._queues[(200, 0)] = q2
    queue._active_prompts[(100, 0)] = "chat 100 active task"

    mock_task = MagicMock(spec=asyncio.Task)
    mock_task.done.return_value = False
    queue._active_tasks[(100, 0)] = mock_task

    # When chat_id is omitted in status(0), it resolves to chat 100 and scopes metrics
    status = queue.status(0)
    assert status.thread_id == 0
    assert status.chat_id == 100
    assert status.active_prompt == "chat 100 active task"
    assert status.is_active is True
    # queued_count must be 2 (chat 100 only), NOT 5 (global sum across all chats)
    assert status.queued_count == 2

    # When chat_id is explicitly passed as 200, queued_count is 3 and is_active is False
    status_200 = queue.status(0, chat_id=200)
    assert status_200.thread_id == 0
    assert status_200.chat_id == 200
    assert status_200.is_active is False
    assert status_200.queued_count == 3

    # Verification: active task in _active_tasks without _active_prompts resolves to that active chat
    queue_no_prompt = TopicQueue(max_concurrent=1)
    queue_no_prompt._queues[(100, 0)] = q1
    queue_no_prompt._queues[(200, 0)] = q2
    mock_task_200 = MagicMock(spec=asyncio.Task)
    mock_task_200.done.return_value = False
    queue_no_prompt._active_tasks[(200, 0)] = mock_task_200

    status_active_task = queue_no_prompt.status(0)
    assert status_active_task.chat_id == 200
    assert status_active_task.is_active is True
    assert status_active_task.queued_count == 3

    # Verification: when (0, 0) legacy queue exists alongside (100, 0), non-zero chat_id resolves correctly
    queue_with_legacy = TopicQueue(max_concurrent=1)
    queue_with_legacy._queues[(0, 0)] = _TopicQueueBuffer()
    queue_with_legacy._queues[(100, 0)] = q1
    status_legacy = queue_with_legacy.status(0)
    assert status_legacy.chat_id == 100
    assert status_legacy.queued_count == 2

    # Verification: when (0, 0) has an active prompt/task, it does not contaminate chat 100
    queue_legacy_active = TopicQueue(max_concurrent=1)
    queue_legacy_active._queues[(0, 0)] = _TopicQueueBuffer()
    queue_legacy_active._queues[(100, 0)] = q1
    queue_legacy_active._active_prompts[(0, 0)] = "legacy active prompt"
    mock_legacy_task = MagicMock(spec=asyncio.Task)
    mock_legacy_task.done.return_value = False
    queue_legacy_active._active_tasks[(0, 0)] = mock_legacy_task

    status_legacy_active = queue_legacy_active.status(0)
    # The active prompt belongs to (0, 0), so chat_id remains None (legacy) and is_active is True
    assert status_legacy_active.chat_id is None
    assert status_legacy_active.is_active is True
    assert status_legacy_active.active_prompt == "legacy active prompt"


def test_topic_queue_status_deterministic_chat_tie_breaking():
    """Verifies that TopicQueue.status applies deterministic chat_id sorting across multiple non-zero chats."""
    queue = TopicQueue(max_concurrent=2)
    # Add active tasks for both chat 200 and chat 100 on thread 42
    mock_task_100 = MagicMock(spec=asyncio.Task)
    mock_task_100.done.return_value = False
    mock_task_200 = MagicMock(spec=asyncio.Task)
    mock_task_200.done.return_value = False

    queue._active_tasks[(200, 42)] = mock_task_200
    queue._active_tasks[(100, 42)] = mock_task_100

    # Query status for thread 42 with chat_id=None
    # Sorting key (0 if k[0] != 0 else 1, k[0]) guarantees (100, 42) is evaluated before (200, 42)
    status = queue.status(42)
    assert status.chat_id == 100
    assert status.is_active is True


@pytest.mark.asyncio
async def test_topic_queue_status_deterministic_idle_chat_tie_breaking():
    """Verifies that TopicQueue.status resolves deterministically to the lowest non-zero chat ID
    when multiple non-zero chats have queued turns on the same thread without active tasks (idle).
    """
    queue = TopicQueue(max_concurrent=2)
    q_200 = _TopicQueueBuffer()
    q_100 = _TopicQueueBuffer()
    dummy_turn_200 = MagicMock(spec=QueuedTurn)
    dummy_turn_100 = MagicMock(spec=QueuedTurn)
    await q_200.put(dummy_turn_200)
    await q_100.put(dummy_turn_100)

    # Insert chat 200 before chat 100 in dict to ensure dict iteration order would be 200 first if unsorted
    queue._queues[(200, 42)] = q_200
    queue._queues[(100, 42)] = q_100

    # Ensure no active tasks or prompts are present
    assert (200, 42) not in queue._active_tasks
    assert (100, 42) not in queue._active_tasks

    # Query status for thread 42 without specifying chat_id
    status = queue.status(42)
    assert status.thread_id == 42
    assert status.chat_id == 100
    assert status.is_active is False
    assert status.queued_count == 1


@pytest.mark.asyncio
async def test_topic_queue_status_asymmetric_idle_occupancy_tie_breaking():
    """Verifies that TopicQueue.status prioritizes non-zero chats with non-empty queues (queue_size > 0)
    during idle tie-breaking on a shared thread when another non-zero chat with a lower ID has an empty queue,
    deterministically breaks ties among multiple occupied queues, and falls back to lowest non-zero chat ID when all are empty.
    """
    queue = TopicQueue(max_concurrent=2)
    q_100 = _TopicQueueBuffer()  # 0 queued items
    q_200 = _TopicQueueBuffer()  # 3 queued items
    for _ in range(3):
        await q_200.put(MagicMock(spec=QueuedTurn))

    queue._queues[(100, 42)] = q_100
    queue._queues[(200, 42)] = q_200

    # Ensure no active tasks or prompts are present
    assert (100, 42) not in queue._active_tasks
    assert (200, 42) not in queue._active_tasks

    status = queue.status(42)
    assert status.thread_id == 42
    assert status.chat_id == 200
    assert status.is_active is False
    assert status.queued_count == 3

    # Multi-chat: chat 100 (0 items), chat 200 (3 items), chat 300 (5 items) -> resolves to lowest occupied (200)
    q_300 = _TopicQueueBuffer()
    for _ in range(5):
        await q_300.put(MagicMock(spec=QueuedTurn))
    queue._queues[(300, 42)] = q_300
    status_multi = queue.status(42)
    assert status_multi.chat_id == 200
    assert status_multi.queued_count == 3

    # All empty: when all non-zero queues are empty, falls back deterministically to lowest non-zero chat ID (100)
    queue_empty = TopicQueue(max_concurrent=2)
    queue_empty._queues[(100, 42)] = _TopicQueueBuffer()
    queue_empty._queues[(200, 42)] = _TopicQueueBuffer()
    queue_empty._queues[(300, 42)] = _TopicQueueBuffer()
    status_empty = queue_empty.status(42)
    assert status_empty.chat_id == 100
    assert status_empty.queued_count == 0

    # Negative chat ID (supergroup) tie-breaking: negative chat ID sorts before positive DM chat ID
    queue_sg = TopicQueue(max_concurrent=2)
    q_sg = _TopicQueueBuffer()
    for _ in range(2):
        await q_sg.put(MagicMock(spec=QueuedTurn))
    queue_sg._queues[(-1001234567890, 42)] = q_sg
    queue_sg._queues[(200, 42)] = q_200
    status_sg = queue_sg.status(42)
    assert status_sg.chat_id == -1001234567890
    assert status_sg.queued_count == 2


@pytest.mark.asyncio
async def test_topic_queue_err_bind_03_queued_turn_prior_to_execution():
    """[ERR-BIND-03]: TopicQueue correctly reports queue_size=1 and is_active=False prior to subprocess execution."""
    import time

    queue = TopicQueue(max_concurrent=1)
    prompt = IngestedPrompt(
        chat_id=-1001,
        thread_id=42,
        user_message_id=99,
        prompt="queued turn prior to execution",
        files=(),
    )
    turn = QueuedTurn(prompt=prompt, enqueued_at=time.time(), initial_position=1)
    q = queue._get_or_create_queue((-1001, 42))
    await q.put(turn)

    # Prior to worker consumer task or subprocess execution
    assert queue.is_active(42, chat_id=-1001) is False
    assert queue.queue_size(42, chat_id=-1001) == 1

    # Verify status snapshot
    st = queue.status(42, chat_id=-1001)
    assert st.is_active is False
    assert st.queued_count == 1
    assert st.chat_id == -1001

    # Verify combined boolean condition used by bind_handler mid-turn guard
    assert (queue.is_active(42, chat_id=-1001) or queue.queue_size(42, chat_id=-1001) > 0) is True

    # Queue remains untouched
    assert queue.queue_size(42, chat_id=-1001) == 1


setattr(test_topic_queue_err_bind_03_queued_turn_prior_to_execution, "ERR-BIND-03", True)
setattr(test_topic_queue_err_bind_03_queued_turn_prior_to_execution, "ERR_BIND_03", True)


@pytest.mark.asyncio
async def test_topic_queue_mid_turn_guard_isolation_EDGE_BIND_02():
    """[EDGE-BIND-02]: TopicQueue provides per-topic mid-turn guard isolation between active/queued topics and idle topics."""
    queue = TopicQueue(max_concurrent=2)

    # Topic A: (-1001, 42) has an active running turn
    mock_task_42 = MagicMock(spec=asyncio.Task)
    mock_task_42.done.return_value = False
    queue._active_tasks[(-1001, 42)] = mock_task_42

    # Topic B: (-1001, 43) is completely idle
    assert queue.is_active(42, chat_id=-1001) is True
    assert queue.is_active(43, chat_id=-1001) is False
    assert queue.queue_size(42, chat_id=-1001) == 0
    assert queue.queue_size(43, chat_id=-1001) == 0

    # Topic A: task finishes, but a new turn is queued in buffer
    queue._active_tasks.pop((-1001, 42), None)
    q_42 = _TopicQueueBuffer()
    await q_42.put(MagicMock(spec=QueuedTurn))
    queue._queues[(-1001, 42)] = q_42

    assert queue.is_active(42, chat_id=-1001) is False
    assert queue.queue_size(42, chat_id=-1001) == 1
    assert queue.is_active(43, chat_id=-1001) is False
    assert queue.queue_size(43, chat_id=-1001) == 0

    # Topic A active turn also recognized via _active_turns
    queue._queues.pop((-1001, 42), None)
    mock_turn = MagicMock(spec=QueuedTurn)
    queue._active_turns[(-1001, 42)] = mock_turn

    assert queue.is_active(42, chat_id=-1001) is True
    assert queue.is_active(43, chat_id=-1001) is False


setattr(
    test_topic_queue_mid_turn_guard_isolation_EDGE_BIND_02,
    "EDGE-BIND-02",
    True,
)


@pytest.mark.asyncio
async def test_turn_bind_01_bound_topic_executes_in_target_project_with_matching_project_id(
    tmp_path, monkeypatch
):
    from src import config, db, projects
    from src.turn_runner import TurnRunner, InMemoryProgressSink

    db_file = tmp_path / "test_gateway.db"
    monkeypatch.setattr(config, "DB_PATH", db_file)
    await db.init_db(db_file)

    ws_root = tmp_path / "workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)
    home_dir = ws_root / "default"
    home_dir.mkdir(parents=True, exist_ok=True)
    marketing_dir = ws_root / "marketing"
    marketing_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_dir)
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    projects.clear_project_cache()

    await db.save_topic(
        chat_id=-1001,
        thread_id=42,
        topic_name="Marketing",
        workspace_path=str(marketing_dir),
    )

    spawned_calls = []

    async def fake_launcher(*cmd, **kwargs):
        spawned_calls.append({"cmd": list(cmd), "kwargs": kwargs})
        proc = AsyncMock()
        proc.pid = 99999
        proc.returncode = 0
        proc.wait = AsyncMock(return_value=0)
        lines = [
            b'{"event": "result", "result": {"response": "Marketing turn done", "status": "SUCCESS"}}\n',
        ]

        async def readline():
            if lines:
                return lines.pop(0)
            return b""

        proc.stdout.readline = AsyncMock(side_effect=readline)

        async def stderr_read(n=4096):
            return b""

        proc.stderr.read = AsyncMock(side_effect=stderr_read)

        transport_mock = AsyncMock()
        transport_mock.is_closing = lambda: False
        transport_mock.close = lambda: None
        proc._transport = transport_mock
        return proc

    runner = TurnRunner(db_path=db_file, process_launcher=fake_launcher)
    queue = TopicQueue(
        max_concurrent=1,
        turn_runner=runner,
        sink_factory=lambda p, s, sm: InMemoryProgressSink(),
    )

    prompt = IngestedPrompt(
        chat_id=-1001,
        thread_id=42,
        user_message_id=10,
        prompt="Execute marketing task",
        files=(),
    )

    await queue.dispatch(prompt)
    await queue.join(42, chat_id=-1001)

    assert len(spawned_calls) == 1
    call = spawned_calls[0]
    cmd = call["cmd"]
    kwargs = call["kwargs"]

    expected_marketing_path = str(marketing_dir.resolve())
    expected_home_path = str(home_dir.resolve())

    # [TURN-BIND-01]: cwd MUST be set to the resolved marketing directory, NOT Home Anchor
    assert kwargs.get("cwd") == expected_marketing_path
    assert kwargs.get("cwd") != expected_home_path

    # Subprocess cmd MUST have --add-dir and --project resolved for marketing
    assert "--add-dir" in cmd
    add_dir_idx = cmd.index("--add-dir")
    assert cmd[add_dir_idx + 1] == expected_marketing_path

    expected_project_id = projects.get_or_create_project_id(expected_marketing_path)
    home_project_id = projects.get_or_create_project_id(expected_home_path)
    assert expected_project_id != home_project_id

    assert "--project" in cmd
    project_idx = cmd.index("--project")
    assert cmd[project_idx + 1] == expected_project_id

    # ANTIGRAVITY_PROJECT_ID in env MUST match marketing project ID
    assert kwargs.get("env") is not None
    assert kwargs["env"].get("ANTIGRAVITY_PROJECT_ID") == expected_project_id


@pytest.mark.asyncio
async def test_turn_bind_02_allowed_workspace_roots_executes_without_fallback(
    tmp_path, monkeypatch
):
    from src import config, db
    from src.turn_runner import TurnRunner, InMemoryProgressSink

    db_file = tmp_path / "test_gateway.db"
    monkeypatch.setattr(config, "DB_PATH", db_file)
    await db.init_db(db_file)

    ws_root = tmp_path / "workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)
    home_dir = ws_root / "default"
    home_dir.mkdir(parents=True, exist_ok=True)

    allowed_root = tmp_path / "var_www"
    client_dir = allowed_root / "client-a"
    client_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_dir)
    monkeypatch.setattr(config, "ALLOWED_WORKSPACE_ROOTS", (allowed_root,))
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)

    await db.save_topic(
        chat_id=-1001,
        thread_id=43,
        topic_name="Client A",
        workspace_path=str(client_dir),
    )

    spawned_calls = []

    async def fake_launcher(*cmd, **kwargs):
        spawned_calls.append({"cmd": list(cmd), "kwargs": kwargs})
        proc = AsyncMock()
        proc.pid = 99998
        proc.returncode = 0
        proc.wait = AsyncMock(return_value=0)
        lines = [
            b'{"event": "result", "result": {"response": "Client-a turn done", "status": "SUCCESS"}}\n',
        ]

        async def readline():
            if lines:
                return lines.pop(0)
            return b""

        proc.stdout.readline = AsyncMock(side_effect=readline)

        async def stderr_read(n=4096):
            return b""

        proc.stderr.read = AsyncMock(side_effect=stderr_read)

        transport_mock = AsyncMock()
        transport_mock.is_closing = lambda: False
        transport_mock.close = lambda: None
        proc._transport = transport_mock
        return proc

    runner = TurnRunner(db_path=db_file, process_launcher=fake_launcher)
    queue = TopicQueue(
        max_concurrent=1,
        turn_runner=runner,
        sink_factory=lambda p, s, sm: InMemoryProgressSink(),
    )

    prompt = IngestedPrompt(
        chat_id=-1001,
        thread_id=43,
        user_message_id=11,
        prompt="Execute client-a task",
        files=(),
    )

    await queue.dispatch(prompt)
    await queue.join(43, chat_id=-1001)

    assert len(spawned_calls) == 1
    call = spawned_calls[0]
    kwargs = call["kwargs"]

    expected_client_path = str(client_dir.resolve())
    expected_home_path = str(home_dir.resolve())

    # [TURN-BIND-02]: TopicQueue MUST NOT clamp or fall back to PROJECT_DIR
    assert kwargs.get("cwd") == expected_client_path
    assert kwargs.get("cwd") != expected_home_path


@pytest.mark.asyncio
async def test_edge_turn_bind_01_unbound_topic_executes_in_home_anchor(
    tmp_path, monkeypatch
):
    """[EDGE-TURN-BIND-01]: Unbound topic or topic bound to PROJECT_DIR runs inside Home Anchor PROJECT_DIR."""
    from src import config, db, projects
    from src.turn_runner import TurnRunner, InMemoryProgressSink

    db_file = tmp_path / "test_gateway.db"
    monkeypatch.setattr(config, "DB_PATH", db_file)
    await db.init_db(db_file)

    ws_root = tmp_path / "workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)
    home_dir = ws_root / "default"
    home_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_dir)
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    projects.clear_project_cache()

    # Topic 50 has workspace_path=None (unbound)
    await db.save_topic(
        chat_id=-1001,
        thread_id=50,
        topic_name="Unbound Topic",
        workspace_path=None,
    )
    # Topic 51 explicitly bound to PROJECT_DIR
    await db.save_topic(
        chat_id=-1001,
        thread_id=51,
        topic_name="Default Bound Topic",
        workspace_path=str(home_dir),
    )

    spawned_calls = []

    async def fake_launcher(*cmd, **kwargs):
        spawned_calls.append({"cmd": list(cmd), "kwargs": kwargs})
        proc = AsyncMock()
        proc.pid = 99991
        proc.returncode = 0
        proc.wait = AsyncMock(return_value=0)
        lines = [
            b'{"event": "result", "result": {"response": "Home anchor turn done", "status": "SUCCESS"}}\n',
        ]

        async def readline():
            if lines:
                return lines.pop(0)
            return b""

        proc.stdout.readline = AsyncMock(side_effect=readline)
        proc.stderr.read = AsyncMock(side_effect=lambda n=4096: b"")
        transport_mock = AsyncMock()
        transport_mock.is_closing = lambda: False
        transport_mock.close = lambda: None
        proc._transport = transport_mock
        return proc

    runner = TurnRunner(db_path=db_file, process_launcher=fake_launcher)
    queue = TopicQueue(
        max_concurrent=1,
        turn_runner=runner,
        sink_factory=lambda p, s, sm: InMemoryProgressSink(),
    )

    # Test unbound topic 50
    prompt50 = IngestedPrompt(
        chat_id=-1001,
        thread_id=50,
        user_message_id=20,
        prompt="Execute unbound task",
        files=(),
    )
    await queue.dispatch(prompt50)
    await queue.join(50, chat_id=-1001)

    assert len(spawned_calls) == 1
    assert spawned_calls[0]["kwargs"].get("cwd") == str(home_dir.resolve())

    # Test explicit PROJECT_DIR topic 51
    prompt51 = IngestedPrompt(
        chat_id=-1001,
        thread_id=51,
        user_message_id=21,
        prompt="Execute default task",
        files=(),
    )
    await queue.dispatch(prompt51)
    await queue.join(51, chat_id=-1001)

    assert len(spawned_calls) == 2
    assert spawned_calls[1]["kwargs"].get("cwd") == str(home_dir.resolve())


@pytest.mark.asyncio
async def test_err_turn_bind_01_deleted_bound_directory_fails_closed(
    tmp_path, monkeypatch
):
    """[ERR-TURN-BIND-01]: Externally deleted bound directory fails closed without falling back to PROJECT_DIR or recreating folder."""
    from src import config, db, projects
    from src.turn_runner import TurnRunner, InMemoryProgressSink

    db_file = tmp_path / "test_gateway.db"
    monkeypatch.setattr(config, "DB_PATH", db_file)
    await db.init_db(db_file)

    ws_root = tmp_path / "workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)
    home_dir = ws_root / "default"
    home_dir.mkdir(parents=True, exist_ok=True)
    marketing_dir = ws_root / "marketing"
    # Ensure marketing_dir does NOT exist on disk (deleted externally)
    if marketing_dir.exists():
        marketing_dir.rmdir()

    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_dir)
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    projects.clear_project_cache()

    await db.save_topic(
        chat_id=-1001,
        thread_id=42,
        topic_name="Marketing",
        workspace_path=str(marketing_dir),
    )

    spawned_calls = []

    async def fake_launcher(*cmd, **kwargs):
        spawned_calls.append({"cmd": list(cmd), "kwargs": kwargs})
        proc = AsyncMock()
        proc.pid = 99994
        proc.returncode = 0
        proc.wait = AsyncMock(return_value=0)
        proc.stdout.readline = AsyncMock(return_value=b"")
        proc.stderr.read = AsyncMock(return_value=b"")
        proc._transport = AsyncMock()
        proc._transport.is_closing = lambda: False
        return proc

    runner = TurnRunner(db_path=db_file, process_launcher=fake_launcher)
    captured_sink = InMemoryProgressSink()
    queue = TopicQueue(
        max_concurrent=1,
        turn_runner=runner,
        sink_factory=lambda p, s, sm: captured_sink,
    )

    mock_bot = AsyncMock()
    prompt = IngestedPrompt(
        chat_id=-1001,
        thread_id=42,
        user_message_id=99,
        prompt="Execute marketing task",
        files=(),
        bot=mock_bot,
    )

    await queue.dispatch(prompt)
    await queue.join(42, chat_id=-1001)

    # 1. TurnRunner MUST NOT spawn subprocess / agy
    assert len(spawned_calls) == 0

    # 2. Folder MUST NOT be recreated on disk
    assert not marketing_dir.exists()

    # 3. sink.on_error MUST be called with actionable message naming missing path and suggesting /bind <path> --create or /bind default
    assert len(captured_sink.errors) >= 1
    err_text = captured_sink.errors[0]
    assert "marketing" in err_text
    assert "/bind" in err_text
    assert "--create" in err_text
    assert "/bind default" in err_text

    # 4. Reaction on prompt.user_message_id MUST be cleared (reaction=None or reaction=[])
    assert mock_bot.set_message_reaction.called
    rx_call = mock_bot.set_message_reaction.call_args
    assert rx_call.kwargs.get("reaction") in (None, []) or rx_call.args[2] in (None, [])


@pytest.mark.asyncio
async def test_err_turn_bind_01_file_replaced_bound_directory_fails_closed(
    tmp_path, monkeypatch
):
    """[ERR-TURN-BIND-01]: Bound directory replaced by a regular file fails closed without falling back or recreating folder."""
    from src import config, db, projects
    from src.turn_runner import TurnRunner, InMemoryProgressSink

    db_file = tmp_path / "test_gateway.db"
    monkeypatch.setattr(config, "DB_PATH", db_file)
    await db.init_db(db_file)

    ws_root = tmp_path / "workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)
    home_dir = ws_root / "default"
    home_dir.mkdir(parents=True, exist_ok=True)
    marketing_file = ws_root / "marketing"
    # Replace directory with regular file
    marketing_file.write_text("I am a file, not a directory")

    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_dir)
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    projects.clear_project_cache()

    await db.save_topic(
        chat_id=-1001,
        thread_id=42,
        topic_name="Marketing",
        workspace_path=str(marketing_file),
    )

    spawned_calls = []

    async def fake_launcher(*cmd, **kwargs):
        spawned_calls.append({"cmd": list(cmd), "kwargs": kwargs})
        proc = AsyncMock()
        proc.pid = 99994
        proc.returncode = 0
        proc.wait = AsyncMock(return_value=0)
        proc.stdout.readline = AsyncMock(return_value=b"")
        proc.stderr.read = AsyncMock(return_value=b"")
        proc._transport = AsyncMock()
        proc._transport.is_closing = lambda: False
        return proc

    runner = TurnRunner(db_path=db_file, process_launcher=fake_launcher)
    captured_sink = InMemoryProgressSink()
    queue = TopicQueue(
        max_concurrent=1,
        turn_runner=runner,
        sink_factory=lambda p, s, sm: captured_sink,
    )

    mock_bot = AsyncMock()
    prompt = IngestedPrompt(
        chat_id=-1001,
        thread_id=42,
        user_message_id=99,
        prompt="Execute marketing task",
        files=(),
        bot=mock_bot,
    )

    await queue.dispatch(prompt)
    await queue.join(42, chat_id=-1001)

    # 1. Subprocess MUST NOT be spawned
    assert len(spawned_calls) == 0

    # 2. File MUST NOT be overwritten or turned into directory
    assert marketing_file.is_file()

    # 3. sink.on_error MUST be called
    assert len(captured_sink.errors) >= 1
    err_text = captured_sink.errors[0]
    assert "marketing" in err_text
    assert "/bind" in err_text
    assert "--create" in err_text
    assert "/bind default" in err_text

    # 4. Reaction cleared
    assert mock_bot.set_message_reaction.called


@pytest.mark.asyncio
async def test_err_turn_bind_02_symlink_escape_fails_closed_in_topic_queue(
    tmp_path, monkeypatch
):
    """[ERR-TURN-BIND-02]: TopicQueue fails closed on symlink containment escape, clears reaction, does not crash."""
    from src import config, db, projects
    from src.turn_runner import TurnRunner, InMemoryProgressSink

    db_file = tmp_path / "test_gateway.db"
    monkeypatch.setattr(config, "DB_PATH", db_file)
    await db.init_db(db_file)

    ws_root = tmp_path / "workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)
    home_dir = ws_root / "default"
    home_dir.mkdir(parents=True, exist_ok=True)

    outside_dir = tmp_path / "escaped_outside"
    outside_dir.mkdir(parents=True, exist_ok=True)
    escaped_symlink = ws_root / "escaped_topic"
    escaped_symlink.symlink_to(outside_dir)

    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_dir)
    monkeypatch.setattr(config, "ALLOWED_WORKSPACE_ROOTS", ())
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    projects.clear_project_cache()

    await db.save_topic(
        chat_id=-1001,
        thread_id=42,
        topic_name="Escaped Queue",
        workspace_path=str(escaped_symlink),
    )

    spawned_calls = []

    async def fake_launcher(*cmd, **kwargs):
        spawned_calls.append({"cmd": list(cmd), "kwargs": kwargs})
        proc = AsyncMock()
        proc.pid = 99997
        proc.returncode = 0
        proc.wait = AsyncMock(return_value=0)
        proc.stdout.readline = AsyncMock(return_value=b"")
        proc.stderr.read = AsyncMock(return_value=b"")
        proc._transport = AsyncMock()
        proc._transport.is_closing = lambda: False
        return proc

    runner = TurnRunner(db_path=db_file, process_launcher=fake_launcher)
    captured_sink = InMemoryProgressSink()
    queue = TopicQueue(
        max_concurrent=1,
        turn_runner=runner,
        sink_factory=lambda p, s, sm: captured_sink,
    )

    mock_bot = AsyncMock()
    prompt = IngestedPrompt(
        chat_id=-1001,
        thread_id=42,
        user_message_id=101,
        prompt="Execute escaped turn",
        files=(),
        bot=mock_bot,
    )

    await queue.dispatch(prompt)
    await queue.join(42, chat_id=-1001)

    # 1. agy MUST NOT be spawned
    assert len(spawned_calls) == 0

    # 2. sink.on_error MUST be called
    assert len(captured_sink.errors) >= 1
    assert "escap" in captured_sink.errors[0].lower() or "containment" in captured_sink.errors[0].lower()

    # 3. Reaction on user message MUST be cleared
    assert mock_bot.set_message_reaction.called
    rx_call = mock_bot.set_message_reaction.call_args
    assert rx_call.kwargs.get("reaction") in (None, []) or rx_call.args[2] in (None, [])

    # 4. Queue consumer did not crash and queue is not busy
    assert not queue.is_topic_busy(42, chat_id=-1001)


@pytest.mark.asyncio
async def test_err_turn_bind_02_permission_error_fails_closed_in_topic_queue(
    tmp_path, monkeypatch
):
    """[ERR-TURN-BIND-02]: TopicQueue fails closed on PermissionError, clears reaction, does not crash."""
    from src import config, db, projects
    from src.turn_runner import TurnRunner, InMemoryProgressSink

    db_file = tmp_path / "test_gateway.db"
    monkeypatch.setattr(config, "DB_PATH", db_file)
    await db.init_db(db_file)

    ws_root = tmp_path / "workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)
    home_dir = ws_root / "default"
    home_dir.mkdir(parents=True, exist_ok=True)

    unreadable_dir = ws_root / "unreadable_topic"
    unreadable_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "WORKSPACE_ROOT", ws_root)
    monkeypatch.setattr(config, "PROJECT_DIR", home_dir)
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", False)
    projects.clear_project_cache()

    await db.save_topic(
        chat_id=-1001,
        thread_id=45,
        topic_name="Unreadable Queue",
        workspace_path=str(unreadable_dir),
    )

    orig_access = os.access

    def fake_access(path, mode, *args, **kwargs):
        if str(unreadable_dir) in str(path) and (mode & (os.R_OK | os.X_OK)):
            return False
        return orig_access(path, mode, *args, **kwargs)

    monkeypatch.setattr(os, "access", fake_access)

    spawned_calls = []

    async def fake_launcher(*cmd, **kwargs):
        spawned_calls.append({"cmd": list(cmd), "kwargs": kwargs})
        proc = AsyncMock()
        proc.pid = 99998
        proc.returncode = 0
        proc.wait = AsyncMock(return_value=0)
        proc.stdout.readline = AsyncMock(return_value=b"")
        proc.stderr.read = AsyncMock(return_value=b"")
        proc._transport = AsyncMock()
        proc._transport.is_closing = lambda: False
        return proc

    runner = TurnRunner(db_path=db_file, process_launcher=fake_launcher)
    captured_sink = InMemoryProgressSink()
    queue = TopicQueue(
        max_concurrent=1,
        turn_runner=runner,
        sink_factory=lambda p, s, sm: captured_sink,
    )

    mock_bot = AsyncMock()
    prompt = IngestedPrompt(
        chat_id=-1001,
        thread_id=45,
        user_message_id=102,
        prompt="Execute unreadable turn",
        files=(),
        bot=mock_bot,
    )

    await queue.dispatch(prompt)
    await queue.join(45, chat_id=-1001)

    # 1. agy MUST NOT be spawned
    assert len(spawned_calls) == 0

    # 2. sink.on_error MUST be called
    assert len(captured_sink.errors) >= 1
    assert "permission" in captured_sink.errors[0].lower()

    # 3. Reaction cleared
    assert mock_bot.set_message_reaction.called

    # 4. Queue consumer did not crash
    assert not queue.is_topic_busy(45, chat_id=-1001)





