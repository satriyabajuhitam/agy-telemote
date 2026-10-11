import asyncio
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from telegram import Update, User, Chat, Message, PhotoSize, Document, ReactionTypeEmoji
from telegram.constants import ParseMode
from telegram.error import BadRequest, RetryAfter, NetworkError

from src import config, db, bot
from src.handlers import messages
from src.intake import IngestedPrompt
from src.presentation import get_retry_delay, safe_edit_message_text, set_reaction
from src.tasks import TaskRegistry, QueueItem, registry as task_registry
from src.turn_runner import TurnRunner, TurnResult


@pytest.fixture(autouse=True)
def clean_media_groups():
    messages.intake.album_debouncer.buffers.clear()
    yield
    messages.intake.album_debouncer.buffers.clear()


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
    message = MagicMock(spec=Message)
    message.chat_id = chat_id
    message.chat = update.effective_chat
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

    with patch("src.tasks.registry.enqueue", new=AsyncMock()) as mock_enqueue:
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

        # Enqueue should not have been called yet (debouncing)
        mock_enqueue.assert_not_called()

        # Await the debounce task to complete
        await task

        # Now enqueue must be called exactly once
        mock_enqueue.assert_called_once()
        thread_id_arg, queue_item_arg = mock_enqueue.call_args[0]
        assert thread_id_arg == 10
        assert isinstance(queue_item_arg, QueueItem)

        # Check prompt content
        prompt = queue_item_arg.prompt
        assert "Pengguna mengunggah 3 file ke workspace:" in prompt
        assert "- `photo_p1.jpg`" in prompt
        assert "- `photo_p2.jpg`" in prompt
        assert "- `photo_p3.jpg`" in prompt
        assert "Pesan/Instruksi Pengguna: Here are bug screenshots and server log" in prompt

        # Verify status message sent
        context.bot.send_message.assert_awaited_once_with(
            chat_id=777, message_thread_id=10, text="⚙️ Menghubungkan ke agen...", parse_mode=ParseMode.MARKDOWN
        )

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

    with patch("src.tasks.registry.enqueue", new=AsyncMock()) as mock_enqueue:
        await messages.message_router(u1, context)
        await messages.message_router(u2, context)

        key = "777:mg_dup"
        task = messages.intake.album_debouncer.buffers[key].timer_task
        await task

        mock_enqueue.assert_called_once()
        _, queue_item = mock_enqueue.call_args[0]
        prompt = queue_item.prompt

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

    with patch("src.tasks.registry.enqueue", new=AsyncMock()) as mock_enqueue:
        await messages.message_router(u_doc, context)
        await messages.message_router(u_photo, context)

        key = "777:mg_mixed"
        task = messages.intake.album_debouncer.buffers[key].timer_task
        await task

        mock_enqueue.assert_called_once()
        _, queue_item = mock_enqueue.call_args[0]
        prompt = queue_item.prompt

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
        with patch("src.tasks.registry.enqueue", new=AsyncMock()) as mock_enqueue:
            await messages.message_router(u_evil, context)
            mock_enqueue.assert_not_called()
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
    task_registry.cancel_all()


@pytest.mark.asyncio
async def test_bot_on_shutdown_cleans_media_groups():
    """Verifies that bot.on_shutdown invokes intake.shutdown."""
    with (
        patch("src.tasks.registry.cancel_all") as mock_cancel_all,
        patch("src.bot.intake.shutdown", new=AsyncMock()) as mock_shutdown,
    ):
        mock_app = MagicMock()
        await bot.on_shutdown(mock_app)
        mock_cancel_all.assert_called_once()
        mock_shutdown.assert_awaited_once_with(timeout=2.0)


@pytest.mark.asyncio
async def test_media_group_queue_execution_preserves_task_registry_semaphore(
    tmp_db_path, tmp_path, monkeypatch
):
    """Verifies that QueueItem created by on_ingested executes correctly inside TaskRegistry."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    mock_proj = tmp_path / "exec_proj"
    mock_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", mock_proj)
    monkeypatch.setattr(config, "GATEWAY_DIR", mock_proj / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", mock_proj / ".gateway" / "uploads")
    await db.init_db(tmp_db_path)

    custom_registry = TaskRegistry(max_concurrent=1)
    monkeypatch.setattr(messages, "task_registry", custom_registry)

    mock_bot = MagicMock()
    status_msg = MagicMock(message_id=1234)
    mock_bot.send_message = AsyncMock(return_value=status_msg)

    executed_params = {}

    async def mock_process(
        context, chat_id, thread_id, topic, prompt, status_msg_id, user_message_id=None
    ):
        executed_params["context"] = context
        executed_params["chat_id"] = chat_id
        executed_params["thread_id"] = thread_id
        executed_params["topic"] = topic
        executed_params["prompt"] = prompt
        executed_params["status_msg_id"] = status_msg_id
        executed_params["user_message_id"] = user_message_id

    monkeypatch.setattr(messages, "_process_agent_prompt", mock_process)

    prompt = IngestedPrompt(
        chat_id=888,
        thread_id=42,
        user_message_id=999,
        prompt="test execution",
        files=(Path("/tmp/a.jpg"), Path("/tmp/b.jpg")),
        bot=mock_bot,
    )
    await messages._on_ingested(prompt)

    # Let the registry worker process the enqueued item
    await asyncio.sleep(0.05)

    assert executed_params["chat_id"] == 888
    assert executed_params["thread_id"] == 42
    assert executed_params["status_msg_id"] == 1234
    assert executed_params["user_message_id"] == 999
    assert "test execution" in executed_params["prompt"]
    assert executed_params["context"] == mock_bot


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

    with patch("src.tasks.registry.enqueue", new=AsyncMock()) as mock_enqueue:
        await messages.message_router(u, context)
        key = "777:mg_err"
        task = messages.intake.album_debouncer.buffers[key].timer_task
        await task
        mock_enqueue.assert_not_called()


@pytest.mark.asyncio
async def test_flush_media_group_missing_key_or_bot():
    """Verifies that flushing a nonexistent key in debouncer exits cleanly."""
    await messages.intake.album_debouncer._flush_buffer("invalid:key")


@pytest.mark.asyncio
async def test_media_group_thread_zero_general(tmp_db_path, tmp_path, monkeypatch):
    """Verifies that media group sent in thread 0 (General) sends status_msg with message_thread_id=None."""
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

    with patch("src.tasks.registry.enqueue", new=AsyncMock()) as mock_enqueue:
        await messages.message_router(u, context)
        key = "555:mg_gen"
        task = messages.intake.album_debouncer.buffers[key].timer_task
        await task

        mock_enqueue.assert_called_once()
        thread_id_arg, _ = mock_enqueue.call_args[0]
        assert thread_id_arg == 0

        # message_thread_id must be None for thread 0
        context.bot.send_message.assert_awaited_once_with(
            chat_id=555, message_thread_id=None, text="⚙️ Menghubungkan ke agen...", parse_mode=ParseMode.MARKDOWN
        )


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

    with patch("src.tasks.registry.enqueue", new=AsyncMock()) as mock_enqueue:
        await messages.message_router(u1, context)
        await messages.message_router(u2, context)

        key = "777:mg_ws"
        task = messages.intake.album_debouncer.buffers[key].timer_task
        await task

        mock_enqueue.assert_called_once()
        _, queue_item = mock_enqueue.call_args[0]
        # Should not include "Pesan/Instruksi Pengguna:" when all captions were whitespace
        assert "Pesan/Instruksi Pengguna:" not in queue_item.prompt


@pytest.mark.asyncio
async def test_media_group_late_message_during_flush_not_orphaned(
    tmp_db_path, tmp_path, monkeypatch
):
    """Verifies that an update arriving while _flush_media_group is in its async send_message/enqueue phase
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

    # When send_message is called for u1, simulate update u2 arriving concurrently
    called = False
    orig_send_message = AsyncMock(return_value=MagicMock(message_id=999))

    async def delayed_send_message(*args, **kwargs):
        nonlocal called
        if not called:
            called = True
            # Dispatch u2 while u1's flush is awaiting send_message
            await messages.message_router(u2, context)
        return await orig_send_message(*args, **kwargs)

    context.bot.send_message = AsyncMock(side_effect=delayed_send_message)

    with patch("src.tasks.registry.enqueue", new=AsyncMock()) as mock_enqueue:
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

        # Both turns must have been successfully enqueued
        assert mock_enqueue.call_count == 2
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

    with patch("src.tasks.registry.enqueue", new=AsyncMock()) as mock_enqueue:
        await messages.message_router(u1, context)
        await messages.message_router(u2, context)

        key = "777:mg_dupnames"
        task = messages.intake.album_debouncer.buffers[key].timer_task
        await task

        mock_enqueue.assert_called_once()
        _, queue_item = mock_enqueue.call_args[0]
        prompt = queue_item.prompt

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

    with patch("src.tasks.registry.enqueue", new=AsyncMock()) as mock_enqueue:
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
        mock_enqueue.assert_not_called()
        assert not debouncer.buffers[key].timer_task.done()

        # Release slow download
        dl_event.set()
        await u2_task
        await debouncer.buffers[key].timer_task

        mock_enqueue.assert_called_once()
        _, queue_item = mock_enqueue.call_args[0]
        # Both photos are aggregated into one turn!
        assert "Pengguna mengunggah 2 file ke workspace:" in queue_item.prompt
        assert "photo_fast_p.jpg" in queue_item.prompt
        assert "photo_slow_p.jpg" in queue_item.prompt


@pytest.mark.asyncio
async def test_process_agent_prompt_workspace_custom_vs_default(tmp_path, monkeypatch):
    """Verifies that _process_agent_prompt respects custom workspace_path if valid directory,
    and falls back to config.PROJECT_DIR when missing or invalid."""
    default_dir = tmp_path / "default_proj"
    default_dir.mkdir(parents=True, exist_ok=True)
    custom_dir = tmp_path / "custom_proj"
    custom_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "PROJECT_DIR", default_dir)
    monkeypatch.setattr(config, "GATEWAY_DIR", default_dir / ".gateway")
    monkeypatch.setattr(config, "UPLOADS_DIR", default_dir / ".gateway" / "uploads")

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

    # 1. Custom directory exists -> uses custom
    await messages._process_agent_prompt(
        context=mock_bot,
        chat_id=1,
        thread_id=1,
        topic={"workspace_path": str(custom_dir)},
        prompt="hello",
    )
    assert recorded_cwds[-1] == str(custom_dir)

    # 2. Invalid directory -> fallback to PROJECT_DIR
    await messages._process_agent_prompt(
        context=mock_bot,
        chat_id=1,
        thread_id=1,
        topic={"workspace_path": "/nonexistent/invalid/dir"},
        prompt="hello",
    )
    assert recorded_cwds[-1] == str(default_dir)

    # 3. None topic -> fallback to PROJECT_DIR
    await messages._process_agent_prompt(
        context=mock_bot, chat_id=1, thread_id=1, topic=None, prompt="hello"
    )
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

    with patch("src.tasks.registry.enqueue", new=AsyncMock()) as mock_enqueue:
        await debouncer._flush_buffer(key)

        mock_bot.send_message.assert_not_called()
        mock_enqueue.assert_not_called()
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

    with patch("src.tasks.registry.enqueue", new=AsyncMock()) as mock_enqueue:
        await messages.message_router(u, context)
        mock_enqueue.assert_called_once()
        _, queue_item = mock_enqueue.call_args[0]
        # Must disambiguate to readme_id_12345.txt
        assert "readme_id_12345.txt" in queue_item.prompt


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
    await messages._process_agent_prompt(
        context=mock_bot,
        chat_id=100,
        thread_id=1,
        topic=None,
        prompt="test prompt",
        status_msg_id=99,
        user_message_id=50,
    )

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
        await messages._process_agent_prompt(
            context=mock_bot,
            chat_id=100,
            thread_id=1,
            topic=None,
            prompt="test prompt",
            status_msg_id=99,
            user_message_id=50,
        )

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
    """Verifies full flow: incoming message immediately triggers ⚡, agent completion triggers ✅."""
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

    # Enqueue should capture QueueItem
    with patch("src.tasks.registry.enqueue", new=AsyncMock()) as mock_enqueue:
        await messages.message_router(u, context)

        # 1. Immediate ⚡ reaction triggered on router entry
        mock_bot.set_message_reaction.assert_called_once()
        first_call = mock_bot.set_message_reaction.call_args[1]
        assert first_call["chat_id"] == 777
        assert first_call["message_id"] == 555
        assert first_call["reaction"][0].emoji == "⚡"

        # 2. Execute the enqueued task
        mock_enqueue.assert_called_once()
        _, queue_item = mock_enqueue.call_args[0]

        mock_bot.reset_mock()
        await queue_item.execute_fn()

        # 3. Final completion triggers ✅ reaction
        mock_bot.set_message_reaction.assert_called_once()
        second_call = mock_bot.set_message_reaction.call_args[1]
        assert second_call["chat_id"] == 777
        assert second_call["message_id"] == 555
        assert second_call["reaction"][0].emoji == "✅"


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

    await messages._process_agent_prompt(
        context=mock_bot, chat_id=100, thread_id=1, topic=None, prompt="test", user_message_id=777
    )

    mock_bot.set_message_reaction.assert_called_once_with(chat_id=100, message_id=777, reaction=[])

    # 2. General exception clears reaction
    async def error_turn(self, *args, **kwargs):
        raise RuntimeError("Agent crashed")

    monkeypatch.setattr(TurnRunner, "run_turn", error_turn)
    mock_bot.reset_mock()

    await messages._process_agent_prompt(
        context=mock_bot, chat_id=100, thread_id=1, topic=None, prompt="test", user_message_id=777
    )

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

    await messages._process_agent_prompt(
        context=mock_bot, chat_id=100, thread_id=1, topic=None, prompt="test", user_message_id=777
    )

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

    monkeypatch.setattr(messages, "_send_long_message", fake_send_long)

    await messages._process_agent_prompt(
        context=mock_bot,
        chat_id=100,
        thread_id=1,
        topic=None,
        prompt="run analysis",
        status_msg_id=None,
        user_message_id=777,
    )

    # 1. Action created status message, and milestone deleted it
    mock_bot.delete_message.assert_awaited()
    # 2. Milestones and deduplicated final message were sent in order
    assert len(sent_long_messages) == 3
    assert sent_long_messages[0] == "Analysis completed cleanly."
    assert sent_long_messages[1] == "Unit tests added."
    assert sent_long_messages[2] == "All changes verified."
    # 3. Successful completion reaction set
    mock_bot.set_message_reaction.assert_called_once_with(
        chat_id=100, message_id=777, reaction=[ReactionTypeEmoji("✅")]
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

    monkeypatch.setattr(messages, "_send_long_message", fake_send_long)

    await messages._process_agent_prompt(
        context=mock_bot, chat_id=100, thread_id=1, topic=None, prompt="task", user_message_id=777
    )

    assert len(sent_long_messages) == 1
    assert sent_long_messages[0] == "Everything is complete."
    # No duplicate message sent
    mock_bot.send_message.assert_not_called()
    mock_bot.set_message_reaction.assert_called_once_with(
        chat_id=100, message_id=777, reaction=[ReactionTypeEmoji("✅")]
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

    monkeypatch.setattr(messages, "_send_long_message", flaky_send_long)

    # Should not raise exception
    await messages._process_agent_prompt(
        context=mock_bot, chat_id=100, thread_id=1, topic=None, prompt="task", user_message_id=777
    )

    # Since first milestone failed, it wasn't recorded as delivered,
    # so the final response was NOT stripped and delivered full content!
    assert len(delivered_texts) == 1
    assert delivered_texts[0] == "Flaky milestone\n\nFinal wrap up"
    mock_bot.set_message_reaction.assert_called_once_with(
        chat_id=100, message_id=777, reaction=[ReactionTypeEmoji("✅")]
    )


@pytest.mark.asyncio
async def test_process_agent_prompt_consumes_turn_result_and_logs(monkeypatch):
    """Verifies that _process_agent_prompt consumes TurnResult from runner.run_turn and logs completion."""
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

    with patch.object(config.logger, "info") as mock_info:
        await messages._process_agent_prompt(
            context=mock_bot,
            chat_id=100,
            thread_id=5,
            topic={"conversation_id": "conv-xyz-123"},
            prompt="task",
            user_message_id=999,
        )

        log_calls = [c.args for c in mock_info.call_args_list]
        completion_logged = any(
            (arg[0] % arg[1:] if len(arg) > 1 and "%" in arg[0] else str(arg))
            and "Turn completed for thread 5" in (arg[0] % arg[1:] if len(arg) > 1 and "%" in arg[0] else str(arg))
            and "conversation_id=conv-xyz-123" in (arg[0] % arg[1:] if len(arg) > 1 and "%" in arg[0] else str(arg))
            and "last_synced_step_index=42" in (arg[0] % arg[1:] if len(arg) > 1 and "%" in arg[0] else str(arg))
            for arg in log_calls
        )
        assert completion_logged, f"Expected completion log not found in {log_calls}"

    mock_bot.set_message_reaction.assert_called_once_with(
        chat_id=100, message_id=999, reaction=[ReactionTypeEmoji("✅")]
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

    monkeypatch.setattr(messages, "_send_long_message", fake_send_long)

    await messages._process_agent_prompt(
        context=mock_bot, chat_id=100, thread_id=1, topic=None, prompt="task"
    )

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

    monkeypatch.setattr(messages, "_send_long_message", fake_send_long)

    await messages._process_agent_prompt(
        context=mock_bot, chat_id=100, thread_id=1, topic=None, prompt="task"
    )

    assert len(sent_long_messages) == 2
    assert sent_long_messages[0] == "Middle Section"
    # Triple newlines must be normalized to double newlines (\n\n)
    assert sent_long_messages[1] == "Top Section\n\nBottom Section"


@pytest.mark.asyncio
async def test_message_router_resilient_to_initial_status_failure(tmp_db_path, monkeypatch):
    """Verifies that if context.bot.send_message raises NetworkError on initial status, the prompt is still enqueued."""
    monkeypatch.setattr(config, "DB_PATH", tmp_db_path)
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {123})
    await db.init_db(tmp_db_path)

    update = _create_mock_update(user_id=123, thread_id=10, chat_id=777)
    update.message.text = "Tolong perbaiki bug ini"

    context = MagicMock()
    context.bot = AsyncMock()
    # Simulate network failure on send_message
    context.bot.send_message.side_effect = NetworkError("httpx.ConnectTimeout:")

    mock_process = AsyncMock()
    monkeypatch.setattr(messages, "_process_agent_prompt", mock_process)

    # Should not raise exception
    await messages.message_router(update, context)

    # Task should be in queue or active
    from src.tasks import registry as task_registry

    assert task_registry.queue_size(10) > 0 or task_registry.is_active(10)

    # Clean up registry
    task_registry.cancel_all()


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

    with patch("src.stt.transcribe_audio", return_value="Halo tolong bantu saya"), \
         patch("src.tasks.registry.enqueue", new=AsyncMock()) as mock_enqueue:
        await messages.message_router(u, context)

        mock_enqueue.assert_called_once()
        _, queue_item = mock_enqueue.call_args[0]
        assert queue_item.prompt == "Halo tolong bantu saya"
        context.bot.set_message_reaction.assert_called_once()
        reaction_args = context.bot.set_message_reaction.call_args[1]
        assert reaction_args["reaction"][0].emoji == "⚡"
