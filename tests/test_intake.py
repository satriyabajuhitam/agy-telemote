from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
import pytest

from src.intake import (
    IngestedPrompt,
    MessageIntake,
    PathTraversalError,
    UploadStorage,
    normalize_command,
)


def test_upload_storage_initialization_creates_gitignore(tmp_path: Path):
    uploads_dir = tmp_path / ".gateway" / "uploads"
    storage = UploadStorage(uploads_dir)

    assert storage.uploads_dir == uploads_dir.resolve()
    assert uploads_dir.exists()
    gitignore_path = uploads_dir / ".gitignore"
    assert gitignore_path.exists()
    assert gitignore_path.read_text(encoding="utf-8") == "*\n!.gitignore\n"


def test_upload_storage_path_traversal_rejection(tmp_path: Path):
    uploads_dir = tmp_path / ".gateway" / "uploads"
    storage = UploadStorage(uploads_dir)

    traversal_payloads = [
        "../../etc/passwd",
        "../secret.txt",
        "/etc/passwd",
        "nested/../../outside.txt",
        "test\x00escape.txt",
        "..",
        ".",
    ]

    for payload in traversal_payloads:
        with pytest.raises(PathTraversalError):
            storage.resolve_safe_path(payload, file_id="evil_id")

    # Assert no files were written to disk
    files = [f for f in uploads_dir.iterdir() if f.name != ".gitignore"]
    assert files == []


def test_upload_storage_deduplicates_filename_collisions(tmp_path: Path):
    uploads_dir = tmp_path / ".gateway" / "uploads"
    storage = UploadStorage(uploads_dir)

    # First resolution: clean path
    path1 = storage.resolve_safe_path("plan.md", file_id="abc1234567")
    assert path1.name == "plan.md"
    path1.write_text("first version", encoding="utf-8")

    # Second resolution with collision on disk: appends _{file_id[:8]}
    path2 = storage.resolve_safe_path("plan.md", file_id="def8765432")
    assert path2.name == "plan_def87654.md"
    path2.write_text("second version", encoding="utf-8")

    # Third resolution with same file_id: incremental fallback
    path3 = storage.resolve_safe_path("plan.md", file_id="def8765432")
    assert path3.name == "plan_def87654_1.md"


def test_upload_storage_collision_in_existing_batch(tmp_path: Path):
    uploads_dir = tmp_path / ".gateway" / "uploads"
    storage = UploadStorage(uploads_dir)

    target1 = uploads_dir / "doc.txt"
    batch = {target1}

    # Even if target1 does not exist on disk yet, it is in existing_in_batch
    resolved = storage.resolve_safe_path("doc.txt", file_id="xyz99999", existing_in_batch=batch)
    assert resolved.name == "doc_xyz99999.txt"


def test_upload_storage_deterministic_photo_and_voice_paths(tmp_path: Path):
    uploads_dir = tmp_path / ".gateway" / "uploads"
    storage = UploadStorage(uploads_dir)

    photo_path = storage.get_photo_path("photo_123")
    assert photo_path == uploads_dir / "photo_photo_123.jpg"

    voice_path = storage.get_voice_path("voice_456")
    assert voice_path == uploads_dir / "voice_voice_456.oga"


def test_upload_storage_prunes_empty_file(tmp_path: Path):
    uploads_dir = tmp_path / ".gateway" / "uploads"
    storage = UploadStorage(uploads_dir)

    empty_file = uploads_dir / "empty.bin"
    empty_file.write_bytes(b"")
    assert empty_file.exists()

    pruned = storage.prune_if_empty(empty_file)
    assert pruned is True
    assert not empty_file.exists()

    normal_file = uploads_dir / "normal.bin"
    normal_file.write_bytes(b"non-empty content")
    pruned_normal = storage.prune_if_empty(normal_file)
    assert pruned_normal is False
    assert normal_file.exists()


def test_upload_storage_fallback_on_none_filename(tmp_path: Path):
    uploads_dir = tmp_path / ".gateway" / "uploads"
    storage = UploadStorage(uploads_dir)

    path = storage.resolve_safe_path(None, file_id="raw123")
    assert path.name == "doc_raw123.bin"


def test_normalize_command():
    assert normalize_command("/grill_me") == "/grill-me"
    assert normalize_command("/grill_me focus on tests") == "/grill-me focus on tests"
    assert normalize_command("/teamwork") == "/teamwork-preview"
    assert normalize_command("/teamwork run parallel") == "/teamwork-preview run parallel"
    assert normalize_command("/teamwork-preview already good") == "/teamwork-preview already good"
    assert normalize_command("/help") == "/help"
    assert normalize_command("regular text") == "regular text"
    assert normalize_command("") == ""


@pytest.mark.asyncio
async def test_message_intake_text_message(tmp_path: Path):
    uploads_dir = tmp_path / ".gateway" / "uploads"
    on_ingested = AsyncMock()
    intake = MessageIntake(uploads_dir=uploads_dir, on_ingested=on_ingested)

    msg = MagicMock()
    msg.chat_id = 100
    msg.message_thread_id = 42
    msg.message_id = 555
    msg.text = "Hello Antigravity!"
    msg.caption = None
    msg.document = None
    msg.photo = None
    msg.voice = None
    msg.media_group_id = None

    await intake.handle_message(msg, bot=MagicMock())

    on_ingested.assert_awaited_once()
    prompt: IngestedPrompt = on_ingested.await_args[0][0]
    assert prompt.chat_id == 100
    assert prompt.thread_id == 42
    assert prompt.user_message_id == 555
    assert prompt.prompt == "Hello Antigravity!"
    assert prompt.files == ()


@pytest.mark.asyncio
async def test_message_intake_normalizes_slash_commands(tmp_path: Path):
    uploads_dir = tmp_path / ".gateway" / "uploads"
    on_ingested = AsyncMock()
    intake = MessageIntake(uploads_dir=uploads_dir, on_ingested=on_ingested)

    msg = MagicMock()
    msg.chat_id = 100
    msg.message_thread_id = 42
    msg.message_id = 556
    msg.text = "/grill_me review architecture"
    msg.caption = None
    msg.document = None
    msg.photo = None
    msg.voice = None
    msg.media_group_id = None

    await intake.handle_message(msg, bot=MagicMock())

    on_ingested.assert_awaited_once()
    prompt: IngestedPrompt = on_ingested.await_args[0][0]
    assert prompt.prompt == "/grill-me review architecture"


@pytest.mark.asyncio
async def test_message_intake_single_document(tmp_path: Path):
    uploads_dir = tmp_path / ".gateway" / "uploads"
    on_ingested = AsyncMock()
    intake = MessageIntake(uploads_dir=uploads_dir, on_ingested=on_ingested)

    doc = MagicMock()
    doc.file_id = "doc_file_id_1"
    doc.file_name = "architecture.md"

    msg = MagicMock()
    msg.chat_id = 200
    msg.message_thread_id = 88
    msg.message_id = 777
    msg.text = None
    msg.caption = "Review this arch doc"
    msg.document = doc
    msg.photo = None
    msg.voice = None
    msg.media_group_id = None

    # Mock download_to_drive
    async def fake_download(custom_path: Path):
        custom_path.write_text("# Architecture", encoding="utf-8")

    mock_file = MagicMock()
    mock_file.download_to_drive = AsyncMock(side_effect=fake_download)
    bot = MagicMock()
    bot.get_file = AsyncMock(return_value=mock_file)

    await intake.handle_message(msg, bot=bot)

    on_ingested.assert_awaited_once()
    prompt: IngestedPrompt = on_ingested.await_args[0][0]
    expected_path = (uploads_dir / "architecture.md").resolve()
    assert prompt.chat_id == 200
    assert prompt.thread_id == 88
    assert prompt.user_message_id == 777
    assert (
        prompt.prompt
        == f"User uploaded document to '{expected_path}'. Caption: Review this arch doc"
    )
    assert prompt.files == (expected_path,)
    assert expected_path.exists()


@pytest.mark.asyncio
async def test_message_intake_single_photo(tmp_path: Path):
    uploads_dir = tmp_path / ".gateway" / "uploads"
    on_ingested = AsyncMock()
    intake = MessageIntake(uploads_dir=uploads_dir, on_ingested=on_ingested)

    photo_small = MagicMock()
    photo_small.file_id = "p_small"
    photo_large = MagicMock()
    photo_large.file_id = "p_large_99"

    msg = MagicMock()
    msg.chat_id = 300
    msg.message_thread_id = 99
    msg.message_id = 888
    msg.text = None
    msg.caption = "Bug screenshot"
    msg.document = None
    msg.photo = [photo_small, photo_large]
    msg.voice = None
    msg.media_group_id = None

    async def fake_download(custom_path: Path):
        custom_path.write_bytes(b"\xff\xd8\xff\xe0mockjpg")

    mock_file = MagicMock()
    mock_file.download_to_drive = AsyncMock(side_effect=fake_download)
    bot = MagicMock()
    bot.get_file = AsyncMock(return_value=mock_file)

    await intake.handle_message(msg, bot=bot)

    on_ingested.assert_awaited_once()
    prompt: IngestedPrompt = on_ingested.await_args[0][0]
    expected_path = (uploads_dir / "photo_p_large_99.jpg").resolve()
    assert prompt.prompt == f"User uploaded photo to '{expected_path}'. Caption: Bug screenshot"
    assert prompt.files == (expected_path,)
    assert expected_path.exists()


@pytest.mark.asyncio
async def test_message_intake_path_traversal_rejection(tmp_path: Path):
    uploads_dir = tmp_path / ".gateway" / "uploads"
    on_ingested = AsyncMock()
    intake = MessageIntake(uploads_dir=uploads_dir, on_ingested=on_ingested)

    doc = MagicMock()
    doc.file_id = "doc_evil"
    doc.file_name = "../../etc/passwd"

    msg = MagicMock()
    msg.chat_id = 200
    msg.message_thread_id = 88
    msg.message_id = 778
    msg.text = None
    msg.caption = None
    msg.document = doc
    msg.photo = None
    msg.voice = None
    msg.media_group_id = None
    msg.reply_text = AsyncMock()

    bot = MagicMock()
    bot.get_file = AsyncMock()

    await intake.handle_message(msg, bot=bot)

    # Must reject, reply error message, and not call bot.get_file or on_ingested
    msg.reply_text.assert_awaited_once_with("⚠️ Nama file tidak valid.")
    bot.get_file.assert_not_called()
    on_ingested.assert_not_called()


@pytest.mark.asyncio
async def test_message_intake_0_byte_file_pruned(tmp_path: Path):
    uploads_dir = tmp_path / ".gateway" / "uploads"
    on_ingested = AsyncMock()
    intake = MessageIntake(uploads_dir=uploads_dir, on_ingested=on_ingested)

    doc = MagicMock()
    doc.file_id = "doc_empty"
    doc.file_name = "zero_bytes.txt"

    msg = MagicMock()
    msg.chat_id = 200
    msg.message_thread_id = 88
    msg.message_id = 779
    msg.text = None
    msg.caption = None
    msg.document = doc
    msg.photo = None
    msg.voice = None
    msg.media_group_id = None
    msg.reply_text = AsyncMock()

    # Simulate download producing 0-byte file
    async def fake_empty_download(custom_path: Path):
        custom_path.write_bytes(b"")

    mock_file = MagicMock()
    mock_file.download_to_drive = AsyncMock(side_effect=fake_empty_download)
    bot = MagicMock()
    bot.get_file = AsyncMock(return_value=mock_file)

    await intake.handle_message(msg, bot=bot)

    # 0-byte file should be pruned and on_ingested not called
    target_path = (uploads_dir / "zero_bytes.txt").resolve()
    assert not target_path.exists()
    on_ingested.assert_not_called()


@pytest.mark.asyncio
async def test_message_intake_voice_disabled_notice(tmp_path: Path, monkeypatch):
    from src import config

    monkeypatch.setattr(config, "ENABLE_VOICE", False)
    uploads_dir = tmp_path / ".gateway" / "uploads"
    on_ingested = AsyncMock()
    mock_transcriber = AsyncMock()
    intake = MessageIntake(
        uploads_dir=uploads_dir,
        on_ingested=on_ingested,
        transcriber=mock_transcriber,
    )

    voice = MagicMock()
    voice.file_id = "v_disabled"

    msg = MagicMock()
    msg.chat_id = 400
    msg.message_thread_id = 12
    msg.message_id = 901
    msg.text = None
    msg.caption = None
    msg.document = None
    msg.photo = None
    msg.voice = voice
    msg.media_group_id = None
    msg.reply_text = AsyncMock()

    bot = MagicMock()
    bot.get_file = AsyncMock()

    await intake.handle_message(msg, bot=bot)

    # Must reply with warning notice without downloading or transcribing
    msg.reply_text.assert_awaited_once_with(
        "⚠️ Fitur Voice Note dinonaktifkan untuk agent ini (ENABLE_VOICE=false). Silakan kirim pesan teks."
    )
    bot.get_file.assert_not_called()
    mock_transcriber.assert_not_called()
    on_ingested.assert_not_called()


@pytest.mark.asyncio
async def test_message_intake_voice_success_lifecycle(tmp_path: Path, monkeypatch):
    from src import config

    monkeypatch.setattr(config, "ENABLE_VOICE", True)
    uploads_dir = tmp_path / ".gateway" / "uploads"
    on_ingested = AsyncMock()

    expected_voice_file = (uploads_dir / "voice_v_success_123.oga").resolve()
    file_existed_during_transcribe = False

    async def fake_transcriber(audio_path: Path) -> str:
        nonlocal file_existed_during_transcribe
        file_existed_during_transcribe = audio_path.exists()
        return "Tolong jalankan unit test sekarang"

    mock_transcriber = AsyncMock(side_effect=fake_transcriber)
    intake = MessageIntake(
        uploads_dir=uploads_dir,
        on_ingested=on_ingested,
        transcriber=mock_transcriber,
    )

    voice = MagicMock()
    voice.file_id = "v_success_123"

    status_msg = MagicMock()
    status_msg.edit_text = AsyncMock()

    msg = MagicMock()
    msg.chat_id = 500
    msg.message_thread_id = 24
    msg.message_id = 902
    msg.text = None
    msg.caption = None
    msg.document = None
    msg.photo = None
    msg.voice = voice
    msg.media_group_id = None
    msg.reply_text = AsyncMock(return_value=status_msg)

    async def fake_download(custom_path: Path):
        custom_path.write_bytes(b"mock_ogg_audio_bytes")

    mock_file = MagicMock()
    mock_file.download_to_drive = AsyncMock(side_effect=fake_download)
    bot = MagicMock()
    bot.get_file = AsyncMock(return_value=mock_file)

    await intake.handle_message(msg, bot=bot)

    # 1. Listening status sent
    msg.reply_text.assert_awaited_once_with(
        "🎧 _Mendengarkan rekaman suaramu sebentar..._", parse_mode="Markdown"
    )

    # 2. File downloaded to uploads/voice_<file_id>.oga
    bot.get_file.assert_awaited_once_with("v_success_123")
    mock_file.download_to_drive.assert_awaited_once_with(custom_path=expected_voice_file)

    # 3. Transcriber invoked and verified file existence during transcription
    mock_transcriber.assert_awaited_once_with(expected_voice_file)
    assert file_existed_during_transcribe is True

    # 4. Status bubble updated to permanent quotation
    status_msg.edit_text.assert_awaited_once_with('🗣️ "Tolong jalankan unit test sekarang"')

    # 5. Prompt dispatched to on_ingested with transcribed text and empty files tuple
    on_ingested.assert_awaited_once()
    prompt: IngestedPrompt = on_ingested.await_args[0][0]
    assert prompt.chat_id == 500
    assert prompt.thread_id == 24
    assert prompt.user_message_id == 902
    assert prompt.prompt == "Tolong jalankan unit test sekarang"
    assert prompt.files == ()

    # 6. Temporary .oga audio file unlinked from disk
    assert not expected_voice_file.exists()


@pytest.mark.asyncio
async def test_message_intake_voice_cleanup_on_failure(tmp_path: Path, monkeypatch):
    from src import config

    monkeypatch.setattr(config, "ENABLE_VOICE", True)
    uploads_dir = tmp_path / ".gateway" / "uploads"
    on_ingested = AsyncMock()

    expected_voice_file = (uploads_dir / "voice_v_fail_456.oga").resolve()

    async def failing_transcriber(audio_path: Path) -> str:
        raise RuntimeError("Whisper model segmentation error")

    intake = MessageIntake(
        uploads_dir=uploads_dir,
        on_ingested=on_ingested,
        transcriber=failing_transcriber,
    )

    voice = MagicMock()
    voice.file_id = "v_fail_456"

    status_msg = MagicMock()
    status_msg.edit_text = AsyncMock()

    msg = MagicMock()
    msg.chat_id = 500
    msg.message_thread_id = 24
    msg.message_id = 903
    msg.text = None
    msg.caption = None
    msg.document = None
    msg.photo = None
    msg.voice = voice
    msg.media_group_id = None
    msg.reply_text = AsyncMock(return_value=status_msg)

    async def fake_download(custom_path: Path):
        custom_path.write_bytes(b"mock_ogg_audio_bytes")

    mock_file = MagicMock()
    mock_file.download_to_drive = AsyncMock(side_effect=fake_download)
    bot = MagicMock()
    bot.get_file = AsyncMock(return_value=mock_file)

    await intake.handle_message(msg, bot=bot)

    # File must be cleaned up in finally despite error
    assert not expected_voice_file.exists()
    on_ingested.assert_not_called()

    # Error notice updated on status bubble
    status_msg.edit_text.assert_awaited_once_with(
        "❌ Gagal mentranskripsikan audio: `Whisper model segmentation error`"
    )


@pytest.mark.asyncio
async def test_message_intake_voice_0_byte_pruned(tmp_path: Path, monkeypatch):
    from src import config

    monkeypatch.setattr(config, "ENABLE_VOICE", True)
    uploads_dir = tmp_path / ".gateway" / "uploads"
    on_ingested = AsyncMock()

    mock_transcriber = AsyncMock()
    intake = MessageIntake(
        uploads_dir=uploads_dir,
        on_ingested=on_ingested,
        transcriber=mock_transcriber,
    )

    voice = MagicMock()
    voice.file_id = "v_empty"

    status_msg = MagicMock()
    status_msg.edit_text = AsyncMock()

    msg = MagicMock()
    msg.chat_id = 500
    msg.message_thread_id = 24
    msg.message_id = 905
    msg.text = None
    msg.caption = None
    msg.document = None
    msg.photo = None
    msg.voice = voice
    msg.media_group_id = None
    msg.reply_text = AsyncMock(return_value=status_msg)

    async def fake_empty_download(custom_path: Path):
        custom_path.write_bytes(b"")

    mock_file = MagicMock()
    mock_file.download_to_drive = AsyncMock(side_effect=fake_empty_download)
    bot = MagicMock()
    bot.get_file = AsyncMock(return_value=mock_file)

    await intake.handle_message(msg, bot=bot)

    expected_voice_file = (uploads_dir / "voice_v_empty.oga").resolve()
    assert not expected_voice_file.exists()
    mock_transcriber.assert_not_called()
    on_ingested.assert_not_called()
    status_msg.edit_text.assert_awaited_once_with("⚠️ File audio rekaman suara kosong (0-byte).")


@pytest.mark.asyncio
async def test_message_intake_voice_safe_presentation_decoupling(tmp_path: Path, monkeypatch):
    from src import config

    monkeypatch.setattr(config, "ENABLE_VOICE", True)
    uploads_dir = tmp_path / ".gateway" / "uploads"
    on_ingested = AsyncMock()

    mock_transcriber = AsyncMock(return_value="Headless audio text")
    intake = MessageIntake(
        uploads_dir=uploads_dir,
        on_ingested=on_ingested,
        transcriber=mock_transcriber,
    )

    voice_obj = MagicMock()
    voice_obj.file_id = "v_headless"

    # Message object has NO reply_text method at all (headless / minimal mock)
    msg = MagicMock()
    msg.chat_id = 600
    msg.message_thread_id = 1
    msg.message_id = 904
    msg.text = None
    msg.caption = None
    msg.document = None
    msg.photo = None
    msg.voice = voice_obj
    msg.media_group_id = None
    del msg.reply_text

    mock_file = MagicMock()
    mock_file.download_to_drive = AsyncMock()
    bot = MagicMock()
    bot.get_file = AsyncMock(return_value=mock_file)

    # Should execute without throwing AttributeError or other presentation errors
    await intake.handle_message(msg, bot=bot)

    on_ingested.assert_awaited_once()
    prompt: IngestedPrompt = on_ingested.await_args[0][0]
    assert prompt.prompt == "Headless audio text"
