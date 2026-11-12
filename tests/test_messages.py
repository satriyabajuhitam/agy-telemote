import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import time
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from telegram import (
    Chat,
    Document,
    InlineKeyboardMarkup,
    Message,
    PhotoSize,
    ReactionTypeEmoji,
    Update,
    User,
    Voice,
)
from telegram.error import BadRequest, NetworkError, RetryAfter, TimedOut

from src import bot, config, db, presentation
from src.handlers import messages
from src.intake import IngestedPrompt
from src.presentation import get_retry_delay, safe_edit_message_text, set_reaction
from src.tasks import QueuedTurn, TopicQueue, topic_queue
from src.turn_runner import TurnResult, TurnRunner


@pytest.fixture(autouse=True)
def clean_media_groups():
    messages.intake.album_debouncer.buffers.clear()
    messages.clear_root_guidance_debounce()
    yield
    messages.intake.album_debouncer.buffers.clear()
    messages.clear_root_guidance_debounce()


def _create_mock_update(
    chat_id: int = 777,
    thread_id: int = 10,
    user_id: int = 123,
    media_group_id: str | None = None,
    caption: str | None = None,
    photo_file_ids: list[str] | None = None,
    doc_file_name: str | None = None,
    doc_file_id: str | None = None,
    message_id: int = 1001,
):
    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=user_id)
    update.effective_chat = MagicMock(spec=Chat, id=chat_id)
    update.effective_chat.is_forum = False
    message = MagicMock(spec=Message)
    message.chat = update.effective_chat
    type(message).chat_id = property(lambda self: self.chat.id)
    message.message_id = message_id
    message.message_thread_id = thread_id
    message.forum_topic_created = None
    message.forum_topic_edited = None
    message.forum_topic_closed = None
    message.text = None
    message.voice = None
    message.caption = caption
    message.media_group_id = media_group_id
    message.reply_text = AsyncMock()

    if photo_file_ids:
        photos = []
        for pid in photo_file_ids:
            p = MagicMock(spec=PhotoSize)
            p.file_id = pid
            photos.append(p)
        message.photo = photos
        message.document = None
    elif doc_file_id:
        doc = MagicMock(spec=Document)
        doc.file_id = doc_file_id
        doc.file_name = doc_file_name or "file.bin"
        message.document = doc
        message.photo = None
    else:
        message.photo = None
        message.document = None

    update.message = message
    return update


@pytest.mark.asyncio
async def test_media_group_debouncing_and_aggregation(tmp_db_path, tmp_path, monkeypatch):
    """Verifies that multiple photo updates with identical media_group_id are debounced into one QueueItem."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "media_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)

    # Mock Telegram Bot and get_file -> download_to_drive
    mock_tg_file = MagicMock()
    mock_tg_file.download_to_drive = AsyncMock()
    context = MagicMock()
    context.bot.get_file = AsyncMock(return_value=mock_tg_file)
    status_msg = MagicMock()
    status_msg.message_id = 999
    context.bot.send_message = AsyncMock(return_value=status_msg)

    # 3 updates for the same media group (album)
    u1 = _create_mock_update(
        media_group_id="mg_100",
        caption="Here are bug screenshots",
        photo_file_ids=["p1"],
        message_id=101,
    )
    u2 = _create_mock_update(
        media_group_id="mg_100", caption=None, photo_file_ids=["p2"], message_id=102
    )
    u3 = _create_mock_update(
        media_group_id="mg_100", caption="and server log", photo_file_ids=["p3"], message_id=103
    )

    with patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        # Route the 3 updates
        await messages.message_router(u1, context)
        await messages.message_router(u2, context)
        await messages.message_router(u3, context)

        key = "777:mg_100"
        debouncer = messages.intake.album_debouncer
        assert key in debouncer.buffers
        assert debouncer.buffers[key].captions == [
            "Here are bug screenshots",
            "and server log",
        ]
        assert debouncer.buffers[key].user_message_id == 101

        task = debouncer.buffers[key].timer_task
        assert not task.done()

        # Dispatch should not have been called yet (debouncing)
        mock_dispatch.assert_not_called()

        # Await the debounce task to complete
        await task

        # Now dispatch must be called exactly once
        mock_dispatch.assert_called_once()
        (dispatched_prompt,) = mock_dispatch.call_args[0]
        assert dispatched_prompt.thread_id == 10
        assert isinstance(dispatched_prompt, IngestedPrompt)

        # Check prompt content
        prompt = dispatched_prompt.prompt
        assert "Pengguna mengunggah 3 file ke workspace:" in prompt
        assert "- `photo_p1.jpg`" in prompt
        assert "- `photo_p2.jpg`" in prompt
        assert "- `photo_p3.jpg`" in prompt
        assert "Pesan/Instruksi Pengguna: Here are bug screenshots and server log" in prompt

        # Verify clean up in dictionaries
        assert key not in debouncer.buffers


@pytest.mark.asyncio
async def test_media_group_file_and_caption_deduplication(tmp_db_path, tmp_path, monkeypatch):
    """Verifies that duplicated files and captions in an album are properly deduplicated."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "dedup_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)

    mock_tg_file = MagicMock()
    mock_tg_file.download_to_drive = AsyncMock()
    context = MagicMock()
    context.bot.get_file = AsyncMock(return_value=mock_tg_file)
    context.bot.send_message = AsyncMock(return_value=MagicMock(message_id=888))

    # Send 2 updates with the same photo_id and identical caption
    u1 = _create_mock_update(
        media_group_id="mg_dup", caption="Same caption", photo_file_ids=["same_p"], message_id=201
    )
    u2 = _create_mock_update(
        media_group_id="mg_dup", caption="Same caption", photo_file_ids=["same_p"], message_id=202
    )

    with patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await messages.message_router(u1, context)
        await messages.message_router(u2, context)

        key = "777:mg_dup"
        task = messages.intake.album_debouncer.buffers[key].timer_task
        await task

        mock_dispatch.assert_called_once()
        (dispatched_prompt,) = mock_dispatch.call_args[0]
        prompt = dispatched_prompt.prompt

        # Deduplication must result in 1 file
        assert "Pengguna mengunggah 1 file ke workspace:" in prompt
        assert prompt.count("photo_same_p.jpg") == 1
        # Caption should not be repeated
        assert prompt.count("Same caption") == 1


@pytest.mark.asyncio
async def test_media_group_document_and_photo_mixed(tmp_db_path, tmp_path, monkeypatch):
    """Verifies aggregation of mixed document and photo in the same media group."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "mixed_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)

    mock_tg_file = MagicMock()
    mock_tg_file.download_to_drive = AsyncMock()
    context = MagicMock()
    context.bot.get_file = AsyncMock(return_value=mock_tg_file)
    context.bot.send_message = AsyncMock(return_value=MagicMock(message_id=777))

    u_doc = _create_mock_update(
        media_group_id="mg_mixed",
        doc_file_id="d1",
        doc_file_name="architecture.pdf",
        caption="Dokumen rancangan",
        message_id=301,
    )
    u_photo = _create_mock_update(
        media_group_id="mg_mixed", photo_file_ids=["p_arch"], caption=None, message_id=302
    )

    with patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await messages.message_router(u_doc, context)
        await messages.message_router(u_photo, context)

        key = "777:mg_mixed"
        task = messages.intake.album_debouncer.buffers[key].timer_task
        await task

        mock_dispatch.assert_called_once()
        (dispatched_prompt,) = mock_dispatch.call_args[0]
        prompt = dispatched_prompt.prompt

        assert "Pengguna mengunggah 2 file ke workspace:" in prompt
        assert "- `architecture.pdf`" in prompt
        assert "- `photo_p_arch.jpg`" in prompt
        assert "Pesan/Instruksi Pengguna: Dokumen rancangan" in prompt


@pytest.mark.asyncio
async def test_media_group_path_traversal_blocked(tmp_db_path, tmp_path, monkeypatch):
    """Verifies that malicious path traversal inside media group documents is rejected."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "traversal_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)

    mock_tg_file = MagicMock()
    context = MagicMock()
    context.bot.get_file = AsyncMock(return_value=mock_tg_file)

    u_evil = _create_mock_update(
        media_group_id="mg_evil",
        doc_file_id="evil_id",
        doc_file_name="../../../root_exploit.sh",
        message_id=401,
    )

    with patch.object(Path, "is_relative_to", return_value=False):
        with patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
            await messages.message_router(u_evil, context)
            mock_dispatch.assert_not_called()
            u_evil.message.reply_text.assert_called_once_with("⚠️ Nama file tidak valid.")
            assert "777:mg_evil" not in messages.intake.album_debouncer.buffers


@pytest.mark.asyncio
async def test_cancel_media_groups_and_shutdown(tmp_db_path, tmp_path, monkeypatch):
    """Verifies that intake.shutdown cancels pending debouncing tasks and clears all state."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "cancel_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)

    mock_tg_file = MagicMock()
    mock_tg_file.download_to_drive = AsyncMock()
    context = MagicMock()
    context.bot.get_file = AsyncMock(return_value=mock_tg_file)

    # Spawn 2 media group debouncers
    u1 = _create_mock_update(
        chat_id=111, media_group_id="mg_c1", photo_file_ids=["p1"], message_id=501
    )
    u2 = _create_mock_update(
        chat_id=222, media_group_id="mg_c2", photo_file_ids=["p2"], message_id=502
    )

    await messages.message_router(u1, context)
    await messages.message_router(u2, context)

    debouncer = messages.intake.album_debouncer
    assert "111:mg_c1" in debouncer.buffers
    assert "222:mg_c2" in debouncer.buffers

    await messages.intake.shutdown(timeout=2.0)

    assert len(debouncer.buffers) == 0
    await topic_queue.cancel_all()


@pytest.mark.asyncio
async def test_bot_on_shutdown_cleans_media_groups():
    """Verifies that bot.on_shutdown invokes intake.shutdown."""
    with (
        patch("src.tasks.topic_queue.cancel_all", new=AsyncMock()),
        patch("src.bot.intake.shutdown", new=AsyncMock()) as mock_shutdown,
    ):
        mock_app = MagicMock()
        await bot.on_shutdown(mock_app)
        mock_shutdown.assert_awaited_once_with(timeout=2.0)


@pytest.mark.asyncio
async def test_media_group_queue_execution_preserves_topic_queue_semaphore(
    tmp_db_path, tmp_path, monkeypatch
):
    """Verifies that IngestedPrompt dispatched by on_ingested executes correctly inside TopicQueue."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "exec_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)

    executed_params = {}

    class FakeRunner:
        async def run_turn(self, prompt, session, sink, cwd=None, model=None, **kwargs):
            executed_params["chat_id"] = session.chat_id
            executed_params["thread_id"] = session.thread_id
            executed_params["status_msg_id"] = getattr(sink, "status_msg_id", None)
            executed_params["user_message_id"] = getattr(sink, "user_message_id", None)
            executed_params["prompt"] = prompt
            return TurnResult(None, "ok", [], 0, False)

    custom_queue = TopicQueue(max_concurrent=1, turn_runner=FakeRunner())
    monkeypatch.setattr(messages, "topic_queue", custom_queue)

    mock_bot = MagicMock()
    status_msg = MagicMock(message_id=1234)
    mock_bot.send_message = AsyncMock(return_value=status_msg)

    prompt = IngestedPrompt(
        chat_id=888,
        thread_id=42,
        user_message_id=999,
        prompt="test execution",
        files=(Path("/tmp/a.jpg"), Path("/tmp/b.jpg")),
        bot=mock_bot,
        status_msg_id=1234,
    )
    await messages._on_ingested(prompt)

    await custom_queue.join(42)

    assert executed_params["chat_id"] == 888
    assert executed_params["thread_id"] == 42
    assert executed_params["status_msg_id"] == 1234
    assert executed_params["user_message_id"] == 999
    assert "test execution" in executed_params["prompt"]


@pytest.mark.asyncio
async def test_media_group_download_error_handling(tmp_db_path, tmp_path, monkeypatch):
    """Verifies that an exception during media group file download is handled gracefully."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "err_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)

    mock_tg_file = MagicMock()
    mock_tg_file.download_to_drive = AsyncMock(side_effect=IOError("Disk write failed"))
    context = MagicMock()
    context.bot.get_file = AsyncMock(return_value=mock_tg_file)

    u = _create_mock_update(media_group_id="mg_err", photo_file_ids=["p_err"])

    with patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await messages.message_router(u, context)
        key = "777:mg_err"
        task = messages.intake.album_debouncer.buffers[key].timer_task
        await task
        mock_dispatch.assert_not_called()


@pytest.mark.asyncio
async def test_flush_media_group_missing_key_or_bot():
    """Verifies that flushing a nonexistent key in debouncer exits cleanly."""
    await messages.intake.album_debouncer._flush_buffer("invalid:key")


@pytest.mark.asyncio
async def test_media_group_thread_zero_general(tmp_db_path, tmp_path, monkeypatch):
    """Verifies that media group sent in thread 0 (General) dispatches prompt with thread_id=0."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "general_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)

    mock_tg_file = MagicMock()
    mock_tg_file.download_to_drive = AsyncMock()
    context = MagicMock()
    context.bot.get_file = AsyncMock(return_value=mock_tg_file)
    context.bot.send_message = AsyncMock(return_value=MagicMock(message_id=999))

    u = _create_mock_update(
        chat_id=555, thread_id=0, media_group_id="mg_gen", photo_file_ids=["p_gen"]
    )

    with patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await messages.message_router(u, context)
        key = "555:mg_gen"
        task = messages.intake.album_debouncer.buffers[key].timer_task
        await task

        mock_dispatch.assert_called_once()
        (dispatched_prompt,) = mock_dispatch.call_args[0]
        assert dispatched_prompt.thread_id == 0


@pytest.mark.asyncio
async def test_media_group_whitespace_captions_handling(tmp_db_path, tmp_path, monkeypatch):
    """Verifies that empty strings or whitespace-only captions are ignored when building prompt."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "ws_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)

    mock_tg_file = MagicMock()
    mock_tg_file.download_to_drive = AsyncMock()
    context = MagicMock()
    context.bot.get_file = AsyncMock(return_value=mock_tg_file)
    context.bot.send_message = AsyncMock(return_value=MagicMock(message_id=999))

    u1 = _create_mock_update(media_group_id="mg_ws", caption="   ", photo_file_ids=["p1"])
    u2 = _create_mock_update(media_group_id="mg_ws", caption="", photo_file_ids=["p2"])

    with patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await messages.message_router(u1, context)
        await messages.message_router(u2, context)

        key = "777:mg_ws"
        task = messages.intake.album_debouncer.buffers[key].timer_task
        await task

        mock_dispatch.assert_called_once()
        (dispatched_prompt,) = mock_dispatch.call_args[0]
        # Should not include "Pesan/Instruksi Pengguna:" when all captions were whitespace
        assert "Pesan/Instruksi Pengguna:" not in dispatched_prompt.prompt


@pytest.mark.asyncio
async def test_media_group_late_message_during_flush_not_orphaned(
    tmp_db_path, tmp_path, monkeypatch
):
    """Verifies that an update arriving while _flush_media_group is in its async dispatch phase
    is NOT orphaned and correctly spawns a subsequent debounce/flush task."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "late_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)

    mock_tg_file = MagicMock()
    mock_tg_file.download_to_drive = AsyncMock()
    context = MagicMock()
    context.bot.get_file = AsyncMock(return_value=mock_tg_file)

    u1 = _create_mock_update(media_group_id="mg_late", photo_file_ids=["p1"], message_id=601)
    u2 = _create_mock_update(media_group_id="mg_late", photo_file_ids=["p2"], message_id=602)

    called = False

    async def delayed_dispatch(prompt):
        nonlocal called
        if not called:
            called = True
            await messages.message_router(u2, context)

    with patch("src.tasks.topic_queue.dispatch", side_effect=delayed_dispatch) as mock_dispatch:
        await messages.message_router(u1, context)
        key = "777:mg_late"
        debouncer = messages.intake.album_debouncer
        task1 = debouncer.buffers[key].timer_task
        await task1

        # Because u2 arrived while task1 was flushing, u2 must have spawned task2
        assert key in debouncer.buffers
        task2 = debouncer.buffers[key].timer_task
        assert task2 is not task1
        await task2

        # Both turns must have been successfully dispatched
        assert mock_dispatch.call_count == 2
        # Cleaned up
        assert key not in debouncer.buffers


@pytest.mark.asyncio
async def test_media_group_duplicate_filename_disambiguation(tmp_db_path, tmp_path, monkeypatch):
    """Verifies that multiple documents in an album sharing identical filenames do not overwrite each other."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "dup_file_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)

    downloaded_paths = []

    async def fake_download(custom_path=None):
        p = Path(custom_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"non-empty")
        downloaded_paths.append(p)

    mock_tg_file1 = MagicMock()
    mock_tg_file1.download_to_drive = AsyncMock(side_effect=fake_download)
    mock_tg_file2 = MagicMock()
    mock_tg_file2.download_to_drive = AsyncMock(side_effect=fake_download)

    context = MagicMock()
    context.bot.get_file = AsyncMock(side_effect=[mock_tg_file1, mock_tg_file2])
    context.bot.send_message = AsyncMock(return_value=MagicMock(message_id=999))

    u1 = _create_mock_update(
        media_group_id="mg_dupnames", doc_file_id="id_alpha", doc_file_name="report.pdf"
    )
    u2 = _create_mock_update(
        media_group_id="mg_dupnames", doc_file_id="id_beta", doc_file_name="report.pdf"
    )

    with patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await messages.message_router(u1, context)
        await messages.message_router(u2, context)

        key = "777:mg_dupnames"
        task = messages.intake.album_debouncer.buffers[key].timer_task
        await task

        mock_dispatch.assert_called_once()
        (dispatched_prompt,) = mock_dispatch.call_args[0]
        prompt = dispatched_prompt.prompt

        # Must report 2 files
        assert "Pengguna mengunggah 2 file ke workspace:" in prompt
        assert "report.pdf" in prompt
        assert "report_id_beta.pdf" in prompt
        # Both files physically created and distinct
        assert len(downloaded_paths) == 2
        assert downloaded_paths[0] != downloaded_paths[1]
        assert downloaded_paths[0].exists()
        assert downloaded_paths[1].exists()


@pytest.mark.asyncio
async def test_media_group_slow_download_aggregated_cleanly(tmp_db_path, tmp_path, monkeypatch):
    """Verifies that an in-flight download taking > 0.6s extends debounce and aggregates cleanly."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "slow_dl_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)

    dl_event = asyncio.Event()

    async def slow_download(custom_path=None):
        await dl_event.wait()

    mock_fast_file = MagicMock()
    mock_fast_file.download_to_drive = AsyncMock()

    mock_slow_file = MagicMock()
    mock_slow_file.download_to_drive = AsyncMock(side_effect=slow_download)

    context = MagicMock()
    context.bot.get_file = AsyncMock(side_effect=[mock_fast_file, mock_slow_file])
    context.bot.send_message = AsyncMock(return_value=MagicMock(message_id=999))

    u1 = _create_mock_update(media_group_id="mg_slow", photo_file_ids=["fast_p"])
    u2 = _create_mock_update(media_group_id="mg_slow", photo_file_ids=["slow_p"])

    with patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        # u1 arrives and finishes download instantly
        await messages.message_router(u1, context)
        key = "777:mg_slow"
        debouncer = messages.intake.album_debouncer

        # Launch u2 whose download is suspended on dl_event
        u2_task = asyncio.create_task(messages.message_router(u2, context))
        await asyncio.sleep(0.01)

        # Allow some time: flush task wakes up after 0.6s, but sees pending > 0
        await asyncio.sleep(0.7)
        # Should still be waiting because pending download is active
        mock_dispatch.assert_not_called()
        assert not debouncer.buffers[key].timer_task.done()

        # Release slow download
        dl_event.set()
        await u2_task
        await debouncer.buffers[key].timer_task

        mock_dispatch.assert_called_once()
        (dispatched_prompt,) = mock_dispatch.call_args[0]
        # Both photos are aggregated into one turn!
        assert "Pengguna mengunggah 2 file ke workspace:" in dispatched_prompt.prompt
        assert "photo_fast_p.jpg" in dispatched_prompt.prompt
        assert "photo_slow_p.jpg" in dispatched_prompt.prompt


@pytest.mark.asyncio
async def test_process_agent_prompt_workspace_custom_vs_default(tmp_path, monkeypatch):
    """Verifies that TopicQueue respects custom workspace_path if valid directory within PROJECT_DIR,
    and falls back to config.PROJECT_DIR when missing, invalid, or external."""
    default_dir = tmp_path / "default_proj"
    default_dir.mkdir(parents=True, exist_ok=True)
    custom_dir = default_dir / "custom_proj"
    custom_dir.mkdir(parents=True, exist_ok=True)
    external_dir = tmp_path / "external_proj"
    external_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", default_dir)
    monkeypatch.setattr(config, "GATEWAY_DIR", default_dir / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", default_dir / ".gateway" / "uploads")
    monkeypatch.setattr(config, "LOCK_SINGLE_PROJECT", True)

    recorded_cwds = []

    async def fake_run_turn(self, prompt, session, sink, cwd=None, model=None, **kwargs):
        recorded_cwds.append(cwd)
        return TurnResult(
            conversation_id="conv-1",
            final_text="Done",
            artifacts=[],
            last_synced_step_index=0,
            is_error=False,
        )

    monkeypatch.setattr(TurnRunner, "run_turn", fake_run_turn)

    mock_bot = MagicMock()
    mock_bot.bot = mock_bot
    mock_bot.send_message = AsyncMock(return_value=MagicMock(message_id=1))
    mock_bot.send_chat_action = AsyncMock()
    mock_bot.delete_message = AsyncMock()

    queue = TopicQueue()

    # 1. Custom directory within PROJECT_DIR exists -> uses custom
    prompt1 = IngestedPrompt(
        chat_id=1, thread_id=1, user_message_id=None, prompt="hello", files=(), bot=mock_bot
    )
    with patch("src.db.get_topic", new=AsyncMock(return_value={"workspace_path": str(custom_dir)})):
        await queue._execute_turn(QueuedTurn(prompt=prompt1, enqueued_at=0))
    assert recorded_cwds[-1] == str(custom_dir)

    # 2. External directory outside PROJECT_DIR -> fallback to PROJECT_DIR
    prompt_ext = IngestedPrompt(
        chat_id=1, thread_id=1, user_message_id=None, prompt="hello", files=(), bot=mock_bot
    )
    with patch(
        "src.db.get_topic", new=AsyncMock(return_value={"workspace_path": str(external_dir)})
    ):
        await queue._execute_turn(QueuedTurn(prompt=prompt_ext, enqueued_at=0))
    assert recorded_cwds[-1] == str(default_dir)

    # 3. Invalid directory -> fallback to PROJECT_DIR
    prompt2 = IngestedPrompt(
        chat_id=1, thread_id=1, user_message_id=None, prompt="hello", files=(), bot=mock_bot
    )
    with patch(
        "src.db.get_topic",
        new=AsyncMock(return_value={"workspace_path": "/nonexistent/invalid/dir"}),
    ):
        await queue._execute_turn(QueuedTurn(prompt=prompt2, enqueued_at=0))
    assert recorded_cwds[-1] == str(default_dir)

    # 4. None topic -> fallback to PROJECT_DIR
    prompt3 = IngestedPrompt(
        chat_id=1, thread_id=1, user_message_id=None, prompt="hello", files=(), bot=mock_bot
    )
    with patch("src.db.get_topic", new=AsyncMock(return_value=None)):
        await queue._execute_turn(QueuedTurn(prompt=prompt3, enqueued_at=0))
    assert recorded_cwds[-1] == str(default_dir)


@pytest.mark.asyncio
async def test_flush_media_group_empty_files_and_captions_noop():
    """Verifies that flushing a buffer with zero files and zero captions returns early without enqueuing."""
    mock_bot = MagicMock()
    mock_bot.send_message = AsyncMock()

    key = "999:mg_empty"
    debouncer = messages.intake.album_debouncer
    from src.intake import _MediaGroupBuffer

    debouncer.buffers[key] = _MediaGroupBuffer(
        chat_id=999, thread_id=1, user_message_id=10, bot=mock_bot
    )

    with patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await debouncer._flush_buffer(key)

        mock_bot.send_message.assert_not_called()
        mock_dispatch.assert_not_called()
        assert key not in debouncer.buffers


@pytest.mark.asyncio
async def test_single_document_filename_collision_disambiguation(
    tmp_db_path, tmp_path, monkeypatch
):
    """Verifies that a single document upload with existing filename on disk is disambiguated."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "single_doc_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)

    # Pre-create "readme.txt" in uploads
    uploads = mock_proj / ".gateway" / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    existing_file = uploads / "readme.txt"
    existing_file.write_text("Original content", encoding="utf-8")

    mock_tg_file = MagicMock()
    mock_tg_file.download_to_drive = AsyncMock()
    context = MagicMock()
    context.bot.get_file = AsyncMock(return_value=mock_tg_file)
    context.bot.send_message = AsyncMock(return_value=MagicMock(message_id=999))

    u = _create_mock_update(
        media_group_id=None, doc_file_id="id_12345678", doc_file_name="readme.txt"
    )

    with patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await messages.message_router(u, context)
        mock_dispatch.assert_called_once()
        (dispatched_prompt,) = mock_dispatch.call_args[0]
        # Must disambiguate to readme_id_12345.txt
        assert "readme_id_12345.txt" in dispatched_prompt.prompt


@pytest.mark.asyncio
async def test_set_reaction_variants_and_error_suppression():
    """Verifies set_reaction sets emoji ⚡, clears with None/empty, and suppresses API exceptions."""
    mock_bot = AsyncMock()

    # 1. Set emoji ⚡
    await set_reaction(mock_bot, chat_id=123, message_id=456, emoji="⚡")
    mock_bot.set_message_reaction.assert_called_once()
    call_args = mock_bot.set_message_reaction.call_args[1]
    assert call_args["chat_id"] == 123
    assert call_args["message_id"] == 456
    assert len(call_args["reaction"]) == 1
    assert isinstance(call_args["reaction"][0], ReactionTypeEmoji)
    assert call_args["reaction"][0].emoji == "⚡"

    # 2. Clear reaction with None
    mock_bot.reset_mock()
    await set_reaction(mock_bot, chat_id=123, message_id=456, emoji=None)
    mock_bot.set_message_reaction.assert_called_once_with(chat_id=123, message_id=456, reaction=[])

    # 3. Clear reaction with empty string
    mock_bot.reset_mock()
    await set_reaction(mock_bot, chat_id=123, message_id=456, emoji="")
    mock_bot.set_message_reaction.assert_called_once_with(chat_id=123, message_id=456, reaction=[])

    # 4. Exception suppression (e.g. reactions disabled in forum topics)
    mock_bot.reset_mock()
    mock_bot.set_message_reaction.side_effect = BadRequest("REACTION_INVALID")
    # Must not raise
    await set_reaction(mock_bot, chat_id=123, message_id=456, emoji="⚡")

    # 5. Missing bot or message_id does nothing
    mock_bot.reset_mock()
    await set_reaction(None, chat_id=123, message_id=456, emoji="⚡")
    await set_reaction(mock_bot, chat_id=123, message_id=None, emoji="⚡")
    mock_bot.set_message_reaction.assert_not_called()


def test_get_retry_delay_handling():
    """Verifies get_retry_delay extracts seconds as float from int, float, and timedelta."""
    # 1. Native PTB RetryAfter with int
    err_int = RetryAfter(5)
    delay_int = get_retry_delay(err_int)
    assert delay_int == 5.0
    assert isinstance(delay_int, float)

    # 2. Mock RetryAfter with float
    err_float = MagicMock(spec=RetryAfter)
    err_float.retry_after = 3.75
    delay_float = get_retry_delay(err_float)
    assert delay_float == 3.75
    assert isinstance(delay_float, float)

    # 3. Mock RetryAfter with timedelta
    err_td = MagicMock(spec=RetryAfter)
    err_td.retry_after = timedelta(seconds=12, microseconds=500000)
    delay_td = get_retry_delay(err_td)
    assert delay_td == 12.5
    assert isinstance(delay_td, float)

    # 4. Fallback on invalid/missing attribute
    err_invalid = MagicMock(spec=RetryAfter)
    err_invalid.retry_after = "invalid"
    assert get_retry_delay(err_invalid) == 1.0


@pytest.mark.asyncio
async def test_streaming_status_edit_message_not_modified(monkeypatch):
    """Verifies streaming status edit suppresses 'message is not modified' cleanly."""

    async def fake_run_turn(self, prompt, session, sink, **kwargs):
        await sink.on_status("Checking")
        return TurnResult(
            conversation_id="conv-1",
            final_text="Done",
            artifacts=[],
            last_synced_step_index=0,
            is_error=False,
        )

    monkeypatch.setattr(TurnRunner, "run_turn", fake_run_turn)

    mock_bot = MagicMock()
    mock_bot.bot = mock_bot
    mock_bot.send_message = AsyncMock(return_value=MagicMock(message_id=99))
    mock_bot.send_chat_action = AsyncMock()
    mock_bot.delete_message = AsyncMock()
    mock_bot.set_message_reaction = AsyncMock()
    # bot.edit_message_text raises "message is not modified"
    mock_bot.edit_message_text = AsyncMock(
        side_effect=BadRequest("Bad Request: message is not modified")
    )

    # Must complete cleanly without raising
    queue = TopicQueue()
    prompt = IngestedPrompt(
        chat_id=100,
        thread_id=1,
        user_message_id=50,
        prompt="test prompt",
        files=(),
        bot=mock_bot,
        status_msg_id=99,
    )
    await queue._execute_turn(QueuedTurn(prompt=prompt, enqueued_at=0, status_msg_id=99))

    # Verify edit_message_text was called
    mock_bot.edit_message_text.assert_called_once()

    # Also test safe_edit_message_text directly
    mock_bot.reset_mock()
    mock_bot.edit_message_text.side_effect = BadRequest("message is not modified")
    await safe_edit_message_text(mock_bot, 100, 99, "status text")
    # Clean return, no second attempt
    mock_bot.edit_message_text.assert_called_once()


@pytest.mark.asyncio
async def test_streaming_status_edit_retry_after_and_sleep(monkeypatch):
    """Verifies streaming status edit extracts RetryAfter delay and sleeps."""

    async def fake_run_turn(self, prompt, session, sink, **kwargs):
        await sink.on_status("Working")
        return TurnResult(
            conversation_id="conv-1",
            final_text="Done",
            artifacts=[],
            last_synced_step_index=0,
            is_error=False,
        )

    monkeypatch.setattr(TurnRunner, "run_turn", fake_run_turn)

    mock_bot = MagicMock()
    mock_bot.bot = mock_bot
    mock_bot.send_message = AsyncMock(return_value=MagicMock(message_id=99))
    mock_bot.send_chat_action = AsyncMock()
    mock_bot.delete_message = AsyncMock()
    mock_bot.set_message_reaction = AsyncMock()

    # Raising RetryAfter with timedelta
    class CustomRetryAfter(RetryAfter):
        @property
        def retry_after(self):
            return timedelta(seconds=2, microseconds=500000)

    retry_exc = CustomRetryAfter(2)
    mock_bot.edit_message_text = AsyncMock(side_effect=retry_exc)

    with patch("asyncio.sleep", new=AsyncMock()) as mock_sleep:
        queue = TopicQueue()
        prompt = IngestedPrompt(
            chat_id=100,
            thread_id=1,
            user_message_id=50,
            prompt="test prompt",
            files=(),
            bot=mock_bot,
            status_msg_id=99,
        )
        await queue._execute_turn(QueuedTurn(prompt=prompt, enqueued_at=0, status_msg_id=99))

        mock_sleep.assert_called_with(2.5)

    # Also test safe_edit_message_text with RetryAfter
    mock_bot.reset_mock()
    retry_exc_int = RetryAfter(3)
    mock_bot.edit_message_text.side_effect = retry_exc_int
    with patch("asyncio.sleep", new=AsyncMock()) as mock_sleep:
        await safe_edit_message_text(mock_bot, 100, 99, "new text")
        mock_sleep.assert_called_with(3.0)


@pytest.mark.asyncio
async def test_complete_flow_reactions_initial_and_completion(tmp_db_path, tmp_path, monkeypatch):
    """Verifies full flow: incoming message immediately triggers ⚡, agent completion triggers 👍."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "flow_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)

    async def fake_run_turn(self, prompt, session, sink, **kwargs):
        await sink.on_complete("Done successfully!", artifacts=[])
        return TurnResult(
            conversation_id="conv-1",
            final_text="Done successfully!",
            artifacts=[],
            last_synced_step_index=0,
            is_error=False,
        )

    monkeypatch.setattr(TurnRunner, "run_turn", fake_run_turn)

    mock_bot = AsyncMock()
    context = MagicMock()
    context.bot = mock_bot
    status_msg = MagicMock(message_id=888)
    mock_bot.send_message = AsyncMock(return_value=status_msg)
    mock_bot.send_chat_action = AsyncMock()
    mock_bot.delete_message = AsyncMock()
    mock_bot.set_message_reaction = AsyncMock()

    u = _create_mock_update(message_id=555)
    u.message.text = "Hello agent"

    with patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await messages.message_router(u, context)

        # 1. Immediate ⚡ reaction triggered on router entry
        mock_bot.set_message_reaction.assert_called_once()
        first_call = mock_bot.set_message_reaction.call_args[1]
        assert first_call["chat_id"] == 777
        assert first_call["message_id"] == 555
        assert first_call["reaction"][0].emoji == "⚡"

        # 2. Execute the dispatched task via TopicQueue
        mock_dispatch.assert_called_once()
        (dispatched_prompt,) = mock_dispatch.call_args[0]

        mock_bot.reset_mock()
        queue = TopicQueue(max_concurrent=1)
        await queue._execute_turn(QueuedTurn(prompt=dispatched_prompt, enqueued_at=0))

        # 3. Final completion triggers 👍 reaction
        mock_bot.set_message_reaction.assert_called_once()
        second_call = mock_bot.set_message_reaction.call_args[1]
        assert second_call["chat_id"] == 777
        assert second_call["message_id"] == 555
        assert second_call["reaction"][0].emoji == "👍"


@pytest.mark.asyncio
async def test_agent_prompt_cancellation_and_error_clears_reaction(monkeypatch):
    """Verifies that cancellation or exception during prompt execution clears reaction."""

    # 1. Cancellation clears reaction
    async def cancel_turn(self, *args, **kwargs):
        raise asyncio.CancelledError()

    monkeypatch.setattr(TurnRunner, "run_turn", cancel_turn)

    mock_bot = AsyncMock()
    mock_bot.bot = mock_bot
    mock_bot.send_message = AsyncMock()
    mock_bot.send_chat_action = AsyncMock()
    mock_bot.delete_message = AsyncMock()
    mock_bot.set_message_reaction = AsyncMock()

    queue = TopicQueue()
    prompt = IngestedPrompt(
        chat_id=100, thread_id=1, user_message_id=777, prompt="test", files=(), bot=mock_bot
    )

    with pytest.raises(asyncio.CancelledError):
        await queue._execute_turn(QueuedTurn(prompt=prompt, enqueued_at=0))

    mock_bot.set_message_reaction.assert_called_once_with(chat_id=100, message_id=777, reaction=[])

    # 2. General exception clears reaction
    async def error_turn(self, *args, **kwargs):
        raise RuntimeError("Agent crashed")

    monkeypatch.setattr(TurnRunner, "run_turn", error_turn)
    mock_bot.reset_mock()

    with pytest.raises(RuntimeError):
        await queue._execute_turn(QueuedTurn(prompt=prompt, enqueued_at=0))

    mock_bot.set_message_reaction.assert_called_once_with(chat_id=100, message_id=777, reaction=[])

    # 3. TurnResult with is_error=True clears reaction
    async def error_result_turn(self, *args, **kwargs):
        return TurnResult(
            conversation_id=None,
            final_text="Execution failed",
            artifacts=[],
            last_synced_step_index=0,
            is_error=True,
        )

    monkeypatch.setattr(TurnRunner, "run_turn", error_result_turn)
    mock_bot.reset_mock()

    await queue._execute_turn(QueuedTurn(prompt=prompt, enqueued_at=0))

    mock_bot.set_message_reaction.assert_called_once_with(chat_id=100, message_id=777, reaction=[])


@pytest.mark.asyncio
async def test_process_agent_prompt_delivers_milestones_and_deduplicates(monkeypatch):
    """Verifies incremental milestone delivery, status msg deletion, and CRLF deduplication in final."""

    async def fake_run_turn(self, prompt, session, sink, **kwargs):
        await sink.on_status("Reviewing code")
        await sink.on_milestone("Analysis completed cleanly.")
        await sink.on_milestone("Unit tests added.")
        await sink.on_complete("All changes verified.", artifacts=[])
        return TurnResult(
            conversation_id="conv-1",
            final_text="All changes verified.",
            artifacts=[],
            last_synced_step_index=2,
            is_error=False,
        )

    monkeypatch.setattr(TurnRunner, "run_turn", fake_run_turn)

    mock_bot = AsyncMock()
    mock_bot.bot = mock_bot
    status_msg = MagicMock(message_id=999)
    mock_bot.send_message = AsyncMock(return_value=status_msg)
    mock_bot.delete_message = AsyncMock()
    mock_bot.set_message_reaction = AsyncMock()

    sent_long_messages = []

    async def fake_send_long(bot, chat_id, thread_id, text):
        sent_long_messages.append(text)

    monkeypatch.setattr(presentation, "deliver_text", fake_send_long)

    queue = TopicQueue()
    prompt = IngestedPrompt(
        chat_id=100,
        thread_id=1,
        user_message_id=777,
        prompt="run analysis",
        files=(),
        bot=mock_bot,
    )
    await queue._execute_turn(QueuedTurn(prompt=prompt, enqueued_at=0))

    # 1. Action created status message, and milestone deleted it
    mock_bot.delete_message.assert_awaited()
    # 2. Milestones and deduplicated final message were sent in order
    assert len(sent_long_messages) == 3
    assert sent_long_messages[0] == "Analysis completed cleanly."
    assert sent_long_messages[1] == "Unit tests added."
    assert sent_long_messages[2] == "All changes verified."
    # 3. Successful completion reaction set
    mock_bot.set_message_reaction.assert_called_once_with(
        chat_id=100, message_id=777, reaction=[ReactionTypeEmoji("👍")]
    )


@pytest.mark.asyncio
async def test_process_agent_prompt_milestones_fully_delivered_no_duplicate_finish_msg(monkeypatch):
    """Verifies that if all content was delivered via milestones, no duplicate 'Beres' message is sent."""

    async def fake_run_turn(self, prompt, session, sink, **kwargs):
        await sink.on_milestone("Everything is complete.")
        await sink.on_complete("", artifacts=[])
        return TurnResult(
            conversation_id="conv-1",
            final_text="",
            artifacts=[],
            last_synced_step_index=1,
            is_error=False,
        )

    monkeypatch.setattr(TurnRunner, "run_turn", fake_run_turn)

    mock_bot = AsyncMock()
    mock_bot.bot = mock_bot
    mock_bot.send_message = AsyncMock()
    mock_bot.delete_message = AsyncMock()
    mock_bot.set_message_reaction = AsyncMock()

    sent_long_messages = []

    async def fake_send_long(bot, chat_id, thread_id, text):
        sent_long_messages.append(text)

    monkeypatch.setattr(presentation, "deliver_text", fake_send_long)

    queue = TopicQueue()
    prompt = IngestedPrompt(
        chat_id=100,
        thread_id=1,
        user_message_id=777,
        prompt="task",
        files=(),
        bot=mock_bot,
    )
    await queue._execute_turn(QueuedTurn(prompt=prompt, enqueued_at=0))

    assert len(sent_long_messages) == 1
    assert sent_long_messages[0] == "Everything is complete."
    # No duplicate message sent
    mock_bot.send_message.assert_not_called()
    mock_bot.set_message_reaction.assert_called_once_with(
        chat_id=100, message_id=777, reaction=[ReactionTypeEmoji("👍")]
    )


@pytest.mark.asyncio
async def test_process_agent_prompt_milestone_network_error_resilience(monkeypatch):
    """Verifies that network error when delivering milestone does not cancel stream and final preserves text."""

    async def fake_run_turn(self, prompt, session, sink, **kwargs):
        await sink.on_milestone("Flaky milestone")
        await sink.on_complete("Flaky milestone\n\nFinal wrap up", artifacts=[])
        return TurnResult(
            conversation_id="conv-1",
            final_text="Flaky milestone\n\nFinal wrap up",
            artifacts=[],
            last_synced_step_index=1,
            is_error=False,
        )

    monkeypatch.setattr(TurnRunner, "run_turn", fake_run_turn)

    mock_bot = AsyncMock()
    mock_bot.bot = mock_bot
    mock_bot.delete_message = AsyncMock()
    mock_bot.set_message_reaction = AsyncMock()

    call_count = 0
    delivered_texts = []

    async def flaky_send_long(bot, chat_id, thread_id, text):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise Exception("Telegram Connection Reset")
        delivered_texts.append(text)

    monkeypatch.setattr(presentation, "deliver_text", flaky_send_long)

    queue = TopicQueue()
    prompt = IngestedPrompt(
        chat_id=100,
        thread_id=1,
        user_message_id=777,
        prompt="task",
        files=(),
        bot=mock_bot,
    )
    await queue._execute_turn(QueuedTurn(prompt=prompt, enqueued_at=0))

    # Since first milestone failed, it wasn't recorded as delivered,
    # so the final response was NOT stripped and delivered full content!
    assert len(delivered_texts) == 1
    assert delivered_texts[0] == "Flaky milestone\n\nFinal wrap up"
    mock_bot.set_message_reaction.assert_called_once_with(
        chat_id=100, message_id=777, reaction=[ReactionTypeEmoji("👍")]
    )


@pytest.mark.asyncio
async def test_process_agent_prompt_consumes_turn_result_and_logs(monkeypatch):
    """Verifies that TopicQueue._execute_turn consumes TurnResult from runner.run_turn and logs completion."""
    mock_result = TurnResult(
        conversation_id="conv-xyz-123",
        final_text="All done cleanly",
        artifacts=["art1.png"],
        last_synced_step_index=42,
        is_error=False,
    )

    async def fake_run_turn(self, prompt, session, sink, cwd=None, model=None, **kwargs):
        await sink.on_complete(mock_result.final_text, mock_result.artifacts)
        return mock_result

    monkeypatch.setattr(TurnRunner, "run_turn", fake_run_turn)

    mock_bot = AsyncMock()
    mock_bot.bot = mock_bot
    mock_bot.delete_message = AsyncMock()
    mock_bot.set_message_reaction = AsyncMock()

    queue = TopicQueue()
    prompt = IngestedPrompt(
        chat_id=100,
        thread_id=5,
        user_message_id=999,
        prompt="task",
        files=(),
        bot=mock_bot,
    )

    with (
        patch("src.tasks.logger.info") as mock_info,
        patch("src.db.get_topic", new=AsyncMock(return_value={"conversation_id": "conv-xyz-123"})),
    ):
        await queue._execute_turn(QueuedTurn(prompt=prompt, enqueued_at=0))

        log_calls = [c.args for c in mock_info.call_args_list]
        completion_logged = any(
            (arg[0] % arg[1:] if len(arg) > 1 and "%" in arg[0] else str(arg))
            and "Turn completed for thread 5"
            in (arg[0] % arg[1:] if len(arg) > 1 and "%" in arg[0] else str(arg))
            and "conversation_id=conv-xyz-123"
            in (arg[0] % arg[1:] if len(arg) > 1 and "%" in arg[0] else str(arg))
            and "last_synced_step_index=42"
            in (arg[0] % arg[1:] if len(arg) > 1 and "%" in arg[0] else str(arg))
            for arg in log_calls
        )
        assert completion_logged, f"Expected completion log not found in {log_calls}"

    mock_bot.set_message_reaction.assert_called_once_with(
        chat_id=100, message_id=999, reaction=[ReactionTypeEmoji("👍")]
    )


@pytest.mark.asyncio
async def test_process_agent_prompt_deduplication_substring_match(monkeypatch):
    """Verifies that non-prefix milestone matches (substrings) are also deduplicated cleanly."""

    async def fake_run_turn(self, prompt, session, sink, **kwargs):
        await sink.on_milestone("Part B")
        await sink.on_complete("Part A\nPart C", artifacts=[])
        return TurnResult(
            conversation_id="conv-1",
            final_text="Part A\nPart C",
            artifacts=[],
            last_synced_step_index=1,
            is_error=False,
        )

    monkeypatch.setattr(TurnRunner, "run_turn", fake_run_turn)

    mock_bot = AsyncMock()
    mock_bot.bot = mock_bot
    mock_bot.delete_message = AsyncMock()
    mock_bot.set_message_reaction = AsyncMock()

    sent_long_messages = []

    async def fake_send_long(bot, chat_id, thread_id, text):
        sent_long_messages.append(text)

    monkeypatch.setattr(presentation, "deliver_text", fake_send_long)

    queue = TopicQueue()
    prompt = IngestedPrompt(
        chat_id=100,
        thread_id=1,
        user_message_id=None,
        prompt="task",
        files=(),
        bot=mock_bot,
    )
    await queue._execute_turn(QueuedTurn(prompt=prompt, enqueued_at=0))

    assert len(sent_long_messages) == 2
    assert sent_long_messages[0] == "Part B"
    assert "Part B" not in sent_long_messages[1]
    assert "Part A" in sent_long_messages[1]
    assert "Part C" in sent_long_messages[1]


@pytest.mark.asyncio
async def test_process_agent_prompt_deduplication_normalizes_excess_newlines(monkeypatch):
    """Verifies that removing a milestone from the middle collapses 3+ newlines into a clean paragraph separator."""

    async def fake_run_turn(self, prompt, session, sink, **kwargs):
        await sink.on_milestone("Middle Section")
        await sink.on_complete("Top Section\n\nBottom Section", artifacts=[])
        return TurnResult(
            conversation_id="conv-1",
            final_text="Top Section\n\nBottom Section",
            artifacts=[],
            last_synced_step_index=1,
            is_error=False,
        )

    monkeypatch.setattr(TurnRunner, "run_turn", fake_run_turn)

    mock_bot = AsyncMock()
    mock_bot.bot = mock_bot
    mock_bot.delete_message = AsyncMock()
    mock_bot.set_message_reaction = AsyncMock()

    sent_long_messages = []

    async def fake_send_long(bot, chat_id, thread_id, text):
        sent_long_messages.append(text)

    monkeypatch.setattr(presentation, "deliver_text", fake_send_long)

    queue = TopicQueue()
    prompt = IngestedPrompt(
        chat_id=100,
        thread_id=1,
        user_message_id=None,
        prompt="task",
        files=(),
        bot=mock_bot,
    )
    await queue._execute_turn(QueuedTurn(prompt=prompt, enqueued_at=0))

    assert len(sent_long_messages) == 2
    assert sent_long_messages[0] == "Middle Section"
    # Triple newlines must be normalized to double newlines (\n\n)
    assert sent_long_messages[1] == "Top Section\n\nBottom Section"


@pytest.mark.asyncio
async def test_message_router_resilient_to_initial_status_failure(tmp_db_path, monkeypatch):
    """Verifies that if context.bot.send_message raises NetworkError on initial status, the prompt is still dispatched."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update = _create_mock_update(user_id=123, thread_id=10, chat_id=777)
    update.message.text = "Tolong perbaiki bug ini"

    context = MagicMock()
    context.bot = AsyncMock()
    # Simulate network failure on send_message
    context.bot.send_message.side_effect = NetworkError("httpx.ConnectTimeout:")

    with patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        # Should not raise exception
        await messages.message_router(update, context)
        mock_dispatch.assert_called_once()


@pytest.mark.asyncio
async def test_message_router_voice_note_transcription(tmp_db_path, tmp_path, monkeypatch):
    """Verifies that a voice note sent to message_router is transcribed and enqueued with ⚡ reaction."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "voice_router_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)
    monkeypatch.setattr(config, "ENABLE_VOICE", True)

    mock_voice = MagicMock()
    mock_voice.file_id = "v_12345"

    u = _create_mock_update(message_id=701)
    u.message.voice = mock_voice
    u.message.reply_text = AsyncMock(return_value=MagicMock(message_id=702))

    mock_tg_file = MagicMock()
    mock_tg_file.download_to_drive = AsyncMock()
    context = MagicMock()
    context.bot.get_file = AsyncMock(return_value=mock_tg_file)
    context.bot.send_message = AsyncMock(return_value=MagicMock(message_id=703))
    context.bot.set_message_reaction = AsyncMock()

    with (
        patch("src.stt.transcribe_audio", return_value="Halo tolong bantu saya"),
        patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch,
    ):
        await messages.message_router(u, context)

        mock_dispatch.assert_called_once()
        (dispatched_prompt,) = mock_dispatch.call_args[0]
        assert dispatched_prompt.prompt.endswith("Halo tolong bantu saya")
        assert (
            '<context source="telegram" sender="unknown" chat_type="private" '
            'topic="Topic-10" message_id="701" />'
        ) in dispatched_prompt.prompt
        context.bot.set_message_reaction.assert_called_once()
        reaction_args = context.bot.set_message_reaction.call_args[1]
        assert reaction_args["reaction"][0].emoji == "⚡"


@pytest.mark.asyncio
async def test_message_router_real_telegram_message_success(tmp_db_path, tmp_path, monkeypatch):
    """Verifies that message_router handles genuine, frozen telegram.Message instances without AttributeError."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "real_msg_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)

    chat = Chat(id=777, type="supergroup")
    user = User(id=123, first_name="Developer", is_bot=False)
    real_msg = Message(
        message_id=42,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=user,
        text="Fix the telemetry pipeline",
    )
    update = Update(update_id=1, message=real_msg)

    context = MagicMock()
    context.bot.set_message_reaction = AsyncMock()

    with patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await messages.message_router(update, context)

        # Ensure reaction was sent
        context.bot.set_message_reaction.assert_called_once()
        reaction_args = context.bot.set_message_reaction.call_args[1]
        assert reaction_args["reaction"][0].emoji == "⚡"

        # Ensure topic auto-registered in DB
        topic = await db.get_topic(777, 0)
        assert topic is not None
        assert topic["topic_name"] == "General"

        # Ensure turn dispatched to topic queue
        mock_dispatch.assert_called_once()
        (dispatched_prompt,) = mock_dispatch.call_args[0]
        assert dispatched_prompt.prompt.endswith("Fix the telemetry pipeline")
        assert (
            '<context source="telegram" sender="Developer" chat_type="supergroup" topic="General" message_id="42" />'
            in dispatched_prompt.prompt
        )
        assert dispatched_prompt.chat_id == 777
        assert dispatched_prompt.thread_id == 0


@pytest.mark.asyncio
async def test_message_router_real_telegram_message_forum_topic(tmp_db_path, tmp_path, monkeypatch):
    """Verifies that message_router handles real telegram.Message in forum topics (thread_id > 0)."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "real_msg_topic_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)

    chat = Chat(id=888, type="supergroup")
    user = User(id=123, first_name="Developer", is_bot=False)
    real_msg = Message(
        message_id=99,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=user,
        text="Check queue metrics",
        message_thread_id=55,
    )
    update = Update(update_id=2, message=real_msg)

    context = MagicMock()
    context.bot.set_message_reaction = AsyncMock()

    with patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await messages.message_router(update, context)

        # Ensure topic auto-registered in DB with thread_id
        topic = await db.get_topic(888, 55)
        assert topic is not None
        assert topic["topic_name"] == "Topic-55"

        # Ensure turn dispatched with correct thread_id
        mock_dispatch.assert_called_once()
        (dispatched_prompt,) = mock_dispatch.call_args[0]
        assert dispatched_prompt.prompt.endswith("Check queue metrics")
        assert (
            '<context source="telegram" sender="Developer" chat_type="supergroup" topic="Topic-55" message_id="99" />'
            in dispatched_prompt.prompt
        )
        assert dispatched_prompt.chat_id == 888
        assert dispatched_prompt.thread_id == 55


@pytest.mark.parametrize("_scenario", ["BARRIER-01"])
@pytest.mark.asyncio
async def test_barrier_01_active_guidance_notice_delivered(_scenario, tmp_db_path, tmp_path, monkeypatch):
    """[BARRIER-01] Non-command message in Threaded Root outside debounce window triggers active guidance notice and inline button without turn execution."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "barrier_01_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)

    if hasattr(messages, "clear_root_guidance_debounce"):
        messages.clear_root_guidance_debounce()
    elif hasattr(messages, "_root_guidance_debounce"):
        messages._root_guidance_debounce.clear()

    # Sub-case 1: Telegram Forum Supergroup (is_forum = True), chat in Threaded Root
    chat_forum_root = Chat(id=888, type="supergroup", is_forum=True)
    user = User(id=123, first_name="Developer", is_bot=False)
    msg_forum_root = Message(
        message_id=101,
        date=datetime.now(timezone.utc),
        chat=chat_forum_root,
        from_user=user,
        text="Refactor the database migrations",
        message_thread_id=None,
    )
    update_forum_root = Update(update_id=1, message=msg_forum_root)
    context_forum_root = MagicMock()
    context_forum_root.bot.has_topics_enabled = True
    context_forum_root.bot.set_message_reaction = AsyncMock()
    context_forum_root.bot.send_message = AsyncMock()

    with patch.object(Message, "reply_text", new_callable=AsyncMock) as mock_reply, \
         patch.object(messages.get_intake(), "handle_message", new_callable=AsyncMock) as mock_handle, \
         patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await messages.message_router(update_forum_root, context_forum_root)

        # 1. Orientation notice delivered with inline button [🚀 Buat Topik Baru]
        mock_reply.assert_called_once()
        call_args = mock_reply.call_args
        delivered_text = call_args[0][0] if call_args[0] else call_args[1].get("text", "")
        reply_markup = call_args[1].get("reply_markup") or (call_args[0][1] if len(call_args[0]) > 1 else None)
        assert "Overview / All (Root)" in delivered_text
        assert "/new" in delivered_text
        assert isinstance(reply_markup, InlineKeyboardMarkup)
        button = reply_markup.inline_keyboard[0][0]
        assert button.text == "🚀 Buat Topik Baru"

        # 2. Debounce tracker recorded timestamp for (888, 123)
        debounce_tracker = getattr(messages, "_root_guidance_debounce", {})
        assert (888, 123) in debounce_tracker

        # 3. set_reaction MUST NOT be called with "⚡"
        context_forum_root.bot.set_message_reaction.assert_not_called()

        # 4. Status bubbles must not be delivered & Turn execution barred
        context_forum_root.bot.send_message.assert_not_called()
        mock_dispatch.assert_not_called()
        mock_handle.assert_not_called()

        # 5. db.save_topic MUST NOT be invoked for thread_id = 0
        assert await db.get_topic(888, 0) is None

    # Sub-case 2: Telegram Forum Supergroup (is_forum = True), bot has_topics_enabled = False
    if hasattr(messages, "clear_root_guidance_debounce"):
        messages.clear_root_guidance_debounce()
    elif hasattr(messages, "_root_guidance_debounce"):
        messages._root_guidance_debounce.clear()

    chat_forum = Chat(id=888, type="supergroup", is_forum=True)
    msg_forum = Message(
        message_id=102,
        date=datetime.now(timezone.utc),
        chat=chat_forum,
        from_user=user,
        text="Another message in root",
        message_thread_id=None,
    )
    update_forum = Update(update_id=2, message=msg_forum)
    context_forum = MagicMock()
    context_forum.bot.has_topics_enabled = False
    context_forum.bot.set_message_reaction = AsyncMock()
    context_forum.bot.send_message = AsyncMock()

    with patch.object(Message, "reply_text", new_callable=AsyncMock) as mock_reply_forum, \
         patch.object(messages.get_intake(), "handle_message", new_callable=AsyncMock) as mock_handle_forum, \
         patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await messages.message_router(update_forum, context_forum)

        mock_reply_forum.assert_called_once()
        context_forum.bot.set_message_reaction.assert_not_called()
        context_forum.bot.send_message.assert_not_called()
        mock_dispatch.assert_not_called()
        mock_handle_forum.assert_not_called()
        assert await db.get_topic(888, 0) is None

    # Sub-case 3: msg.reply_text fails / returns None -> fallback to bot.send_message
    if hasattr(messages, "clear_root_guidance_debounce"):
        messages.clear_root_guidance_debounce()
    elif hasattr(messages, "_root_guidance_debounce"):
        messages._root_guidance_debounce.clear()

    msg_fallback = Message(
        message_id=103,
        date=datetime.now(timezone.utc),
        chat=chat_forum,
        from_user=user,
        text="Fallback delivery test in root",
        message_thread_id=None,
    )
    update_fallback = Update(update_id=3, message=msg_fallback)
    context_fallback = MagicMock()
    context_fallback.bot.has_topics_enabled = True
    context_fallback.bot.send_message = AsyncMock()
    context_fallback.bot.set_message_reaction = AsyncMock()

    with patch.object(Message, "reply_text", new_callable=AsyncMock) as mock_reply_fail, \
         patch.object(messages.get_intake(), "handle_message", new_callable=AsyncMock) as mock_handle_fallback, \
         patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        # Simulate safe_reply returning None (e.g. reply_text raises an error caught by safe_reply)
        mock_reply_fail.side_effect = RuntimeError("Reply not supported")

        await messages.message_router(update_fallback, context_fallback)

        # Fallback to bot.send_message succeeds
        context_fallback.bot.send_message.assert_called_once()
        fb_call = context_fallback.bot.send_message.call_args
        assert fb_call[1]["chat_id"] == 888
        assert "Overview / All (Root)" in fb_call[1]["text"]
        assert isinstance(fb_call[1]["reply_markup"], InlineKeyboardMarkup)
        mock_dispatch.assert_not_called()
        mock_handle_fallback.assert_not_called()

    # Sub-case 4: Anonymous admin / channel post via sender_chat
    if hasattr(messages, "clear_root_guidance_debounce"):
        messages.clear_root_guidance_debounce()
    elif hasattr(messages, "_root_guidance_debounce"):
        messages._root_guidance_debounce.clear()

    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123, 999})
    sender_channel = Chat(id=999, type="channel")
    msg_channel = Message(
        message_id=104,
        date=datetime.now(timezone.utc),
        chat=chat_forum,
        sender_chat=sender_channel,
        text="Anonymous channel instruction in root",
        message_thread_id=None,
    )
    # Effective user absent for channel posts
    update_channel = MagicMock(spec=Update)
    update_channel.message = msg_channel
    update_channel.effective_chat = chat_forum
    update_channel.effective_user = None

    context_channel = MagicMock()
    context_channel.bot.has_topics_enabled = False
    context_channel.bot.send_message = AsyncMock()
    context_channel.bot.set_message_reaction = AsyncMock()

    with patch("src.handlers.messages.check_auth", return_value=True), \
         patch.object(Message, "reply_text", new_callable=AsyncMock) as mock_reply_channel, \
         patch.object(messages.get_intake(), "handle_message", new_callable=AsyncMock) as mock_handle_channel, \
         patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await messages.message_router(update_channel, context_channel)

        mock_reply_channel.assert_called_once()
        debounce_tracker = getattr(messages, "_root_guidance_debounce", {})
        assert (888, 999) in debounce_tracker
        mock_dispatch.assert_not_called()
        mock_handle_channel.assert_not_called()


@pytest.mark.parametrize("_scenario", ["EDGE-BARRIER-03"])
@pytest.mark.asyncio
async def test_edge_barrier_03_rapid_consecutive_messages_debounced(_scenario, tmp_db_path, tmp_path, monkeypatch):
    """[EDGE-BARRIER-03] Rapid consecutive messages in Threaded Root within 30s debounce window are silently dropped."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "barrier_03_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)

    if hasattr(messages, "clear_root_guidance_debounce"):
        messages.clear_root_guidance_debounce()
    elif hasattr(messages, "_root_guidance_debounce"):
        messages._root_guidance_debounce.clear()

    chat = Chat(id=888, type="supergroup", is_forum=True)
    user = User(id=123, first_name="Developer", is_bot=False)

    # Initial message triggers first orientation notice
    msg1 = Message(
        message_id=201,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=user,
        text="Refactor the database migrations",
        message_thread_id=None,
    )
    update1 = Update(update_id=201, message=msg1)
    context = MagicMock()
    context.bot.has_topics_enabled = True
    context.bot.set_message_reaction = AsyncMock()
    context.bot.send_message = AsyncMock()

    with patch.object(Message, "reply_text", new_callable=AsyncMock) as mock_reply, \
         patch.object(messages.get_intake(), "handle_message", new_callable=AsyncMock) as mock_handle, \
         patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await messages.message_router(update1, context)
        assert mock_reply.call_count == 1
        mock_handle.assert_not_called()
        mock_reply.reset_mock()
        context.bot.set_message_reaction.reset_mock()
        context.bot.send_message.reset_mock()
        mock_dispatch.reset_mock()

        # Second non-command message arrives within 30 seconds
        msg2 = Message(
            message_id=202,
            date=datetime.now(timezone.utc),
            chat=chat,
            from_user=user,
            text="Another quick instruction",
            message_thread_id=None,
        )
        update2 = Update(update_id=202, message=msg2)

        await messages.message_router(update2, context)

        # Message MUST be dropped silently without delivering a second guidance notice
        mock_reply.assert_not_called()
        mock_handle.assert_not_called()
        context.bot.send_message.assert_not_called()
        context.bot.set_message_reaction.assert_not_called()
        mock_dispatch.assert_not_called()
        assert await db.get_topic(888, 0) is None


@pytest.mark.parametrize("_scenario", ["EDGE-BARRIER-04"])
@pytest.mark.asyncio
async def test_edge_barrier_04_debounce_expiration_reenables_notice(
    _scenario, tmp_db_path, tmp_path, monkeypatch
):
    """[EDGE-BARRIER-04] Debounce window expiration after 30s re-enables active guidance notice."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "barrier_04_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)

    if hasattr(messages, "clear_root_guidance_debounce"):
        messages.clear_root_guidance_debounce()

    chat = Chat(id=888, type="supergroup", is_forum=True)
    user = User(id=123, first_name="Developer", is_bot=False)

    msg1 = Message(
        message_id=201,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=user,
        text="First root message",
        message_thread_id=None,
    )
    update1 = Update(update_id=201, message=msg1)
    context = MagicMock()
    context.bot.has_topics_enabled = True
    context.bot.set_message_reaction = AsyncMock()
    context.bot.send_message = AsyncMock()

    base_time = 1000.0
    current_time = base_time

    def mock_monotonic() -> float:
        return current_time

    monkeypatch.setattr(time, "monotonic", mock_monotonic)

    with patch.object(Message, "reply_text", new_callable=AsyncMock) as mock_reply, \
         patch.object(messages.get_intake(), "handle_message", new_callable=AsyncMock) as mock_handle, \
         patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:

        await messages.message_router(update1, context)
        assert mock_reply.call_count == 1
        debounce_tracker = getattr(messages, "_root_guidance_debounce", {})
        assert debounce_tracker.get((888, 123)) == 1000.0
        mock_handle.assert_not_called()
        mock_dispatch.assert_not_called()
        context.bot.set_message_reaction.assert_not_called()
        assert await db.get_topic(888, 0) is None

        mock_reply.reset_mock()
        context.bot.set_message_reaction.reset_mock()
        context.bot.send_message.reset_mock()

        # Advance time by 31.0 seconds (outside the 30-second window)
        current_time = base_time + 31.0

        msg2 = Message(
            message_id=202,
            date=datetime.now(timezone.utc),
            chat=chat,
            from_user=user,
            text="Second message after 31s",
            message_thread_id=None,
        )
        update2 = Update(update_id=202, message=msg2)

        await messages.message_router(update2, context)

        assert mock_reply.call_count == 1
        call_args = mock_reply.call_args
        delivered_text = call_args[0][0] if call_args[0] else call_args[1].get("text", "")
        reply_markup = call_args[1].get("reply_markup") or (
            call_args[0][1] if len(call_args[0]) > 1 else None
        )
        assert "Overview / All (Root)" in delivered_text
        assert "/new" in delivered_text
        assert isinstance(reply_markup, InlineKeyboardMarkup)
        assert reply_markup.inline_keyboard[0][0].text == "🚀 Buat Topik Baru"

        assert debounce_tracker.get((888, 123)) == 1031.0

        mock_handle.assert_not_called()
        mock_dispatch.assert_not_called()
        context.bot.set_message_reaction.assert_not_called()
        context.bot.send_message.assert_not_called()
        assert await db.get_topic(888, 0) is None

        # Message sent 5 seconds later is debounced and dropped silently
        mock_reply.reset_mock()
        current_time = base_time + 36.0
        msg3 = Message(
            message_id=203,
            date=datetime.now(timezone.utc),
            chat=chat,
            from_user=user,
            text="Third message within 5s of second notice",
            message_thread_id=None,
        )
        update3 = Update(update_id=203, message=msg3)
        await messages.message_router(update3, context)

        mock_reply.assert_not_called()
        mock_handle.assert_not_called()
        mock_dispatch.assert_not_called()
        context.bot.set_message_reaction.assert_not_called()
        context.bot.send_message.assert_not_called()
        assert await db.get_topic(888, 0) is None


@pytest.mark.parametrize("_scenario", ["ERR-BARRIER-03"])
@pytest.mark.parametrize(
    "network_error",
    [
        NetworkError("Connection reset"),
        TimedOut("Request timed out"),
    ],
)
@pytest.mark.asyncio
async def test_err_barrier_03_delivery_failure_logs_warning_without_crashing(
    _scenario, network_error, tmp_db_path, tmp_path, monkeypatch
):
    """[ERR-BARRIER-03] Delivery failure of active guidance notice logs warning without crashing message_router."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "err_barrier_03_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)

    if hasattr(messages, "clear_root_guidance_debounce"):
        messages.clear_root_guidance_debounce()

    chat = Chat(id=888, type="supergroup", is_forum=True)
    user = User(id=123, first_name="Developer", is_bot=False)

    msg = Message(
        message_id=301,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=user,
        text="Test network failure during guidance delivery",
        message_thread_id=None,
    )
    update = Update(update_id=301, message=msg)
    context = MagicMock()
    context.bot.has_topics_enabled = True
    context.bot.set_message_reaction = AsyncMock()
    context.bot.send_message = AsyncMock(side_effect=network_error)

    mock_logger = MagicMock()

    # Sub-case A: safe_reply raises network error directly
    with patch.object(config, "logger", mock_logger), \
         patch("src.handlers.messages.safe_reply", new_callable=AsyncMock, side_effect=network_error), \
         patch.object(messages.get_intake(), "handle_message", new_callable=AsyncMock) as mock_handle, \
         patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:

        await messages.message_router(update, context)

        assert mock_logger.warning.called
        warning_args = mock_logger.warning.call_args[0]
        assert "Failed to deliver active guidance orientation notice" in warning_args[0]
        assert str(network_error) in str(warning_args)

        mock_handle.assert_not_called()
        mock_dispatch.assert_not_called()
        context.bot.set_message_reaction.assert_not_called()
        assert await db.get_topic(888, 0) is None

    # Sub-case B: safe_reply returns None and fallback bot.send_message raises network error
    messages.clear_root_guidance_debounce()
    mock_logger.reset_mock()

    with patch.object(config, "logger", mock_logger), \
         patch.object(Message, "reply_text", new_callable=AsyncMock, side_effect=RuntimeError("reply failed")), \
         patch.object(messages.get_intake(), "handle_message", new_callable=AsyncMock) as mock_handle, \
         patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:

        await messages.message_router(update, context)

        assert mock_logger.warning.called
        warning_args = mock_logger.warning.call_args[0]
        assert "Failed to deliver active guidance orientation notice" in warning_args[0]
        assert str(network_error) in str(warning_args)

        mock_handle.assert_not_called()
        mock_dispatch.assert_not_called()
        context.bot.set_message_reaction.assert_not_called()
        assert await db.get_topic(888, 0) is None

    # Sub-case C: Bot lacks send_message (Threaded Mode active via chat.is_forum = True) and safe_reply raises network error
    messages.clear_root_guidance_debounce()
    mock_logger.reset_mock()
    chat_forum = Chat(id=888, type="supergroup", is_forum=True)
    msg_no_bot = Message(
        message_id=302,
        date=datetime.now(timezone.utc),
        chat=chat_forum,
        from_user=user,
        text="Test network failure without bot send_message",
        message_thread_id=None,
    )
    update_no_bot = Update(update_id=302, message=msg_no_bot)

    class MinimalBot:
        pass

    context_minimal = MagicMock()
    context_minimal.bot = MinimalBot()

    with patch.object(config, "logger", mock_logger), \
         patch("src.handlers.messages.safe_reply", new_callable=AsyncMock, side_effect=network_error), \
         patch.object(messages.get_intake(), "handle_message", new_callable=AsyncMock) as mock_handle, \
         patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:

        await messages.message_router(update_no_bot, context_minimal)

        assert mock_logger.warning.called
        warning_args = mock_logger.warning.call_args[0]
        assert "Failed to deliver active guidance orientation notice" in warning_args[0]
        assert str(network_error) in str(warning_args)

        mock_handle.assert_not_called()
        mock_dispatch.assert_not_called()
        assert await db.get_topic(888, 0) is None


@pytest.mark.parametrize("_scenario", ["ERR-BARRIER-04"])
@pytest.mark.asyncio
async def test_err_barrier_04_corrupted_chat_defaults_to_flat_mode(
    _scenario, tmp_db_path, tmp_path, monkeypatch
):
    """[ERR-BARRIER-04] Corrupted chat object in message router defaults safely to Flat Mode processing."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "err_barrier_04_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)

    user = User(id=123, first_name="Developer", is_bot=False)

    # Sub-case A: chat.type raises unexpected RuntimeError during chat type inspection
    class CorruptedTypeChat:
        id = 661

        @property
        def type(self):
            raise RuntimeError("Corrupted chat type property")

        @property
        def is_forum(self):
            raise RuntimeError("Corrupted chat is_forum property")

    corrupted_chat = CorruptedTypeChat()
    msg_corrupted = Message(
        message_id=501,
        date=datetime.now(timezone.utc),
        chat=corrupted_chat,  # type: ignore[arg-type]
        from_user=user,
        text="Process prompt despite corrupted chat",
        message_thread_id=None,
    )
    update_corrupted = Update(update_id=501, message=msg_corrupted)
    context = MagicMock()
    context.bot.has_topics_enabled = True
    context.bot.set_message_reaction = AsyncMock()

    # Barrier guard fails safe to non-threaded mode
    assert messages.is_threaded_mode(context.bot, corrupted_chat) is False

    with (
        patch.object(Message, "reply_text", new_callable=AsyncMock) as mock_reply,
        patch.object(messages.get_intake(), "handle_message", new_callable=AsyncMock) as mock_handle,
        patch("src.tasks.topic_queue.dispatch", new=AsyncMock()),
    ):
        # Router executes without uncaught exception
        await messages.message_router(update_corrupted, context)

        # Orientation notice NOT delivered
        mock_reply.assert_not_called()
        # Message processed under thread_id = 0 without dropping
        context.bot.set_message_reaction.assert_called_once()
        reaction_call = context.bot.set_message_reaction.call_args[1]
        assert reaction_call["message_id"] == 501
        assert reaction_call["reaction"][0].emoji == "⚡"

        topic = await db.get_topic(661, 0)
        assert topic is not None
        assert topic["topic_name"] == "General"

        mock_handle.assert_called_once_with(msg_corrupted, context.bot)

    # Sub-case B: chat lacks standard attributes (no type, no is_forum) during chat type inspection
    chat_lacking_attrs = ChatWithoutIsForum(chat_id=662)
    msg_lacking = Message(
        message_id=502,
        date=datetime.now(timezone.utc),
        chat=chat_lacking_attrs,  # type: ignore[arg-type]
        from_user=user,
        text="Process prompt with chat lacking standard attributes",
        message_thread_id=99,
    )
    update_lacking = Update(update_id=502, message=msg_lacking)
    context.bot.set_message_reaction.reset_mock()

    assert messages.is_threaded_mode(context.bot, chat_lacking_attrs) is False

    with (
        patch.object(Message, "reply_text", new_callable=AsyncMock) as mock_reply_lacking,
        patch.object(messages.get_intake(), "handle_message", new_callable=AsyncMock) as mock_handle_lacking,
        patch("src.tasks.topic_queue.dispatch", new=AsyncMock()),
    ):
        await messages.message_router(update_lacking, context)

        mock_reply_lacking.assert_not_called()
        context.bot.set_message_reaction.assert_called_once()
        topic_lacking = await db.get_topic(662, 0)
        assert topic_lacking is not None
        assert topic_lacking["topic_name"] == "General"
        # Non-threaded mode coerces any message to thread_id = 0
        assert await db.get_topic(662, 99) is None
        mock_handle_lacking.assert_called_once_with(msg_lacking, context.bot)


@pytest.mark.parametrize("_scenario", ["BARRIER-02"])
@pytest.mark.asyncio
async def test_barrier_02_flat_mode_thread_zero(_scenario, tmp_db_path, tmp_path, monkeypatch):
    """[BARRIER-02] Flat 1-on-1 DM mode directly routes non-command message to thread 0 without barrier or guidance interception."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "barrier_02_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)

    chat = Chat(id=777, type="private", is_forum=False)
    user = User(id=123, first_name="Developer", is_bot=False)
    msg = Message(
        message_id=201,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=user,
        text="Run full test suite",
        message_thread_id=None,
    )
    update = Update(update_id=4, message=msg)
    context = MagicMock()
    context.bot.has_topics_enabled = True
    context.bot.set_message_reaction = AsyncMock()
    context.bot.send_message = AsyncMock()

    assert messages.is_threaded_mode(context.bot, update.effective_chat) is False

    with (
        patch.object(Message, "reply_text", new_callable=AsyncMock) as mock_reply,
        patch.object(messages.get_intake(), "handle_message", wraps=messages.get_intake().handle_message) as mock_handle,
        patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch,
    ):
        await messages.message_router(update, context)

        mock_reply.assert_not_called()
        context.bot.send_message.assert_not_called()

        context.bot.set_message_reaction.assert_called_once()
        reaction_args = context.bot.set_message_reaction.call_args[1]
        assert reaction_args["reaction"][0].emoji == "⚡"
        assert reaction_args["message_id"] == 201

        topic = await db.get_topic(777, 0)
        assert topic is not None
        assert topic["topic_name"] == "General"

        mock_handle.assert_called_once_with(msg, context.bot)
        mock_dispatch.assert_called_once()
        (dispatched_prompt,) = mock_dispatch.call_args[0]
        assert dispatched_prompt.prompt.endswith("Run full test suite")
        assert dispatched_prompt.chat_id == 777
        assert dispatched_prompt.thread_id == 0

    # Sub-case B: 1-on-1 DM message arriving with non-zero message_thread_id is coerced to thread 0
    msg_with_thread = Message(
        message_id=202,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=user,
        text="Another test prompt",
        message_thread_id=99,
    )
    update_with_thread = Update(update_id=5, message=msg_with_thread)
    with (
        patch.object(Message, "reply_text", new_callable=AsyncMock),
        patch.object(messages.get_intake(), "handle_message", wraps=messages.get_intake().handle_message),
        patch("src.tasks.topic_queue.dispatch", new=AsyncMock()),
    ):
        await messages.message_router(update_with_thread, context)
        topic_99 = await db.get_topic(777, 99)
        assert topic_99 is None

@pytest.mark.parametrize("_scenario", ["EDGE-BARRIER-05"])
@pytest.mark.parametrize("media_kind", ["voice", "document", "photo"])
@pytest.mark.asyncio
async def test_edge_barrier_05_dm_media_bypasses_barrier(_scenario, media_kind, tmp_db_path, tmp_path, monkeypatch):
    """[EDGE-BARRIER-05] 1-on-1 DM incoming voice note, photo, or document bypasses barrier and executes immediately."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "edge_barrier_05_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    monkeypatch.setattr(config, "ENABLE_VOICE", True)
    await db.init_db(tmp_db_path)

    chat = Chat(id=777, type="private", is_forum=False)
    user = User(id=123, first_name="Developer", is_bot=False)

    doc_mock = Document("doc_77", "uniq_doc", file_name="notes.txt") if media_kind == "document" else None
    photo_mock = (PhotoSize("p_77", "uniq_p", 100, 100),) if media_kind == "photo" else None
    voice_mock = Voice("v_77", "uniq_v", 5) if media_kind == "voice" else None

    msg = Message(
        message_id=301,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=user,
        voice=voice_mock,
        document=doc_mock,
        photo=photo_mock,
        caption="Media attachment caption" if media_kind != "voice" else None,
        message_thread_id=None,
    )

    update = Update(update_id=5, message=msg)
    context = MagicMock()
    context.bot.has_topics_enabled = True
    context.bot.set_message_reaction = AsyncMock()
    context.bot.send_message = AsyncMock()

    mock_tg_file = MagicMock()
    mock_tg_file.download_to_drive = AsyncMock()
    context.bot.get_file = AsyncMock(return_value=mock_tg_file)

    with (
        patch("src.stt.transcribe_audio", return_value="Transcribed voice prompt"),
        patch.object(Message, "reply_text", new_callable=AsyncMock) as mock_reply,
        patch.object(messages.get_intake(), "handle_message", wraps=messages.get_intake().handle_message) as mock_handle,
        patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch,
    ):
        await messages.message_router(update, context)

        for reply_call in mock_reply.call_args_list:
            assert messages.ROOT_ORIENTATION_NOTICE not in str(reply_call)
        context.bot.send_message.assert_not_called()

        context.bot.set_message_reaction.assert_called_once()
        reaction_args = context.bot.set_message_reaction.call_args[1]
        assert reaction_args["reaction"][0].emoji == "⚡"
        assert reaction_args["message_id"] == 301

        topic = await db.get_topic(777, 0)
        assert topic is not None
        assert topic["topic_name"] == "General"

        mock_handle.assert_called_once_with(msg, context.bot)
        mock_dispatch.assert_called_once()
        (dispatched_prompt,) = mock_dispatch.call_args[0]
        assert dispatched_prompt.chat_id == 777
        assert dispatched_prompt.thread_id == 0
        if media_kind == "voice":
            assert dispatched_prompt.prompt.endswith("Transcribed voice prompt")
        else:
            assert dispatched_prompt.prompt.endswith("Media attachment caption")


@pytest.mark.asyncio
async def test_barrier_03_dedicated_topic_dispatch(tmp_db_path, tmp_path, monkeypatch):
    """[BARRIER-03] Dedicated topic message with thread_id > 0 is processed normally when threaded mode is active."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "barrier_03_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)

    chat_forum = Chat(id=999, type="supergroup", is_forum=True)
    user = User(id=123, first_name="Developer", is_bot=False)
    msg = Message(
        message_id=301,
        date=datetime.now(timezone.utc),
        chat=chat_forum,
        from_user=user,
        text="Add schema migration",
        message_thread_id=42,
    )
    update = Update(update_id=5, message=msg)
    context = MagicMock()
    context.bot.has_topics_enabled = True
    context.bot.set_message_reaction = AsyncMock()

    with patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await messages.message_router(update, context)

        context.bot.set_message_reaction.assert_called_once()
        reaction_call = context.bot.set_message_reaction.call_args[1]
        assert reaction_call["message_id"] == 301
        assert reaction_call["reaction"][0].emoji == "⚡"

        topic = await db.get_topic(999, 42)
        assert topic is not None
        assert topic["topic_name"] == "Topic-42"
        mock_dispatch.assert_called_once()
        (dispatched_prompt,) = mock_dispatch.call_args[0]
        assert dispatched_prompt.thread_id == 42
        assert dispatched_prompt.chat_id == 999
        assert "Add schema migration" in dispatched_prompt.prompt

    await db.save_topic(
        chat_id=999,
        thread_id=44,
        topic_name="Dedicated Topic 44",
        workspace_path=str(mock_proj),
        conversation_id="conv-44",
        model=config.DEFAULT_MODEL,
        last_synced_step_index=0,
    )
    msg_existing = Message(
        message_id=302,
        date=datetime.now(timezone.utc),
        chat=chat_forum,
        from_user=user,
        text="Continue migration work",
        message_thread_id=44,
    )
    update_existing = Update(update_id=6, message=msg_existing)
    context.bot.set_message_reaction.reset_mock()
    with patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await messages.message_router(update_existing, context)

        context.bot.set_message_reaction.assert_called_once()
        topic_existing = await db.get_topic(999, 44)
        assert topic_existing is not None
        assert topic_existing["topic_name"] == "Dedicated Topic 44"
        assert topic_existing["conversation_id"] == "conv-44"
        mock_dispatch.assert_called_once()
        (dispatched_prompt,) = mock_dispatch.call_args[0]
        assert dispatched_prompt.thread_id == 44


@pytest.mark.asyncio
async def test_edge_barrier_02_out_of_order_topic_message(tmp_db_path, tmp_path, monkeypatch):
    """[EDGE-BARRIER-02] Concurrency & out-of-order delivery: Dedicated topic message arriving before forum_topic_created status update."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "edge_barrier_02_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)

    chat = Chat(id=888, type="supergroup", is_forum=True)
    user = User(id=123, first_name="Developer", is_bot=False)
    msg = Message(
        message_id=501,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=user,
        text="Refactor telemetry pipeline",
        message_thread_id=105,
    )
    update = Update(update_id=105, message=msg)
    context = MagicMock()
    context.bot.has_topics_enabled = True
    context.bot.set_message_reaction = AsyncMock()

    assert await db.get_topic(888, 105) is None

    with patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await messages.message_router(update, context)

        context.bot.set_message_reaction.assert_called_once()
        reaction_args = context.bot.set_message_reaction.call_args[1]
        assert reaction_args["message_id"] == 501
        assert reaction_args["reaction"][0].emoji == "⚡"

        topic = await db.get_topic(888, 105)
        assert topic is not None
        assert topic["topic_name"] == "Topic-105"
        assert topic["thread_id"] == 105
        assert topic["workspace_path"] == str(mock_proj)

        mock_dispatch.assert_called_once()
        (dispatched_prompt,) = mock_dispatch.call_args[0]
        assert dispatched_prompt.thread_id == 105
        assert dispatched_prompt.chat_id == 888
        assert "Refactor telemetry pipeline" in dispatched_prompt.prompt


@pytest.mark.asyncio
async def test_err_barrier_01_defensive_introspection_fallback(tmp_db_path, tmp_path, monkeypatch):
    """[ERR-BARRIER-01] Exception isolation: Bot introspection failure fails open or safe."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "barrier_err_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)

    user = User(id=123, first_name="Developer", is_bot=False)

    # Sub-case 1: context.bot raises unexpected exception during capability inspection
    class FlakyBot:
        @property
        def has_topics_enabled(self):
            raise RuntimeError("Telegram capability inspection timeout")

    chat = Chat(id=777, type="private")
    msg1 = Message(
        message_id=401,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=user,
        text="Resilience test 1",
        message_thread_id=None,
    )
    update1 = Update(update_id=601, message=msg1)
    flaky_bot = FlakyBot()
    flaky_bot.set_message_reaction = AsyncMock()

    context1 = MagicMock()
    context1.bot = flaky_bot

    with patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await messages.message_router(update1, context1)
        flaky_bot.set_message_reaction.assert_called_once()
        mock_dispatch.assert_called_once()

    # Sub-case 2: context.bot lacks standard attributes AND update.effective_chat has no is_forum attribute
    chat_without_forum = MagicMock(spec=["id", "type"])
    chat_without_forum.id = 778
    chat_without_forum.type = "private"

    msg2 = MagicMock(spec=Message)
    msg2.message_id = 402
    msg2.chat = chat_without_forum
    type(msg2).chat_id = property(lambda self: self.chat.id)
    msg2.message_thread_id = None
    msg2.forum_topic_created = None
    msg2.forum_topic_edited = None
    msg2.forum_topic_closed = None
    msg2.text = "Resilience test 2"
    msg2.photo = None
    msg2.document = None
    msg2.voice = None
    msg2.caption = None
    msg2.media_group_id = None
    msg2.reply_text = AsyncMock()

    update2 = MagicMock(spec=Update)
    update2.effective_user = MagicMock(spec=User, id=123)
    update2.effective_chat = chat_without_forum
    update2.message = msg2

    class PlainBot:
        pass

    plain_bot = PlainBot()
    context2 = MagicMock()
    context2.bot = plain_bot

    with patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await messages.message_router(update2, context2)
        mock_dispatch.assert_called_once()

    # Sub-case 3: update.effective_chat raises unexpected exception on is_forum evaluation
    flaky_chat = MagicMock()
    flaky_chat.id = 779
    flaky_chat.type = "supergroup"
    type(flaky_chat).is_forum = property(
        lambda self: (_ for _ in ()).throw(RuntimeError("Chat forum capability introspection failure"))
    )

    msg3 = MagicMock(spec=Message)
    msg3.message_id = 403
    msg3.chat = flaky_chat
    type(msg3).chat_id = property(lambda self: self.chat.id)
    msg3.message_thread_id = None
    msg3.forum_topic_created = None
    msg3.forum_topic_edited = None
    msg3.forum_topic_closed = None
    msg3.text = "Resilience test 3"
    msg3.photo = None
    msg3.document = None
    msg3.voice = None
    msg3.caption = None
    msg3.media_group_id = None
    msg3.reply_text = AsyncMock()

    update3 = MagicMock(spec=Update)
    update3.effective_user = MagicMock(spec=User, id=123)
    update3.effective_chat = flaky_chat
    update3.message = msg3

    context3 = MagicMock()
    context3.bot = MagicMock()
    context3.bot.has_topics_enabled = False

    with patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await messages.message_router(update3, context3)
        context3.bot.set_message_reaction.assert_called_once()
        mock_dispatch.assert_called_once()

    # Sub-case 4: context itself raises when context.bot is accessed or context lacks bot
    class FlakyContext:
        @property
        def bot(self):
            raise RuntimeError("Bot context unexpectedly corrupted or unavailable")

    msg4 = MagicMock(spec=Message)
    msg4.message_id = 404
    msg4.chat = chat
    type(msg4).chat_id = property(lambda self: self.chat.id)
    msg4.message_thread_id = None
    msg4.forum_topic_created = None
    msg4.forum_topic_edited = None
    msg4.forum_topic_closed = None
    msg4.text = "Resilience test 4"
    msg4.photo = None
    msg4.document = None
    msg4.voice = None
    msg4.caption = None
    msg4.media_group_id = None
    msg4.reply_text = AsyncMock()
    msg4.get_bot = lambda: None

    update4 = MagicMock(spec=Update)
    update4.effective_user = MagicMock(spec=User, id=123)
    update4.effective_chat = chat
    update4.message = msg4
    context4 = FlakyContext()

    with patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        # Router must not crash with unhandled exception
        await messages.message_router(update4, context4)  # type: ignore[arg-type]
        mock_dispatch.assert_called_once()


@pytest.mark.asyncio
async def test_edge_barrier_01_album_debouncer_threaded_root(tmp_db_path, tmp_path, monkeypatch):
    """[EDGE-BARRIER-01] Multi-message media group sent to Threaded Root is dropped silently without debouncing."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "edge_barrier_01_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)

    chat = Chat(id=888, type="supergroup", is_forum=True)
    user = User(id=123, first_name="Developer", is_bot=False)

    context = MagicMock()
    context.bot.has_topics_enabled = True
    context.bot.set_message_reaction = AsyncMock()
    context.bot.send_message = AsyncMock()

    # 3 photo updates sharing media_group_id = "album_root_999" sent to Threaded Root (message_thread_id = None)
    updates = []
    for i in range(1, 4):
        msg = Message(
            message_id=600 + i,
            date=datetime.now(timezone.utc),
            chat=chat,
            from_user=user,
            caption=f"Photo {i} of album" if i == 1 else None,
            photo=[PhotoSize(file_id=f"p_{i}", file_unique_id=f"u_{i}", width=100, height=100)],
            media_group_id="album_root_999",
            message_thread_id=None,
        )
        updates.append(Update(update_id=600 + i, message=msg))

    intake_inst = messages.get_intake()
    with patch.object(intake_inst, "handle_message", wraps=intake_inst.handle_message) as spy_handle_message, \
         patch.object(intake_inst.album_debouncer, "add_message", wraps=intake_inst.album_debouncer.add_message) as spy_add_message, \
         patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:

        for update in updates:
            await messages.message_router(update, context)

        context.bot.set_message_reaction.assert_not_called()
        context.bot.send_message.assert_not_called()
        mock_dispatch.assert_not_called()
        spy_handle_message.assert_not_called()
        spy_add_message.assert_not_called()

        assert "album_root_999" not in intake_inst.album_debouncer.buffers
        assert len(intake_inst.album_debouncer.buffers) == 0
        assert await db.get_topic(888, 0) is None


@pytest.mark.asyncio
async def test_err_barrier_02_explicit_zero_thread_id_dropped(tmp_db_path, tmp_path, monkeypatch):
    """[ERR-BARRIER-02] Message with explicit integer zero message_thread_id in Threaded Mode is dropped cleanly."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "err_barrier_02_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)

    user = User(id=123, first_name="Developer", is_bot=False)

    # Sub-case 1: has_topics_enabled = True with explicit message_thread_id = 0
    chat_dm = Chat(id=888, type="supergroup", is_forum=True)
    msg_dm = Message(
        message_id=701,
        date=datetime.now(timezone.utc),
        chat=chat_dm,
        from_user=user,
        text="Query account quota",
        message_thread_id=0,
    )
    update_dm = Update(update_id=701, message=msg_dm)
    context_dm = MagicMock()
    context_dm.bot.has_topics_enabled = True
    context_dm.bot.set_message_reaction = AsyncMock()
    context_dm.bot.send_message = AsyncMock()

    with patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await messages.message_router(update_dm, context_dm)

        context_dm.bot.set_message_reaction.assert_not_called()
        context_dm.bot.send_message.assert_not_called()
        mock_dispatch.assert_not_called()
        assert await db.get_topic(888, 0) is None

    # Sub-case 2: effective_chat.is_forum = True with explicit message_thread_id = 0
    chat_forum = Chat(id=888, type="supergroup", is_forum=True)
    msg_forum = Message(
        message_id=702,
        date=datetime.now(timezone.utc),
        chat=chat_forum,
        from_user=user,
        text="Query account quota",
        message_thread_id=0,
    )
    update_forum = Update(update_id=702, message=msg_forum)
    context_forum = MagicMock()
    context_forum.bot.has_topics_enabled = False
    context_forum.bot.set_message_reaction = AsyncMock()
    context_forum.bot.send_message = AsyncMock()

    with patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await messages.message_router(update_forum, context_forum)

        context_forum.bot.set_message_reaction.assert_not_called()
        context_forum.bot.send_message.assert_not_called()
        mock_dispatch.assert_not_called()
        assert await db.get_topic(888, 0) is None

    # Sub-case 3: Edge schema payload with string "0" treated defensively as root
    msg_str_zero = Message(
        message_id=703,
        date=datetime.now(timezone.utc),
        chat=chat_forum,
        from_user=user,
        text="Query account quota",
        message_thread_id="0",  # type: ignore[arg-type]
    )
    update_str_zero = Update(update_id=703, message=msg_str_zero)
    with patch("src.tasks.topic_queue.dispatch", new=AsyncMock()) as mock_dispatch:
        await messages.message_router(update_str_zero, context_forum)

        context_forum.bot.set_message_reaction.assert_not_called()
        mock_dispatch.assert_not_called()
        assert await db.get_topic(888, 0) is None


@pytest.mark.parametrize("_scenario", ["INTRO-01"])
@pytest.mark.asyncio
async def test_intro_01_bot_capability_in_private_dm_evaluates_to_flat_mode(_scenario, tmp_db_path, tmp_path, monkeypatch):
    """Scenario [INTRO-01]: Bot instance with has_topics_enabled in private DM chat evaluates to Flat Mode."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "intro_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)

    chat_dm = Chat(id=777, type="private", is_forum=False)

    # Sub-case A: bot.bot has has_topics_enabled = True
    mock_bot = MagicMock()
    mock_bot.has_topics_enabled = False
    mock_user_bot = MagicMock()
    mock_user_bot.has_topics_enabled = True
    mock_bot.bot = mock_user_bot

    assert config.ALLOW_DM_TOPICS is False
    assert messages.is_threaded_mode(mock_bot, chat_dm) is False

    # Sub-case B: bot itself has has_topics_enabled = True
    mock_bot_direct = MagicMock()
    mock_bot_direct.has_topics_enabled = True
    mock_bot_direct.bot = None
    assert messages.is_threaded_mode(mock_bot_direct, chat_dm) is False

    user = User(id=123, first_name="Developer", is_bot=False)
    msg_dm = Message(
        message_id=801,
        date=datetime.now(timezone.utc),
        chat=chat_dm,
        from_user=user,
        text="Hello world",
        message_thread_id=0,
    )
    update_dm = Update(update_id=801, message=msg_dm)
    context = MagicMock()
    context.bot = mock_bot
    context.bot.set_message_reaction = AsyncMock()
    context.bot.send_message = AsyncMock()

    with patch.object(messages.get_intake(), "handle_message", new=AsyncMock()) as mock_handle:
        await messages.message_router(update_dm, context)

        topic = await db.get_topic(777, 0)
        assert topic is not None
        assert topic["topic_name"] == "General"
        mock_handle.assert_called_once_with(msg_dm, mock_bot)


@pytest.mark.parametrize("_scenario", ["INTRO-02"])
@pytest.mark.asyncio
async def test_intro_02_bot_lacks_capability_falls_back_to_flat_mode(_scenario, tmp_db_path, tmp_path, monkeypatch):
    """Scenario [INTRO-02]: Bot lacking has_topics_enabled detects Flat Mode and routes root message."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "intro_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)

    chat_dm = Chat(id=777, type="private", is_forum=False)

    mock_bot = MagicMock()
    mock_bot.has_topics_enabled = False
    mock_user_bot = MagicMock()
    mock_user_bot.has_topics_enabled = False
    mock_bot.bot = mock_user_bot

    assert messages.is_threaded_mode(mock_bot, chat_dm) is False
    assert messages.is_threaded_mode(None, None) is False
    assert messages.is_threaded_mode(mock_bot, None) is False
    assert messages.is_threaded_mode(None, chat_dm) is False

    user = User(id=123, first_name="Developer", is_bot=False)
    msg_dm = Message(
        message_id=802,
        date=datetime.now(timezone.utc),
        chat=chat_dm,
        from_user=user,
        text="Hello flat mode",
        message_thread_id=0,
    )
    update_dm = Update(update_id=802, message=msg_dm)
    context = MagicMock()
    context.bot = mock_bot
    context.bot.set_message_reaction = AsyncMock()
    context.bot.send_message = AsyncMock()

    with patch.object(messages.get_intake(), "handle_message", new=AsyncMock()) as mock_handle:
        await messages.message_router(update_dm, context)

        topic = await db.get_topic(777, 0)
        assert topic is not None
        assert topic["topic_name"] == "General"
        mock_handle.assert_called_once_with(msg_dm, mock_bot)


@pytest.mark.parametrize("_scenario", ["INTRO-03"])
def test_intro_03_bot_capability_in_private_dm_with_allow_dm_topics_true(_scenario, monkeypatch):
    """Scenario [INTRO-03]: Bot instance with has_topics_enabled in private DM when ALLOW_DM_TOPICS is True evaluates to Threaded Mode."""
    monkeypatch.setattr(config, "ALLOW_DM_TOPICS", True)
    chat_dm = Chat(id=777, type="private", is_forum=False)
    mock_bot = MagicMock()
    mock_bot.has_topics_enabled = True
    assert messages.is_threaded_mode(mock_bot, chat_dm) is True


class ChatWithoutIsForum:
    """A chat object that lacks the is_forum attribute."""

    def __init__(self, chat_id: int = 777) -> None:
        self.id = chat_id


@pytest.mark.parametrize(
    "error_type,error_factory",
    [
        ("RuntimeError", lambda: RuntimeError("bot property inspection failed")),
        ("AttributeError", lambda: AttributeError("dynamic descriptor error on bot")),
        ("TypeError", lambda: TypeError("dynamic type error on bot")),
    ],
)
@getattr(pytest.mark, "ERR-INTRO-01")
def test_err_intro_01_bot_bot_exception_resilience(error_type, error_factory):
    """[ERR-INTRO-01] bot.bot inspection failure with chat lacking is_forum logs warning and returns False."""
    chat = ChatWithoutIsForum()

    class BrokenBotBot:
        @property
        def bot(self):
            raise error_factory()

    mock_logger = MagicMock()
    with patch.object(config, "logger", mock_logger):
        result = messages.is_threaded_mode(BrokenBotBot(), chat)
        assert result is False
        assert mock_logger.warning.called
        assert "Failed to introspect threaded mode capabilities" in mock_logger.warning.call_args[0][0]


@pytest.mark.parametrize(
    "error_type,error_factory",
    [
        ("RuntimeError", lambda: RuntimeError("topics property inspection failed")),
        ("AttributeError", lambda: AttributeError("dynamic descriptor error on has_topics_enabled")),
        ("TypeError", lambda: TypeError("dynamic type error on has_topics_enabled")),
    ],
)
@getattr(pytest.mark, "ERR-INTRO-01")
def test_err_intro_01_has_topics_exception_resilience(error_type, error_factory):
    """[ERR-INTRO-01] has_topics_enabled inspection failure with chat lacking is_forum logs warning and returns False."""
    chat = ChatWithoutIsForum()

    class BrokenTopicsBot:
        @property
        def has_topics_enabled(self):
            raise error_factory()

    mock_logger = MagicMock()
    with patch.object(config, "logger", mock_logger):
        result = messages.is_threaded_mode(BrokenTopicsBot(), chat)
        assert result is False
        assert mock_logger.warning.called
        assert "Failed to introspect threaded mode capabilities" in mock_logger.warning.call_args[0][0]


@pytest.mark.parametrize(
    "error_type,error_factory",
    [
        ("RuntimeError", lambda: RuntimeError("chat is_forum inspection failed")),
        ("AttributeError", lambda: AttributeError("dynamic descriptor error on is_forum")),
        ("TypeError", lambda: TypeError("dynamic type error on is_forum")),
    ],
)
@getattr(pytest.mark, "ERR-INTRO-01")
def test_err_intro_01_chat_is_forum_exception_resilience(error_type, error_factory):
    """[ERR-INTRO-01] chat.is_forum property raising exception logs warning and returns False."""
    bot = MagicMock()
    bot.has_topics_enabled = False
    bot.bot = None

    class BrokenChat:
        @property
        def is_forum(self):
            raise error_factory()

    mock_logger = MagicMock()
    with patch.object(config, "logger", mock_logger):
        result = messages.is_threaded_mode(bot, BrokenChat())
        assert result is False
        assert mock_logger.warning.called
        assert "Failed to introspect threaded mode capabilities" in mock_logger.warning.call_args[0][0]


@pytest.mark.parametrize(
    "error_type,error_factory",
    [
        ("RuntimeError", lambda: RuntimeError("chat type property failed")),
        ("AttributeError", lambda: AttributeError("dynamic descriptor error on chat type")),
        ("TypeError", lambda: TypeError("dynamic type error on chat type")),
    ],
)
@getattr(pytest.mark, "ERR-INTRO-01")
def test_err_intro_01_chat_type_exception_resilience(error_type, error_factory):
    """[ERR-INTRO-01] chat.type property raising exception logs warning and returns False."""
    bot = MagicMock()
    bot.has_topics_enabled = True

    class BrokenTypeChat:
        @property
        def type(self):
            raise error_factory()

    mock_logger = MagicMock()
    with patch.object(config, "logger", mock_logger):
        result = messages.is_threaded_mode(bot, BrokenTypeChat())
        assert result is False
        assert mock_logger.warning.called
        assert "Failed to introspect threaded mode capabilities" in mock_logger.warning.call_args[0][0]


@pytest.mark.parametrize(
    "error_type,error_factory",
    [
        ("RuntimeError", lambda: RuntimeError("inner bot topics failed")),
        ("AttributeError", lambda: AttributeError("dynamic descriptor error on inner bot topics")),
        ("TypeError", lambda: TypeError("dynamic type error on inner bot topics")),
    ],
)
@getattr(pytest.mark, "ERR-INTRO-01")
def test_err_intro_01_inner_bot_has_topics_exception_resilience(error_type, error_factory):
    """[ERR-INTRO-01] inner_bot.has_topics_enabled raising exception logs warning and returns False."""
    chat = ChatWithoutIsForum()

    class BrokenInner:
        @property
        def has_topics_enabled(self):
            raise error_factory()

    class BotWithBrokenInner:
        has_topics_enabled = False
        bot = BrokenInner()

    mock_logger = MagicMock()
    with patch.object(config, "logger", mock_logger):
        result = messages.is_threaded_mode(BotWithBrokenInner(), chat)
        assert result is False
        assert mock_logger.warning.called
        assert "Failed to introspect threaded mode capabilities" in mock_logger.warning.call_args[0][0]


@pytest.mark.parametrize(
    "error_type,error_factory",
    [
        ("RuntimeError", lambda: RuntimeError("corrupted chat attribute access")),
        ("AttributeError", lambda: AttributeError("corrupted chat descriptor access")),
        ("TypeError", lambda: TypeError("corrupted chat type access")),
    ],
)
@getattr(pytest.mark, "ERR-INTRO-01")
def test_err_intro_01_corrupted_chat_getattribute_resilience(error_type, error_factory):
    """[ERR-INTRO-01] chat object throwing on any attribute access logs warning and returns False."""
    bot = MagicMock()

    class CorruptedChat:
        is_forum = True

        def __getattribute__(self, name: str):
            raise error_factory()

    mock_logger = MagicMock()
    with patch.object(config, "logger", mock_logger):
        result = messages.is_threaded_mode(bot, CorruptedChat())
        assert result is False
        assert mock_logger.warning.called
        assert "Failed to introspect threaded mode capabilities" in mock_logger.warning.call_args[0][0]


@pytest.mark.parametrize(
    "error_type,error_factory",
    [
        ("RuntimeError", lambda: RuntimeError("corrupted bot attribute access")),
        ("AttributeError", lambda: AttributeError("corrupted bot descriptor access")),
        ("TypeError", lambda: TypeError("corrupted bot type access")),
    ],
)
@getattr(pytest.mark, "ERR-INTRO-01")
def test_err_intro_01_corrupted_bot_getattribute_resilience(error_type, error_factory):
    """[ERR-INTRO-01] bot object throwing on any attribute access logs warning and returns False."""
    chat = ChatWithoutIsForum()

    class CorruptedBot:
        has_topics_enabled = True

        def __getattribute__(self, name: str):
            raise error_factory()

    mock_logger = MagicMock()
    with patch.object(config, "logger", mock_logger):
        result = messages.is_threaded_mode(CorruptedBot(), chat)
        assert result is False
        assert mock_logger.warning.called
        assert "Failed to introspect threaded mode capabilities" in mock_logger.warning.call_args[0][0]


@getattr(pytest.mark, "EDGE-INTRO-01")
def test_edge_intro_01_none_parameters_resilience():
    """[EDGE-INTRO-01] None parameters safely return False without raising AttributeError/TypeError or logging warnings."""
    mock_logger = MagicMock()
    with patch.object(config, "logger", mock_logger):
        assert messages.is_threaded_mode(None, None) is False
        assert messages.is_threaded_mode(MagicMock(), None) is False
        assert messages.is_threaded_mode(None, Chat(id=777, type="private")) is False
        assert messages.is_threaded_mode(None, ChatWithoutIsForum()) is False
        mock_logger.warning.assert_not_called()


@getattr(pytest.mark, "EDGE-INTRO-01")
@pytest.mark.asyncio
async def test_edge_intro_01_message_router_none_effective_chat_safely_ignored():
    """[EDGE-INTRO-01] Message update where effective_chat is None does not raise exception."""
    update = MagicMock(spec=Update)
    update.effective_chat = None
    update.message = MagicMock()
    context = MagicMock()
    context.bot = None

    # message_router returns early without throwing AttributeError or TypeError
    await messages.message_router(update, context)


setattr(test_err_intro_01_bot_bot_exception_resilience, "ERR-INTRO-01", True)
setattr(test_err_intro_01_has_topics_exception_resilience, "ERR-INTRO-01", True)
setattr(test_err_intro_01_chat_is_forum_exception_resilience, "ERR-INTRO-01", True)
setattr(test_err_intro_01_chat_type_exception_resilience, "ERR-INTRO-01", True)
setattr(test_err_intro_01_inner_bot_has_topics_exception_resilience, "ERR-INTRO-01", True)
setattr(test_err_intro_01_corrupted_chat_getattribute_resilience, "ERR-INTRO-01", True)
setattr(test_err_intro_01_corrupted_bot_getattribute_resilience, "ERR-INTRO-01", True)
setattr(test_edge_intro_01_none_parameters_resilience, "EDGE-INTRO-01", True)
setattr(test_edge_intro_01_message_router_none_effective_chat_safely_ignored, "EDGE-INTRO-01", True)


@getattr(pytest.mark, "EDGE-INTRO-02")
def test_edge_intro_02_forum_supergroup_introspects_threaded_mode():
    """[EDGE-INTRO-02] Effective chat with is_forum = True detects Threaded Mode even when bot lacks has_topics_enabled."""
    chat_forum = Chat(id=-1001234567890, type="supergroup", is_forum=True)

    # Sub-case 1: bot has has_topics_enabled = False and bot.bot has has_topics_enabled = False
    mock_bot = MagicMock()
    mock_bot.has_topics_enabled = False
    mock_user_bot = MagicMock()
    mock_user_bot.has_topics_enabled = False
    mock_bot.bot = mock_user_bot
    assert messages.is_threaded_mode(mock_bot, chat_forum) is True

    # Sub-case 2: bot has has_topics_enabled = False and bot.bot is None
    mock_bot_no_inner = MagicMock()
    mock_bot_no_inner.has_topics_enabled = False
    mock_bot_no_inner.bot = None
    assert messages.is_threaded_mode(mock_bot_no_inner, chat_forum) is True

    # Sub-case 3: bot lacks has_topics_enabled attribute entirely
    class BareBot:
        pass

    assert messages.is_threaded_mode(BareBot(), chat_forum) is True

    # Sub-case 4: bot introspection raises exception, but chat is a forum supergroup
    class BrokenBot:
        @property
        def has_topics_enabled(self):
            raise RuntimeError("Corrupted bot instance")

    assert messages.is_threaded_mode(BrokenBot(), chat_forum) is True

    # Contrast: non-forum chat returns False when bot lacks capability
    chat_dm = Chat(id=777, type="private", is_forum=False)
    assert messages.is_threaded_mode(mock_bot, chat_dm) is False


@getattr(pytest.mark, "EDGE-INTRO-02")
@pytest.mark.asyncio
async def test_edge_intro_02_forum_supergroup_topic_lifecycle_active(tmp_db_path, tmp_path, monkeypatch):
    """[EDGE-INTRO-02] Forum supergroup topic lifecycle logic is active for root and topic messages."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "forum_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)

    chat_forum = Chat(id=-1001234567890, type="supergroup", is_forum=True)
    user = User(id=123, first_name="Developer", is_bot=False)

    mock_bot = MagicMock()
    mock_bot.has_topics_enabled = False
    mock_user_bot = MagicMock()
    mock_user_bot.has_topics_enabled = False
    mock_bot.bot = mock_user_bot
    mock_bot.set_message_reaction = AsyncMock()
    mock_bot.send_message = AsyncMock()

    context = MagicMock()
    context.bot = mock_bot

    # Sub-case A: Root message in Forum Supergroup (message_thread_id is None) activates guidance barrier
    msg_root = Message(
        message_id=901,
        date=datetime.now(timezone.utc),
        chat=chat_forum,
        from_user=user,
        text="Root prompt in forum",
        message_thread_id=None,
    )
    update_root = Update(update_id=901, message=msg_root)

    with (
        patch.object(Message, "reply_text", new_callable=AsyncMock) as mock_reply,
        patch.object(messages.get_intake(), "handle_message", new_callable=AsyncMock) as mock_handle,
    ):
        await messages.message_router(update_root, context)

        mock_reply.assert_called_once()
        assert messages.ROOT_ORIENTATION_NOTICE in mock_reply.call_args[0][0]
        mock_bot.set_message_reaction.assert_not_called()
        mock_handle.assert_not_called()
        assert await db.get_topic(chat_forum.id, 0) is None

    # Sub-case B: Topic message in Forum Supergroup (thread_id == 42) processes turn and registers topic
    msg_topic = Message(
        message_id=902,
        date=datetime.now(timezone.utc),
        chat=chat_forum,
        from_user=user,
        text="Topic prompt in forum",
        message_thread_id=42,
    )
    update_topic = Update(update_id=902, message=msg_topic)

    with (
        patch.object(messages.get_intake(), "handle_message", new_callable=AsyncMock) as mock_handle,
    ):
        await messages.message_router(update_topic, context)

        mock_bot.set_message_reaction.assert_called_once()
        mock_handle.assert_called_once_with(msg_topic, mock_bot)
        topic = await db.get_topic(chat_forum.id, 42)
        assert topic is not None
        assert topic["topic_name"] == "Topic-42"


setattr(test_edge_intro_02_forum_supergroup_introspects_threaded_mode, "EDGE-INTRO-02", True)
setattr(test_edge_intro_02_forum_supergroup_topic_lifecycle_active, "EDGE-INTRO-02", True)
setattr(test_barrier_01_active_guidance_notice_delivered, "BARRIER-01", True)
setattr(test_err_barrier_04_corrupted_chat_defaults_to_flat_mode, "ERR-BARRIER-04", True)
setattr(test_edge_barrier_04_debounce_expiration_reenables_notice, "EDGE-BARRIER-04", True)
setattr(test_err_barrier_03_delivery_failure_logs_warning_without_crashing, "ERR-BARRIER-03", True)
setattr(test_barrier_02_flat_mode_thread_zero, "BARRIER-02", True)
setattr(test_edge_barrier_05_dm_media_bypasses_barrier, "EDGE-BARRIER-05", True)






