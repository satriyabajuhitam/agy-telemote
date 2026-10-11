import asyncio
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
    TopicQueueStatus,
    QueuedTurn,
)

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


class TestQueueNotifier:
    """Test fixture implementing QueueNotifier protocol."""

    __test__ = False

    def __init__(self) -> None:
        self.queued_events: list[tuple[int, IngestedPrompt, int, asyncio.Event]] = []
        self.changed_events: list[tuple[int, IngestedPrompt, int, Optional[int], asyncio.Event]] = []
        self.drained_events: list[tuple[int, IngestedPrompt, Optional[int], asyncio.Event]] = []

    async def notify_queued(
        self, thread_id: int, prompt: IngestedPrompt, position: int
    ) -> Optional[int]:
        ev = asyncio.Event()
        self.queued_events.append((thread_id, prompt, position, ev))
        ev.set()
        return 1000 + position

    async def notify_position_changed(
        self, thread_id: int, prompt: IngestedPrompt, new_position: int, status_msg_id: Optional[int]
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
    mock_bot.set_message_reaction = AsyncMock(side_effect=Exception("Network error clearing reaction"))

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



